"""Network client for the acreetion-phone protocol (see PROTOCOL.md).

The phone is the server; this talks to it over the LAN using only the
standard library, so the desktop app's only dependency is GTK + libadwaita.

Everything that touches the network runs on worker threads so the GTK main
loop never blocks. Every callback is handed back with GLib.idle_add, never
invoked on a worker thread: GTK widgets may only be touched from the main
loop, and a network thread touching a widget is how you get random crashes
a week later.
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request

from gi.repository import GLib

DEFAULT_PORT = 8790


class ApiError(Exception):
    """An error from the phone, or from trying to reach it."""

    def __init__(self, message, code="network", status=0):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


def _quote(value):
    return urllib.parse.quote(str(value), safe="")


class PhoneClient:
    def __init__(self, config):
        self._config = dict(config)
        self._stop = threading.Event()
        self._sse_response = None
        self._run_id = 0
        self._state = "disconnected"
        self._on_event = None
        self._on_state = None

    # -- configuration --------------------------------------------------

    def set_handlers(self, on_event, on_state):
        """on_event(event_name, payload_dict), on_state(state, detail)."""
        self._on_event = on_event
        self._on_state = on_state

    def configure(self, config):
        """Point at a new phone (or new token) and reconnect."""
        self.stop()
        self._config = dict(config)
        self.start()

    def has_target(self):
        return bool(str(self._config.get("host", "")).strip())

    # -- lifecycle ------------------------------------------------------

    def start(self):
        self._stop = threading.Event()
        self._run_id += 1
        run_id = self._run_id
        if not self.has_target():
            # Nothing to connect to yet: the window shows the "set up your
            # phone" banner and Settings is where that gets fixed.
            self._set_state("unconfigured", "No phone address set")
            return
        self._set_state("connecting", "")
        threading.Thread(
            target=self._sse_loop,
            args=(self._stop, run_id),
            name="phone-events",
            daemon=True,
        ).start()

    def stop(self):
        self._run_id += 1
        self._stop.set()
        # Deliberately NOT closing the response from here: the event thread
        # is blocked in readline() on it, and closing a buffered reader from
        # another thread waits for that read to return — up to a full 10 s
        # ping interval of frozen UI on Retry or Save. The event thread sees
        # the stop flag on its next line (the phone pings every 10 s) and
        # closes its own response. This returns immediately.
        self._sse_response = None

    # -- state ----------------------------------------------------------

    def _set_state(self, state, detail=""):
        self._state = state
        GLib.idle_add(self._deliver_state, state, detail)

    def _deliver_state(self, state, detail):
        if self._on_state is not None:
            self._on_state(state, detail)
        return False

    # -- event stream (SSE) ----------------------------------------------

    def _sse_loop(self, stop, run_id):
        backoff = 1.0
        while not stop.is_set():
            response = None
            try:
                request = urllib.request.Request(
                    self._url("/api/v1/events"),
                    headers=self._headers(accept="text/event-stream"),
                )
                request.add_header("Cache-Control", "no-cache")
                request.add_header("Accept-Encoding", "identity")
                # 30 s read timeout; the phone pings every 10 s, so silence
                # that long means the connection is dead, not idle.
                response = urllib.request.urlopen(request, timeout=30)
                if run_id != self._run_id:
                    response.close()
                    return
                self._sse_response = response
                self._set_state("connected", "")
                backoff = 1.0
                self._read_events(response, stop)
                if not stop.is_set():
                    self._set_state("disconnected", "The phone closed the event stream")
            except urllib.error.HTTPError as exc:
                if not stop.is_set():
                    if exc.code == 401:
                        self._set_state("disconnected", "The phone rejected the token")
                        backoff = 5.0
                    else:
                        self._set_state("disconnected", f"The phone answered HTTP {exc.code}")
            except Exception as exc:
                if not stop.is_set():
                    self._set_state("disconnected", self._friendly_error(exc))
            finally:
                if response is not None:
                    try:
                        response.close()
                    except Exception:
                        pass
                if run_id == self._run_id:
                    self._sse_response = None
            if stop.is_set():
                return
            stop.wait(backoff)
            backoff = min(backoff * 1.5, 5.0)

    def _read_events(self, response, stop):
        event = None
        data_lines = []
        for raw in response:
            if stop.is_set():
                return
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line == "":
                if data_lines:
                    self._dispatch(event or "message", "\n".join(data_lines))
                event = None
                data_lines = []
            elif line.startswith(":"):
                continue  # heartbeat
            elif line.startswith("event:"):
                event = line[len("event:"):].strip()
            elif line.startswith("data:"):
                value = line[len("data:"):]
                if value.startswith(" "):
                    value = value[1:]
                data_lines.append(value)

    def _dispatch(self, event, payload):
        if event == "hello":
            # Handshake only; state "connected" already says the same thing.
            return
        try:
            data = json.loads(payload) if payload else {}
        except ValueError:
            return
        GLib.idle_add(self._deliver_event, event, data)

    def _deliver_event(self, event, data):
        if self._on_event is not None:
            self._on_event(event, data)
        return False

    # -- HTTP requests --------------------------------------------------

    def _url(self, path):
        scheme = self._config.get("scheme") or "http"
        host = str(self._config.get("host", "")).strip()
        port = int(self._config.get("port") or DEFAULT_PORT)
        return f"{scheme}://{host}:{port}{path}"

    def _headers(self, accept="application/json"):
        return {
            "Accept": accept,
            "Authorization": "Bearer " + str(self._config.get("token", "")),
        }

    def _friendly_error(self, exc):
        host = self._config.get("host", "")
        port = self._config.get("port", DEFAULT_PORT)
        reason = getattr(exc, "reason", None) or str(exc) or exc.__class__.__name__
        return f"Can't reach the phone at {host}:{port} ({reason})"

    def _request(self, method, path, body, callback):
        try:
            data = None
            headers = self._headers()
            if body is not None:
                data = json.dumps(body).encode("utf-8")
                headers["Content-Type"] = "application/json"
            request = urllib.request.Request(
                self._url(path), data=data, method=method, headers=headers
            )
            try:
                with urllib.request.urlopen(request, timeout=15) as response:
                    raw = response.read()
            except urllib.error.HTTPError as exc:
                raw = b""
                try:
                    raw = exc.read()
                except Exception:
                    pass
                self._deliver(callback, None, self._http_error(exc.code, raw))
                return
            result = json.loads(raw.decode("utf-8")) if raw.strip() else {}
            self._deliver(callback, result, None)
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            self._deliver(callback, None, ApiError(self._friendly_error(exc), "unreachable"))
        except Exception as exc:
            self._deliver(callback, None, ApiError(str(exc) or exc.__class__.__name__))

    def _http_error(self, status, raw):
        code = "http_error"
        message = f"The phone answered HTTP {status}"
        try:
            body = json.loads(raw.decode("utf-8"))
            error = body.get("error") or {}
            code = error.get("code", code)
            message = error.get("message") or message
        except Exception:
            pass
        if status == 401:
            code = "unauthorized"
            message = "The phone rejected the token"
        return ApiError(message, code, status)

    def _deliver(self, callback, result, error):
        if callback is None:
            return
        GLib.idle_add(callback, result, error)

    def _call(self, method, path, body=None, callback=None):
        if not self.has_target():
            if callback is not None:
                GLib.idle_add(callback, None, ApiError("No phone address set", "unconfigured"))
            return
        threading.Thread(
            target=self._request,
            args=(method, path, body, callback),
            name="phone-request",
            daemon=True,
        ).start()

    def _get(self, path, callback=None):
        self._call("GET", path, None, callback)

    def _post(self, path, body=None, callback=None):
        self._call("POST", path, body if body is not None else {}, callback)

    # -- API (see PROTOCOL.md) ------------------------------------------

    def health(self, callback=None):
        self._get("/api/v1/health", callback)

    def list_conversations(self, callback=None, limit=50):
        self._get(f"/api/v1/conversations?limit={int(limit)}", callback)

    def get_messages(self, conversation_id, callback=None, limit=200):
        self._get(
            f"/api/v1/conversations/{_quote(conversation_id)}/messages?limit={int(limit)}",
            callback,
        )

    def send_message(self, conversation_id, body, callback=None):
        self._post(
            f"/api/v1/conversations/{_quote(conversation_id)}/messages",
            {"body": body},
            callback,
        )

    def send_to(self, address, body, callback=None):
        self._post("/api/v1/messages", {"to": address, "body": body}, callback)

    def mark_read(self, conversation_id, callback=None):
        self._post(f"/api/v1/conversations/{_quote(conversation_id)}/read", {}, callback)

    def dial(self, address, callback=None):
        self._post("/api/v1/calls", {"to": address}, callback)

    def active_call(self, callback=None):
        self._get("/api/v1/calls/active", callback)

    def answer_call(self, call_id, callback=None):
        self._post(f"/api/v1/calls/{_quote(call_id)}/answer", {}, callback)

    def hangup_call(self, call_id, callback=None):
        self._post(f"/api/v1/calls/{_quote(call_id)}/hangup", {}, callback)

    def send_dtmf(self, call_id, digit, callback=None):
        self._post(f"/api/v1/calls/{_quote(call_id)}/dtmf", {"digit": digit}, callback)
