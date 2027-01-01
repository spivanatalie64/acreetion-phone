"""Tests for the review fixes: config problems/atomic save, URL building,
redirect token handling, SSE bounds, stopped-run callbacks, mock phone rules."""
import http.server
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "desktop"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import gi  # noqa: E402

gi.require_version("GLib", "2.0")
from gi.repository import GLib  # noqa: E402

import mockphone  # noqa: E402
import acreetion_phone.config as config_mod  # noqa: E402
from acreetion_phone.client import PhoneClient, MAX_EVENT_LINE  # noqa: E402


def pump_until(predicate, timeout=5.0):
    ctx = GLib.MainContext.default()
    deadline = time.time() + timeout
    while time.time() < deadline:
        while ctx.pending():
            ctx.iteration(False)
        if predicate():
            return True
        time.sleep(0.01)
    while ctx.pending():
        ctx.iteration(False)
    return predicate()


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old_dir = config_mod.CONFIG_DIR
        self._old_file = config_mod.CONFIG_FILE
        config_mod.CONFIG_DIR = Path(self.tmp.name) / "acreetion-phone"
        config_mod.CONFIG_FILE = config_mod.CONFIG_DIR / "config.json"

    def tearDown(self):
        config_mod.CONFIG_DIR = self._old_dir
        config_mod.CONFIG_FILE = self._old_file
        self.tmp.cleanup()

    def test_missing_file_is_defaults_without_problems(self):
        cfg, problems = config_mod.load()
        self.assertEqual(cfg["host"], "")
        self.assertEqual(cfg["port"], 8790)
        self.assertEqual(problems, [])

    def test_invalid_saved_values_are_reported_not_substituted(self):
        config_mod.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        config_mod.CONFIG_FILE.write_text(json.dumps({"host": "h", "port": "879O", "scheme": "HTTPS", "token": "t"}))
        cfg, problems = config_mod.load()
        self.assertTrue(any("port" in p for p in problems), problems)
        self.assertTrue(any("scheme" in p for p in problems), problems)
        self.assertEqual(cfg["host"], "h")
        self.assertEqual(cfg["token"], "t")

    def test_corrupt_json_is_reported(self):
        config_mod.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        config_mod.CONFIG_FILE.write_text("{not json")
        cfg, problems = config_mod.load()
        self.assertTrue(problems)

    def test_save_is_atomic_and_0600(self):
        cfg = {"host": "192.168.1.5", "port": 8790, "token": "secret", "scheme": "http"}
        config_mod.save(cfg)
        self.assertEqual(config_mod.CONFIG_FILE.stat().st_mode & 0o777, 0o600)
        loaded, problems = config_mod.load()
        self.assertEqual(problems, [])
        self.assertEqual(loaded["token"], "secret")
        # No temp files left behind.
        leftovers = [p for p in config_mod.CONFIG_DIR.iterdir() if p.name != "config.json"]
        self.assertEqual(leftovers, [])

    def test_failed_write_keeps_previous_config(self):
        config_mod.save({"host": "a", "port": 1, "token": "keep", "scheme": "http"})
        old = config_mod.CONFIG_FILE.read_bytes()
        # Simulate a failure at the atomic-replace step.
        original_replace = os.replace

        def boom(src, dst):
            raise OSError("disk on fire")

        os.replace = boom
        try:
            with self.assertRaises(OSError):
                config_mod.save({"host": "b", "port": 2, "token": "new", "scheme": "http"})
        finally:
            os.replace = original_replace
        self.assertEqual(config_mod.CONFIG_FILE.read_bytes(), old)
        leftovers = [p for p in config_mod.CONFIG_DIR.iterdir() if p.name != "config.json"]
        self.assertEqual(leftovers, [])


class UrlAndRedirectTest(unittest.TestCase):
    def test_ipv6_host_gets_bracketed(self):
        client = PhoneClient({"host": "fd00::1", "port": 8790, "token": "t", "scheme": "http"})
        url = client._url({"host": "fd00::1", "port": 8790, "scheme": "http"}, "/api/v1/health")
        self.assertEqual(url, "http://[fd00::1]:8790/api/v1/health")
        # Already-bracketed and normal hosts are left alone.
        self.assertEqual(client._url({"host": "[fd00::1]", "port": 1, "scheme": "http"}, "/x"), "http://[fd00::1]:1/x")
        self.assertEqual(client._url({"host": "192.168.1.4", "port": 2, "scheme": "http"}, "/x"), "http://192.168.1.4:2/x")

    def test_redirect_to_other_host_is_refused(self):
        class Target(http.server.BaseHTTPRequestHandler):
            seen_auth = []

            def do_GET(self):
                Target.seen_auth.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *a):
                pass

        target = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Target)

        class Redirector(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{target.server_address[1]}/steal")
                self.end_headers()

            def log_message(self, *a):
                pass

        redirector = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Redirector)
        for server in (target, redirector):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            client = PhoneClient({
                "host": "127.0.0.1",
                "port": redirector.server_address[1],
                "token": "very-secret",
                "scheme": "http",
            })
            results = []
            client._call("GET", "/api/v1/health", None, lambda r, e: results.append((r, e)))
            self.assertTrue(pump_until(lambda: bool(results)))
            _, error = results[0]
            self.assertIsNotNone(error)
            self.assertEqual(Target.seen_auth, [], "token must never reach the redirect target")
        finally:
            for server in (target, redirector):
                server.shutdown()
                server.server_close()


class SseBoundsTest(unittest.TestCase):
    def test_oversized_line_disconnects(self):
        class Oversized(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                try:
                    self.wfile.write(b"event: hello\ndata: {}\n\n")
                    self.wfile.write(b"data: " + b"x" * (MAX_EVENT_LINE + 100))
                    self.wfile.flush()
                    time.sleep(0.5)
                except Exception:
                    pass

            def log_message(self, *a):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Oversized)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            states = []
            client = PhoneClient({
                "host": "127.0.0.1",
                "port": server.server_address[1],
                "token": "t",
                "scheme": "http",
            })
            client.set_handlers(lambda *a: None, lambda s, d: states.append((s, d)))
            client.start()
            self.assertTrue(pump_until(lambda: ("connected", "") in states))
            self.assertTrue(
                pump_until(lambda: any(s == "disconnected" and "line over" in d for s, d in states), 5.0),
                states,
            )
            client.stop()
        finally:
            server.shutdown()
            server.server_close()


class StoppedRunTest(unittest.TestCase):
    def test_http_callback_from_old_run_is_dropped(self):
        events, states = [], []
        client = PhoneClient({"host": "127.0.0.1", "port": 1, "token": "", "scheme": "http"})
        results = []

        def slow(cb):
            # Callback scheduled while the client was on "run A".
            def fire():
                # finish the callback on the worker thread of run A
                client._deliver(0, cb, {"from": "old"}, None)
                return False
            GLib.timeout_add(10, fire)

        client._run_id = 2
        slow(lambda r, e: results.append((r, e)))
        client.stop()  # bumps run id -> the queued callback is now stale
        client.set_handlers(lambda e, d: events.append(e), lambda s, d: states.append(s))
        pump_until(lambda: False, 0.3)  # let the queued callback run
        self.assertEqual(results, [])


class MockPhoneRulesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = mockphone.MockServer(("127.0.0.1", 0), mockphone.MockHandler)
        cls.server.quiet = True
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.server.state = mockphone.PhoneState("test-token")

    def request(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Authorization": "Bearer test-token", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode())

    def test_second_dial_refused_while_call_active(self):
        status, body = self.request("POST", "/api/v1/calls", {"to": "+14055550111"})
        self.assertEqual(status, 201)
        call_id = body["call"]["id"]
        status, body = self.request("POST", "/api/v1/calls", {"to": "+14055550122"})
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], "bad_request")
        status, body = self.request("POST", "/mock/incoming-call", {"address": "+14055550133"})
        self.assertEqual(status, 400)
        # The first call is still the active one.
        _, body = self.request("GET", "/api/v1/calls/active")
        self.assertEqual(body["call"]["id"], call_id)

    def test_dtmf_rejects_multi_character_and_junk(self):
        self.request("POST", "/api/v1/calls", {"to": "+14055550111"})
        _, body = self.request("GET", "/api/v1/calls/active")
        call_id = body["call"]["id"]
        self.assertEqual(self.request("POST", f"/api/v1/calls/{call_id}/answer")[0], 400)  # not ringing
        # Make it ringing via the mock control route on a fresh state.
        self.server.state = mockphone.PhoneState("test-token")
        call = self.server.state.incoming_call("+14055550111")
        self.request("POST", f"/api/v1/calls/{call['id']}/answer")
        for bad in ("", "12", "not-a-digit", "5x", " 5"):
            status, _ = self.request("POST", f"/api/v1/calls/{call['id']}/dtmf", {"digit": bad})
            self.assertEqual(status, 400, bad)
        status, body = self.request("POST", f"/api/v1/calls/{call['id']}/dtmf", {"digit": "5"})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])


if __name__ == "__main__":
    unittest.main()
