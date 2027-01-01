#!/usr/bin/env python3
"""Mock phone for acreetion-phone.

Implements the phone side of PROTOCOL.md with in-memory data. It exists so
the desktop app can be developed and verified before the Android app
exists, and so there is a readable reference for what the Android app has
to answer.

Try it:
    python3 tests/mockphone.py --port 8790 --token test-token

    # incoming SMS
    curl -s -X POST http://127.0.0.1:8790/mock/sms \\
         -H 'Content-Type: application/json' \\
         -d '{"address":"+14055550142","name":"Ada Lovelace","body":"Are you there?"}'

    # incoming call
    curl -s -X POST http://127.0.0.1:8790/mock/incoming-call \\
         -H 'Content-Type: application/json' \\
         -d '{"address":"+14055550142","name":"Ada Lovelace"}'
"""
from __future__ import annotations

import argparse
import json
import queue
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse


def now_ms():
    return int(time.time() * 1000)


class PhoneState:
    """In-memory phone: conversations, messages, calls and SSE subscribers."""

    def __init__(self, token):
        self.token = token
        self.lock = threading.RLock()
        self.subscribers = []          # list[queue.Queue[(event, data)]]
        self.conversations = {}        # id -> conversation dict
        self.messages = {}             # conversation id -> list of message dicts
        self.calls = {}                # id -> call dict
        self.active_call_id = None
        self._seed()

    # -- helpers --------------------------------------------------------

    def _new_id(self, prefix):
        return f"{prefix}-{uuid.uuid4().hex[:8]}"

    def _conversation_for(self, address, name=None):
        for conv in self.conversations.values():
            if conv["address"] == address:
                if name and not conv.get("name"):
                    conv["name"] = name
                return conv
        conv = {
            "id": self._new_id("c"),
            "address": address,
            "name": name,
            "unread": 0,
            "timestamp_ms": 0,
            "last_message": None,
        }
        self.conversations[conv["id"]] = conv
        self.messages[conv["id"]] = []
        return conv

    def _store_message(self, conv, direction, body, status, timestamp_ms=None):
        message = {
            "id": self._new_id("m"),
            "conversation_id": conv["id"],
            "address": conv["address"],
            "name": conv.get("name"),
            "direction": direction,
            "body": body,
            "timestamp_ms": timestamp_ms or now_ms(),
            "status": status,
        }
        self.messages[conv["id"]].append(message)
        self.messages[conv["id"]].sort(key=lambda m: m["timestamp_ms"])
        conv["timestamp_ms"] = message["timestamp_ms"]
        conv["last_message"] = {
            "id": message["id"],
            "body": message["body"],
            "direction": message["direction"],
            "timestamp_ms": message["timestamp_ms"],
            "status": message["status"],
        }
        return message

    def emit(self, event, data):
        item = (event, data)
        for subscriber in list(self.subscribers):
            subscriber.put(item)

    def close_streams(self):
        """Hang up every SSE stream (shutdown and tests)."""
        with self.lock:
            for subscriber in list(self.subscribers):
                subscriber.put(None)

    def _seed(self):
        now = now_ms()
        conv = self._conversation_for("+14055550142", "Ada Lovelace")
        self._store_message(conv, "in", "Going to be late — start without me.", "received", now - 2 * 3600 * 1000)
        self._store_message(conv, "out", "No worries. Walking over now.", "delivered", now - 100 * 60 * 1000)
        self._store_message(conv, "in", "Perfect, see you in ten.", "received", now - 5 * 60 * 1000)
        conv["unread"] = 1
        other = self._conversation_for("+14055550199")
        self._store_message(other, "out", "Ping", "delivered", now - 3 * 3600 * 1000)

    # -- SMS ------------------------------------------------------------

    def list_conversations(self, limit):
        with self.lock:
            convs = sorted(
                self.conversations.values(),
                key=lambda c: c["timestamp_ms"],
                reverse=True,
            )
            return convs[:limit]

    def get_messages(self, conv_id, limit):
        with self.lock:
            messages = self.messages.get(conv_id)
            if messages is None:
                return None
            return list(messages[-limit:])

    def receive_sms(self, address, body, name=None):
        with self.lock:
            conv = self._conversation_for(address, name)
            message = self._store_message(conv, "in", body, "received")
            conv["unread"] = int(conv.get("unread") or 0) + 1
            self.emit("sms.received", {"message": dict(message)})
            return dict(message)

    def send_sms(self, conv, body):
        with self.lock:
            message = self._store_message(conv, "out", body, "pending")
            conv["unread"] = 0
        # A real phone flips pending -> sent -> delivered from the carrier's
        # callbacks. Timers fake the delivery report here so the desktop's
        # status updates and sms.updated events get exercised.
        threading.Timer(0.4, self._mark_status, args=(message, "sent")).start()
        threading.Timer(1.2, self._mark_status, args=(message, "delivered")).start()
        return dict(message)

    def _mark_status(self, message, status):
        with self.lock:
            message["status"] = status
            conv = self.conversations.get(message["conversation_id"])
            if conv and conv.get("last_message") and conv["last_message"].get("id") == message["id"]:
                conv["last_message"]["status"] = status
            self.emit("sms.updated", {"message": dict(message)})

    # -- calls ----------------------------------------------------------

    def dial(self, address, name=None):
        with self.lock:
            conv = self._conversation_for(address, name)
            call = {
                "id": self._new_id("call"),
                "address": address,
                "name": conv.get("name"),
                "direction": "out",
                "state": "dialing",
                "started_ms": now_ms(),
            }
            self.calls[call["id"]] = call
            self.active_call_id = call["id"]
            self.emit("call.updated", {"call": dict(call)})
            threading.Timer(1.5, self._connect_dialed_call, args=(call,)).start()
            return dict(call)

    def _connect_dialed_call(self, call):
        with self.lock:
            if self.active_call_id != call["id"] or call["state"] != "dialing":
                return  # hung up while dialing
            call["state"] = "active"
            self.emit("call.updated", {"call": dict(call)})

    def incoming_call(self, address, name=None):
        with self.lock:
            conv = self._conversation_for(address, name)
            call = {
                "id": self._new_id("call"),
                "address": address,
                "name": conv.get("name"),
                "direction": "in",
                "state": "ringing",
                "started_ms": now_ms(),
            }
            self.calls[call["id"]] = call
            self.active_call_id = call["id"]
            self.emit("call.incoming", {"call": dict(call)})
            return dict(call)

    def active_call(self):
        with self.lock:
            if not self.active_call_id:
                return None
            call = self.calls.get(self.active_call_id)
            return dict(call) if call else None

    def answer_call(self, call_id):
        with self.lock:
            call = self.calls.get(call_id)
            if call is None or call["state"] != "ringing":
                return None
            call["state"] = "active"
            self.emit("call.updated", {"call": dict(call)})
            return dict(call)

    def hangup_call(self, call_id):
        with self.lock:
            call = self.calls.get(call_id)
            if call is None:
                return False
            call["state"] = "ended"
            if self.active_call_id == call_id:
                self.active_call_id = None
            self.emit("call.updated", {"call": dict(call)})
            return True

    def dtmf(self, call_id, digit):
        with self.lock:
            call = self.calls.get(call_id)
            if call is None or call["state"] != "active":
                return False
            # Real phone: injected into the in-call connection.
            print(f"[mockphone] dtmf {digit!r} on call {call_id} ({call['address']})")
            return True


class MockHandler(BaseHTTPRequestHandler):
    # HTTP/1.0 semantics: one request per connection, connection closes when
    # the response ends. Fine for JSON, and the SSE stream simply stays open
    # for as long as the phone keeps writing to it.
    server_version = "MockPhone/1.0"

    # -- plumbing -------------------------------------------------------

    def log_message(self, fmt, *args):
        if not getattr(self.server, "quiet", False):
            print(f"[mockphone] {self.command} {self.path} {fmt % args}")

    def _int_param(self, query, name, default, low, high):
        try:
            value = int(query.get(name, [default])[0])
        except (TypeError, ValueError):
            value = default
        return max(low, min(high, value))

    def _authorized(self, query=None):
        token = self.server.state.token
        header = self.headers.get("Authorization", "")
        if header.startswith("Bearer ") and header[len("Bearer "):].strip() == token:
            return True
        if query and query.get("token", [None])[0] == token:
            return True
        return False

    def _send_json(self, status, obj):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, status, code, message):
        self._send_json(status, {"error": {"code": code, "message": message}})

    def _read_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            obj = json.loads(raw.decode("utf-8"))
        except ValueError:
            return None
        return obj if isinstance(obj, dict) else None

    # -- GET ------------------------------------------------------------

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        state = self.server.state

        if path == "/api/v1/events":
            if not self._authorized(query):
                self._send_error_json(401, "unauthorized", "Missing or invalid token")
                return
            self._handle_events()
            return

        if not path.startswith("/api/v1/"):
            self._send_error_json(404, "not_found", "No such endpoint")
            return
        if not self._authorized():
            self._send_error_json(401, "unauthorized", "Missing or invalid token")
            return

        if path == "/api/v1/health":
            self._send_json(200, {
                "ok": True,
                "protocol": 1,
                "device": {"name": "Mock Phone", "model": "mockphone", "android": "mock"},
                "app": {"name": "mockphone", "version": "1.0"},
            })
            return

        if path == "/api/v1/conversations":
            limit = self._int_param(query, "limit", 50, 1, 500)
            self._send_json(200, {"conversations": state.list_conversations(limit)})
            return

        match = re.fullmatch(r"/api/v1/conversations/([^/]+)/messages", path)
        if match:
            conv_id = unquote(match.group(1))
            limit = self._int_param(query, "limit", 200, 1, 1000)
            messages = state.get_messages(conv_id, limit)
            if messages is None:
                self._send_error_json(404, "not_found", "No such conversation")
            else:
                self._send_json(200, {"messages": messages})
            return

        if path == "/api/v1/calls/active":
            self._send_json(200, {"call": state.active_call()})
            return

        self._send_error_json(404, "not_found", "No such endpoint")

    # -- SSE ------------------------------------------------------------

    def _sse_write(self, event, data):
        block = f"event: {event}\ndata: {json.dumps(data)}\n\n"
        self.wfile.write(block.encode("utf-8"))
        self.wfile.flush()

    def _handle_events(self):
        state = self.server.state
        # Subscribe before the response headers go out: a client treats the
        # stream as connected as soon as the headers (or hello) arrive, and
        # anything emitted in between must not be missed.
        subscriber = queue.Queue()
        with state.lock:
            state.subscribers.append(subscriber)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self._sse_write("hello", {
                "protocol": 1,
                "device": {"name": "Mock Phone", "model": "mockphone", "android": "mock"},
                "app": {"name": "mockphone", "version": "1.0"},
            })
            while True:
                try:
                    item = subscriber.get(timeout=10)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                if item is None:
                    break  # state.close_streams(): hang up
                event, data = item
                self._sse_write(event, data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with state.lock:
                if subscriber in state.subscribers:
                    state.subscribers.remove(subscriber)
            self.close_connection = True

    # -- POST -----------------------------------------------------------

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        state = self.server.state
        body = self._read_body()

        # Mock control endpoints: the dev fake, not part of the protocol —
        # no auth, so curl can drive the fake phone without ceremony.
        if path.startswith("/mock/"):
            if body is None:
                self._send_error_json(400, "bad_request", "Body must be a JSON object")
                return
            if path == "/mock/sms":
                address = str(body.get("address") or body.get("to") or "").strip()
                if not address:
                    self._send_error_json(400, "bad_request", "address is required")
                    return
                message = state.receive_sms(address, str(body.get("body") or ""), name=body.get("name"))
                self._send_json(200, {"message": message})
                return
            if path == "/mock/incoming-call":
                address = str(body.get("address") or body.get("to") or "").strip()
                if not address:
                    self._send_error_json(400, "bad_request", "address is required")
                    return
                if state.active_call() is not None:
                    self._send_error_json(400, "bad_request", "A call is already active")
                    return
                call = state.incoming_call(address, name=body.get("name"))
                self._send_json(200, {"call": call})
                return
            self._send_error_json(404, "not_found", "No such mock endpoint")
            return

        if not path.startswith("/api/v1/"):
            self._send_error_json(404, "not_found", "No such endpoint")
            return
        if not self._authorized():
            self._send_error_json(401, "unauthorized", "Missing or invalid token")
            return
        if body is None:
            self._send_error_json(400, "bad_request", "Body must be a JSON object")
            return

        match = re.fullmatch(r"/api/v1/conversations/([^/]+)/messages", path)
        if match:
            conv_id = unquote(match.group(1))
            if state.get_messages(conv_id, 1) is None:
                self._send_error_json(404, "not_found", "No such conversation")
                return
            text = str(body.get("body") or "").strip()
            if not text:
                self._send_error_json(400, "bad_request", "body is required")
                return
            message = state.send_sms(state.conversations[conv_id], text)
            self._send_json(201, {"message": message})
            return

        if path == "/api/v1/messages":
            address = str(body.get("to") or "").strip()
            text = str(body.get("body") or "").strip()
            if not address or not text:
                self._send_error_json(400, "bad_request", "to and body are required")
                return
            with state.lock:
                conv = state._conversation_for(address)
            message = state.send_sms(conv, text)
            self._send_json(201, {"conversation_id": conv["id"], "message": message})
            return

        match = re.fullmatch(r"/api/v1/conversations/([^/]+)/read", path)
        if match:
            conv_id = unquote(match.group(1))
            conv = state.conversations.get(conv_id)
            if conv is None:
                self._send_error_json(404, "not_found", "No such conversation")
                return
            with state.lock:
                conv["unread"] = 0
            self._send_json(200, {"ok": True})
            return

        if path == "/api/v1/calls":
            address = str(body.get("to") or "").strip()
            if not address:
                self._send_error_json(400, "bad_request", "to is required")
                return
            # One active call in v1: dialing while a call exists must not
            # silently orphan the first one.
            if state.active_call() is not None:
                self._send_error_json(400, "bad_request", "A call is already active")
                return
            self._send_json(201, {"call": state.dial(address)})
            return

        match = re.fullmatch(r"/api/v1/calls/([^/]+)/(answer|hangup|dtmf)", path)
        if match:
            call_id = unquote(match.group(1))
            action = match.group(2)
            if call_id not in state.calls:
                self._send_error_json(404, "not_found", "No such call")
                return
            if action == "answer":
                call = state.answer_call(call_id)
                if call is None:
                    self._send_error_json(400, "bad_request", "Call is not ringing")
                else:
                    self._send_json(200, {"call": call})
            elif action == "hangup":
                state.hangup_call(call_id)
                self._send_json(200, {"call": None})
            else:  # dtmf
                digit = str(body.get("digit") or "")
                # PROTOCOL.md: exactly one character from 0-9, * or #.
                if len(digit) != 1 or digit not in "0123456789*#":
                    self._send_error_json(400, "bad_request", "digit must be one of 0-9 * #")
                elif not state.dtmf(call_id, digit):
                    self._send_error_json(400, "bad_request", "No active call")
                else:
                    self._send_json(200, {"ok": True})
            return

        self._send_error_json(404, "not_found", "No such endpoint")


class MockServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main(argv=None):
    parser = argparse.ArgumentParser(description="Mock phone server implementing PROTOCOL.md")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--token", default="test-token")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    server = MockServer((args.host, args.port), MockHandler)
    server.state = PhoneState(args.token)
    server.quiet = args.quiet
    print(f"[mockphone] listening on http://{args.host}:{args.port}  token={args.token}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[mockphone] bye")
    finally:
        # Wake the SSE handlers so server_close() doesn't sit on them.
        server.state.close_streams()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
