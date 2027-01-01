"""Network client for the acreetion-phone protocol (see PROTOCOL.md).

The phone is the server; this talks to it over the LAN using only the
standard library, so the desktop app's only dependency is GTK + libadwaita.

Everything that touches the network runs on worker threads so the GTK main
loop never blocks. Every callback is handed back with GLib.idle_add, never
invoked on a worker thread: GTK widgets may only be touched from the main
loop, and a network thread touching a widget is how you get random crashes
a week later.

Each scheduled callback carries the run id it was created under; once
configure()/stop() moves on to another phone, late callbacks and late HTTP
replies from the old run are dropped instead of being applied to the new
phone's window.
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request

from gi.repository import GLib

DEFAULT_PORT = 8790

# The event stream is read under these bounds so a broken or hostile stream
# can't grow desktop memory without limit: one line, and all the data: lines
# of one event together.
MAX_EVENT_LINE = 64 * 1024
MAX_EVENT_BYTES = 1024 * 1024


class ApiError(Exception):
    """An error from the phone, or from trying to reach it."""

    def __init__(self, message, code="network", status=0):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


class _StreamError(Exception):
    """The phone sent an event stream we refuse to buffer."""


class _SameOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow redirects only while they stay on the configured phone.

    urllib's default handler copies the Authorization header to any redirect
    target, including another host. The bearer token is the key to the
    phone's texts and calls; it must never reach anything but the phone the
    user configured.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old = urllib.parse.urlsplit(req.full_url)
        new = urllib.parse.urlsplit(newurl)
        if (old.scheme, old.hostname, old.port) != (new.scheme, new.hostname, new.port):
            raise urllib.error.HTTPError(newurl, code, "Refusing redirect to another host", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_SameOriginRedirectHandler())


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
            args=(self._stop, run_id, dict(self._config)),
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
        GLib.idle_add(self._deliver_state, self._run_id, state, detail)

    def _deliver_state(self, run_id, state, detail):
        # State queued by a run that has since been replaced must not
        # overwrite the new phone's state.
        if run_id == self._run_id and self._on_state is not None:
            self._on_state(state, detail)
        return False

    # -- event stream (SSE) ----------------------------------------------

    def _sse_loop(self, stop, run_id, config):
        backoff = 1.0
        while not stop.is_set():
            response = None
            try:
                request = urllib.request.Request(
                    self._url(config, "/api/v1/events"),
                    headers=self._headers(config, accept="text/event-stream"),
                )
                request.add_header("Cache-Control", "no-cache")
                request.add_header("Accept-Encoding", "identity")
                # 30 s read timeout; the phone pings every 10 s, so silence
                # that long means the connection is dead, not idle.
                response = _OPENER.open(request, timeout=30)
                if run_id != self._run_id:
                    response.close()
                    return
                self._sse_response = response
                self._set_state("connected", "")
                backoff = 1.0
                self._read_events(response, stop, run_id)
                if not stop.is_set():
                    self._set_state("disconnected", "The phone closed the event stream")
            except _StreamError as exc:
                if not stop.is_set():
                    self._set_state("disconnected", str(exc))
                    backoff = 5.0
            except urllib.error.HTTPError as exc:
                if not stop.is_set():
                    if exc.code == 401:
                        self._set_state("disconnected", "The phone rejected the token")
                        backoff = 5.0
                    else:
                        self._set_state("disconnected", f"The phone answered HTTP {exc.code}")
            except Exception as exc:
                if not stop.is_set():
                    self._set_state("disconnected", self._friendly_error(config, exc))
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

    def _read_events(self, response, stop, run_id):
        event = None
        data_lines = []
        data_size = 0
        while True:
            # Bounded read: a stream that never sends a newline must not
            # grow memory without limit.
            raw = response.readline(MAX_EVENT_LINE + 1)
            if not raw:
                return
            if len(raw) > MAX_EVENT_LINE:
                raise _StreamError(f"The phone's event stream sent a line over {MAX_EVENT_LINE} bytes")
            if stop.is_set():
                return
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line == "":
                if data_lines:
                    self._dispatch(run_id, event or "message", "\n".join(data_lines))
                event = None
                data_lines = []
                data_size = 0
            elif line.startswith(":"):
                continue  # heartbeat
            elif line.startswith("event:"):
                event = line[len("event:"):].strip()
            elif line.startswith("data:"):
                value = line[len("data:"):]
                if value.startswith(" "):
                    value = value[1:]
                data_size += len(value)
                if data_size > MAX_EVENT_BYTES:
                    raise _StreamError(f"The phone's event stream sent an event over {MAX_EVENT_BYTES} bytes")
                data_lines.append(value)

    def _dispatch(self, run_id, event, payload):
        if event == "hello":
            # Handshake only; state "connected" already says the same thing.
            return
        try:
            data = json.loads(payload) if payload else {}
        except ValueError:
            return
        GLib.idle_add(self._deliver_event, run_id, event, data)

    def _deliver_event(self, run_id, event, data):
        if run_id == self._run_id and self._on_event is not None:
            self._on_event(event, data)
        return False

    # -- HTTP requests --------------------------------------------------

    def _url(self, config, path):
        scheme = config.get("scheme") or "http"
        host = str(config.get("host", "")).strip()
        if ":" in host and not host.startswith("["):
            # Bare IPv6 literal: needs brackets before :port or the URL
            # doesn't parse.
            host = f"[{host}]"
        port = int(config.get("port") or DEFAULT_PORT)
        return f"{scheme}://{host}:{port}{path}"

    def _headers(self, config, accept="application/json"):
        return {
            "Accept": accept,
            "Authorization": "Bearer " + str(config.get("token", "")),
        }

    def _friendly_error(self, config, exc):
        host = config.get("host", "")
        port = config.get("port", DEFAULT_PORT)
        reason = getattr(exc, "reason", None) or str(exc) or exc.__class__.__name__
        return f"Can't reach the phone at {host}:{port} ({reason})"

    def _request(self, run_id, config, method, path, body, callback):
        try:
            data = None
            headers = self._headers(config)
            if body is not None:
                data = json.dumps(body).encode("utf-8")
                headers["Content-Type"] = "application/json"
            request = urllib.request.Request(
                self._url(config, path), data=data, method=method, headers=headers
            )
            try:
                with _OPENER.open(request, timeout=15) as response:
                    raw = response.read()
            except urllib.error.HTTPError as exc:
                raw = b""
                try:
                    raw = exc.read()
                except Exception:
                    pass
                self._deliver(run_id, callback, None, self._http_error(exc.code, raw))
                return
            result = json.loads(raw.decode("utf-8")) if raw.strip() else {}
            self._deliver(run_id, callback, result, None)
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            self._deliver(run_id, callback, None, ApiError(self._friendly_error(config, exc), "unreachable"))
        except Exception as exc:
            self._deliver(run_id, callback, None, ApiError(str(exc) or exc.__class__.__name__))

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

    def _deliver(self, run_id, callback, result, error):
        if callback is None:
            return
        GLib.idle_add(self._deliver_callback, run_id, callback, result, error)

    def _deliver_callback(self, run_id, callback, result, error):
        # A reply from a run that has been superseded belongs to the old
        # phone: drop it rather than applying it to the new one's window.
        if run_id == self._run_id:
            callback(result, error)
        return False

    def _call(self, method, path, body=None, callback=None):
        # Snapshot the target when the request is submitted: if settings
        # change while the worker thread is starting, an SMS or call must
        # still go to the phone it was addressed to, with that token.
        run_id = self._run_id
        config = dict(self._config)
        if not str(config.get("host", "")).strip():
            if callback is not None:
                GLib.idle_add(self._deliver_callback, run_id, callback, None,
                              ApiError("No phone address set", "unconfigured"))
            return
        threading.Thread(
            target=self._request,
            args=(run_id, config, method, path, body, callback),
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
