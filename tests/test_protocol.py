"""Protocol tests: mock phone server checked against PROTOCOL.md.

Runs headless (no display, no GTK) — plain HTTP against the mock server.
"""
import json
import os
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mockphone  # noqa: E402

TOKEN = "test-token"


class SseReader:
    """Reads an SSE stream on a background thread and keeps parsed events."""

    def __init__(self, url):
        self.response = urllib.request.urlopen(url, timeout=15)
        self.events = []
        self.lock = threading.Lock()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        event = None
        data = []
        try:
            for raw in self.response:
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if line == "":
                    if data:
                        with self.lock:
                            self.events.append((event or "message", json.loads("\n".join(data))))
                    event = None
                    data = []
                elif line.startswith(":"):
                    continue
                elif line.startswith("event:"):
                    event = line[len("event:"):].strip()
                elif line.startswith("data:"):
                    value = line[len("data:"):]
                    if value.startswith(" "):
                        value = value[1:]
                    data.append(value)
        except Exception:
            pass

    def wait_for(self, name, pred=None, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self.lock:
                for event, payload in self.events:
                    if event == name and (pred is None or pred(payload)):
                        return payload
            time.sleep(0.02)
        with self.lock:
            names = [event for event, _ in self.events]
        raise AssertionError(f"no {name} event within {timeout}s (got {names})")

    def close(self):
        # Do not close self.response from here: the reader thread is parked in
        # readline() on it, and closing a buffered reader from another thread
        # blocks until the next byte (the 10 s ping). tearDown's
        # state.close_streams() hangs up the mock side; the reader thread then
        # sees EOF and exits on its own.
        self.closed = True


class ProtocolTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = mockphone.MockServer(("127.0.0.1", 0), mockphone.MockHandler)
        cls.server.state = mockphone.PhoneState(TOKEN)
        cls.server.quiet = True
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.server.state = mockphone.PhoneState(TOKEN)

    def tearDown(self):
        # Wake any SSE handler still parked on the old state, so the
        # server's thread join at class teardown doesn't wait for the next ping.
        self.server.state.close_streams()

    def request(self, method, path, body=None, token=TOKEN):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method)
        if token is not None:
            request.add_header("Authorization", "Bearer " + token)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    # -- auth & health --------------------------------------------------

    def test_health_requires_token(self):
        status, body = self.request("GET", "/api/v1/health", token=None)
        self.assertEqual(status, 401)
        self.assertEqual(body["error"]["code"], "unauthorized")

        status, body = self.request("GET", "/api/v1/health", token="wrong")
        self.assertEqual(status, 401)

        status, body = self.request("GET", "/api/v1/health")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["protocol"], 1)
        self.assertIn("name", body["device"])

    def test_unknown_endpoint_is_404(self):
        status, body = self.request("GET", "/api/v1/nope")
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], "not_found")

    # -- conversations & messages -----------------------------------------

    def test_conversations_sorted_newest_first(self):
        status, body = self.request("GET", "/api/v1/conversations")
        self.assertEqual(status, 200)
        conversations = body["conversations"]
        self.assertGreaterEqual(len(conversations), 2)
        stamps = [c["timestamp_ms"] for c in conversations]
        self.assertEqual(stamps, sorted(stamps, reverse=True))
        for conv in conversations:
            self.assertIn("id", conv)
            self.assertIn("address", conv)
            self.assertIn("unread", conv)
            self.assertIn("last_message", conv)

    def test_messages_oldest_first_and_404_for_unknown(self):
        status, body = self.request("GET", "/api/v1/conversations")
        conv_id = body["conversations"][0]["id"]
        status, body = self.request("GET", f"/api/v1/conversations/{conv_id}/messages")
        self.assertEqual(status, 200)
        messages = body["messages"]
        self.assertGreaterEqual(len(messages), 1)
        stamps = [m["timestamp_ms"] for m in messages]
        self.assertEqual(stamps, sorted(stamps))

        status, body = self.request("GET", "/api/v1/conversations/does-not-exist/messages")
        self.assertEqual(status, 404)

    def test_send_message_pending_then_delivered(self):
        status, body = self.request("GET", "/api/v1/conversations")
        conv_id = body["conversations"][0]["id"]

        status, body = self.request(
            "POST", f"/api/v1/conversations/{conv_id}/messages", {"body": "hello from test"}
        )
        self.assertEqual(status, 201)
        message = body["message"]
        self.assertEqual(message["direction"], "out")
        self.assertEqual(message["body"], "hello from test")
        self.assertIn(message["status"], ("pending", "sent"))

        reader = SseReader(f"{self.base}/api/v1/events?token={TOKEN}")
        try:
            delivered = reader.wait_for(
                "sms.updated",
                pred=lambda p: p["message"]["id"] == message["id"] and p["message"]["status"] == "delivered",
            )
            self.assertEqual(delivered["message"]["direction"], "out")
        finally:
            reader.close()

        status, body = self.request("GET", f"/api/v1/conversations/{conv_id}/messages")
        match = [m for m in body["messages"] if m["id"] == message["id"]]
        self.assertEqual(len(match), 1)
        self.assertEqual(match[0]["status"], "delivered")

    def test_send_message_needs_body(self):
        status, body = self.request("GET", "/api/v1/conversations")
        conv_id = body["conversations"][0]["id"]
        status, body = self.request("POST", f"/api/v1/conversations/{conv_id}/messages", {"body": "  "})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "bad_request")

    def test_send_to_new_number_creates_conversation(self):
        status, body = self.request(
            "POST", "/api/v1/messages", {"to": "+14055550123", "body": "new thread"}
        )
        self.assertEqual(status, 201)
        conv_id = body["conversation_id"]
        self.assertTrue(conv_id)
        self.assertEqual(body["message"]["direction"], "out")

        status, body = self.request("GET", f"/api/v1/conversations/{conv_id}/messages")
        self.assertEqual(status, 200)
        self.assertEqual(body["messages"][-1]["body"], "new thread")

    def test_read_clears_unread(self):
        status, body = self.request("GET", "/api/v1/conversations")
        unread_conv = [c for c in body["conversations"] if c["unread"] > 0][0]
        status, body = self.request("POST", f"/api/v1/conversations/{unread_conv['id']}/read", {})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        status, body = self.request("GET", "/api/v1/conversations")
        after = [c for c in body["conversations"] if c["id"] == unread_conv["id"]][0]
        self.assertEqual(after["unread"], 0)

    # -- calls ------------------------------------------------------------

    def test_dial_active_answer_hangup_flow(self):
        status, body = self.request("GET", "/api/v1/calls/active")
        self.assertEqual(status, 200)
        self.assertIsNone(body["call"])

        status, body = self.request("POST", "/api/v1/calls", {"to": "+14055550111"})
        self.assertEqual(status, 201)
        call = body["call"]
        self.assertEqual(call["direction"], "out")
        self.assertEqual(call["state"], "dialing")

        status, body = self.request("GET", "/api/v1/calls/active")
        self.assertEqual(body["call"]["id"], call["id"])

        status, body = self.request("POST", f"/api/v1/calls/{call['id']}/hangup", {})
        self.assertEqual(status, 200)
        self.assertIsNone(body["call"])

        status, body = self.request("GET", "/api/v1/calls/active")
        self.assertIsNone(body["call"])

    def test_incoming_call_answer_dtmf_hangup(self):
        status, body = self.request("POST", "/mock/incoming-call", {"address": "+14055550142", "name": "Ada Lovelace"})
        self.assertEqual(status, 200)
        call = body["call"]
        self.assertEqual(call["direction"], "in")
        self.assertEqual(call["state"], "ringing")

        # DTMF before the call is active is refused.
        status, body = self.request("POST", f"/api/v1/calls/{call['id']}/dtmf", {"digit": "5"})
        self.assertEqual(status, 400)

        status, body = self.request("POST", f"/api/v1/calls/{call['id']}/answer", {})
        self.assertEqual(status, 200)
        self.assertEqual(body["call"]["state"], "active")

        # Answering twice is a bad request.
        status, body = self.request("POST", f"/api/v1/calls/{call['id']}/answer", {})
        self.assertEqual(status, 400)

        status, body = self.request("POST", f"/api/v1/calls/{call['id']}/dtmf", {"digit": "5"})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])

        status, body = self.request("POST", f"/api/v1/calls/{call['id']}/hangup", {})
        self.assertEqual(status, 200)
        self.assertIsNone(body["call"])

    def test_unknown_call_is_404(self):
        status, body = self.request("POST", "/api/v1/calls/nope/answer", {})
        self.assertEqual(status, 404)

    def test_dial_needs_number(self):
        status, body = self.request("POST", "/api/v1/calls", {})
        self.assertEqual(status, 400)

    # -- events -----------------------------------------------------------

    def test_events_require_token(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(f"{self.base}/api/v1/events?token=wrong", timeout=5)
        self.assertEqual(caught.exception.code, 401)

    def test_events_hello_then_sms_and_call(self):
        reader = SseReader(f"{self.base}/api/v1/events?token={TOKEN}")
        try:
            hello = reader.wait_for("hello")
            self.assertEqual(hello["protocol"], 1)

            status, _ = self.request(
                "POST", "/mock/sms", {"address": "+14055550142", "body": "incoming from test"}, token=None
            )
            self.assertEqual(status, 200)
            received = reader.wait_for("sms.received")
            message = received["message"]
            self.assertEqual(message["body"], "incoming from test")
            self.assertEqual(message["direction"], "in")
            self.assertEqual(message["status"], "received")

            status, _ = self.request(
                "POST", "/mock/incoming-call", {"address": "+14055550142", "name": "Ada Lovelace"}, token=None
            )
            self.assertEqual(status, 200)
            call = reader.wait_for("call.incoming")["call"]
            self.assertEqual(call["state"], "ringing")

            self.request("POST", f"/api/v1/calls/{call['id']}/answer", {})
            active = reader.wait_for(
                "call.updated", pred=lambda p: p["call"]["id"] == call["id"] and p["call"]["state"] == "active"
            )
            self.assertEqual(active["call"]["direction"], "in")

            self.request("POST", f"/api/v1/calls/{call['id']}/hangup", {})
            reader.wait_for(
                "call.updated", pred=lambda p: p["call"]["id"] == call["id"] and p["call"]["state"] == "ended"
            )
        finally:
            reader.close()


if __name__ == "__main__":
    unittest.main()
