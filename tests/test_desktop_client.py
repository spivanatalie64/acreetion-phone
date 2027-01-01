"""Desktop client tests: PhoneClient against the mock phone, no display needed.

Drives the GLib main context by hand so the client's idle_add callbacks run
exactly like they do inside the GTK app.
"""
import os
import sys
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "desktop"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import gi  # noqa: E402

gi.require_version("GLib", "2.0")
from gi.repository import GLib  # noqa: E402

import mockphone  # noqa: E402
from acreetion_phone.client import PhoneClient  # noqa: E402

TOKEN = "test-token"


def pump_until(predicate, timeout=5.0):
    """Iterate the default GLib main context until predicate() is true."""
    context = GLib.MainContext.default()
    deadline = time.time() + timeout

    def drain():
        while context.pending():
            context.iteration(False)

    while time.time() < deadline:
        drain()
        if predicate():
            return True
        time.sleep(0.01)
    drain()
    return predicate()


class DesktopClientTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = mockphone.MockServer(("127.0.0.1", 0), mockphone.MockHandler)
        cls.server.state = mockphone.PhoneState(TOKEN)
        cls.server.quiet = True
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.server.state = mockphone.PhoneState(TOKEN)
        self.events = []
        self.states = []
        self.client = PhoneClient({
            "host": "127.0.0.1",
            "port": self.port,
            "token": TOKEN,
            "scheme": "http",
        })
        self.client.set_handlers(
            lambda event, data: self.events.append((event, data)),
            lambda state, detail: self.states.append((state, detail)),
        )

    def tearDown(self):
        self.client.stop()
        self.server.state.close_streams()
        pump_until(lambda: False, 0.05)

    # -- helpers --------------------------------------------------------

    def connect(self):
        self.client.start()
        self.assertTrue(
            pump_until(lambda: any(state == "connected" for state, _ in self.states)),
            f"never connected: {self.states}",
        )

    def wait_event(self, name, pred=None, timeout=5.0):
        def has():
            return any(
                event == name and (pred is None or pred(data)) for event, data in self.events
            )

        self.assertTrue(pump_until(has, timeout), f"no {name} event; got {[e for e, _ in self.events]}")
        for event, data in self.events:
            if event == name and (pred is None or pred(data)):
                return data
        return None

    def call(self, starter):
        box = {}

        def callback(result, error):
            box["result"] = result
            box["error"] = error
            box["done"] = True

        starter(callback)
        self.assertTrue(pump_until(lambda: box.get("done"), 5.0), "no callback from the client")
        return box["result"], box["error"]

    # -- tests ----------------------------------------------------------

    def test_unconfigured_client_says_so(self):
        client = PhoneClient({"host": "", "port": 8790, "token": "", "scheme": "http"})
        states = []
        client.set_handlers(lambda *a: None, lambda state, detail: states.append((state, detail)))
        client.start()
        self.assertTrue(pump_until(lambda: ("unconfigured", "No phone address set") in states))

        result, error = None, None
        box = {}

        def callback(res, err):
            box["result"] = res
            box["error"] = err

        client.health(callback)
        self.assertTrue(pump_until(lambda: "result" in box))
        self.assertIsNone(box["result"])
        self.assertEqual(box["error"].code, "unconfigured")

    def test_connect_and_health(self):
        self.connect()
        result, error = self.call(self.client.health)
        self.assertIsNone(error)
        self.assertTrue(result["ok"])
        self.assertEqual(result["protocol"], 1)

    def test_wrong_token_reports_rejection(self):
        client = PhoneClient({"host": "127.0.0.1", "port": self.port, "token": "wrong", "scheme": "http"})
        states = []
        client.set_handlers(lambda *a: None, lambda state, detail: states.append((state, detail)))
        client.start()
        try:
            self.assertTrue(
                pump_until(
                    lambda: any(state == "disconnected" and "token" in detail.lower() for state, detail in states)
                ),
                f"states: {states}",
            )
        finally:
            client.stop()

    def test_conversations_messages_and_send(self):
        self.connect()
        result, error = self.call(self.client.list_conversations)
        self.assertIsNone(error)
        conversations = result["conversations"]
        self.assertGreaterEqual(len(conversations), 2)
        conv_id = conversations[0]["id"]

        result, error = self.call(lambda cb: self.client.get_messages(conv_id, cb))
        self.assertIsNone(error)
        self.assertGreaterEqual(len(result["messages"]), 1)

        result, error = self.call(lambda cb: self.client.send_message(conv_id, "hello from client", cb))
        self.assertIsNone(error)
        message = result["message"]
        self.assertEqual(message["body"], "hello from client")
        self.assertEqual(message["direction"], "out")

        # The mock's delivery timers should push sms.updated through the SSE stream.
        delivered = self.wait_event(
            "sms.updated",
            pred=lambda p: p["message"]["id"] == message["id"] and p["message"]["status"] == "delivered",
        )
        self.assertEqual(delivered["message"]["conversation_id"], conv_id)

    def test_incoming_sms_event(self):
        self.connect()
        self.server.state.receive_sms("+14055550142", "incoming from the phone")
        payload = self.wait_event("sms.received", pred=lambda p: p["message"]["body"] == "incoming from the phone")
        self.assertEqual(payload["message"]["direction"], "in")

    def test_active_call_and_answer(self):
        self.connect()
        call = self.server.state.incoming_call("+14055550142", name="Ada Lovelace")
        incoming = self.wait_event("call.incoming", pred=lambda p: p["call"]["id"] == call["id"])
        self.assertEqual(incoming["call"]["state"], "ringing")

        result, error = self.call(self.client.active_call)
        self.assertIsNone(error)
        self.assertEqual(result["call"]["id"], call["id"])

        result, error = self.call(lambda cb: self.client.answer_call(call["id"], cb))
        self.assertIsNone(error)
        self.assertEqual(result["call"]["state"], "active")
        self.wait_event("call.updated", pred=lambda p: p["call"]["id"] == call["id"] and p["call"]["state"] == "active")

        result, error = self.call(lambda cb: self.client.send_dtmf(call["id"], "5", cb))
        self.assertIsNone(error)
        self.assertTrue(result["ok"])

        result, error = self.call(lambda cb: self.client.hangup_call(call["id"], cb))
        self.assertIsNone(error)
        self.assertIsNone(result["call"])
        self.wait_event("call.updated", pred=lambda p: p["call"]["id"] == call["id"] and p["call"]["state"] == "ended")

    def test_dial_and_auto_connect(self):
        self.connect()
        result, error = self.call(lambda cb: self.client.dial("+14055550111", cb))
        self.assertIsNone(error)
        call = result["call"]
        self.assertEqual(call["state"], "dialing")
        active = self.wait_event(
            "call.updated", pred=lambda p: p["call"]["id"] == call["id"] and p["call"]["state"] == "active", timeout=5.0
        )
        self.assertEqual(active["call"]["direction"], "out")

    def test_send_to_new_number(self):
        self.connect()
        result, error = self.call(lambda cb: self.client.send_to("+14055550123", "brand new thread", cb))
        self.assertIsNone(error)
        conv_id = result["conversation_id"]
        self.assertTrue(conv_id)
        self.assertEqual(result["message"]["body"], "brand new thread")


if __name__ == "__main__":
    unittest.main()
