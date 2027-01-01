"""Call window: dial pad, incoming call, in-call controls.

The call audio stays on the phone — this window is the remote control:
place the call, answer or decline an incoming one, send DTMF, hang up.
"""
from __future__ import annotations

from gi.repository import Adw, Gtk

KEYS = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "*", "0", "#"]

STATE_TEXT = {
    "dialing": "Dialing…",
    "ringing": "Ringing…",
    "active": "In call",
    "held": "On hold",
}


class CallWindow(Gtk.Window):
    def __init__(self, parent, client):
        super().__init__(title="Call", transient_for=parent, modal=False, resizable=False)
        self.set_default_size(340, -1)
        # Hidden, not destroyed: the window is reused for every call, so
        # close just means "put it away".
        self.set_hide_on_close(True)

        self.client = client
        self.call = None
        self._dial_error_timeout = None

        self._build()

    def _build(self):
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.add_named(self._build_dial_page(), "dial")
        self.stack.add_named(self._build_call_page(), "call")
        toolbar.set_content(self.stack)
        self.set_child(toolbar)

    def _build_dial_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(16)
        box.set_margin_end(16)

        self.dial_entry = Gtk.Entry()
        self.dial_entry.set_placeholder_text("Phone number")
        self.dial_entry.set_input_purpose(Gtk.InputPurpose.PHONE)
        self.dial_entry.set_alignment(0.5)
        self.dial_entry.connect("activate", self._on_dial)
        box.append(self.dial_entry)

        self.dial_error = Gtk.Label()
        self.dial_error.add_css_class("dim-label")
        self.dial_error.set_wrap(True)
        self.dial_error.set_visible(False)
        box.append(self.dial_error)

        box.append(self._build_keypad(self._on_dial_key))

        self.dial_button = Gtk.Button(label="Call")
        self.dial_button.add_css_class("suggested-action")
        self.dial_button.add_css_class("pill")
        self.dial_button.connect("clicked", self._on_dial)
        box.append(self.dial_button)
        return box

    def _build_call_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(20)
        box.set_margin_bottom(20)
        box.set_margin_start(20)
        box.set_margin_end(20)

        self.call_name = Gtk.Label()
        self.call_name.add_css_class("title-1")
        self.call_name.set_wrap(True)
        self.call_name.set_justify(Gtk.Justification.CENTER)
        box.append(self.call_name)

        self.call_detail = Gtk.Label()
        self.call_detail.add_css_class("dim-label")
        box.append(self.call_detail)

        self.call_state = Gtk.Label()
        self.call_state.add_css_class("call-state")
        box.append(self.call_state)

        self.call_keypad_wrap = Gtk.Box()
        self.call_keypad_wrap.set_halign(Gtk.Align.CENTER)
        self.call_keypad_wrap.set_margin_top(8)
        self.call_keypad_wrap.set_margin_bottom(8)
        self.call_keypad_wrap.append(self._build_keypad(self._on_call_key))
        self.call_keypad_wrap.set_visible(False)
        box.append(self.call_keypad_wrap)

        self.call_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.call_actions.set_halign(Gtk.Align.CENTER)
        self.call_actions.set_margin_top(8)
        box.append(self.call_actions)
        return box

    def _build_keypad(self, on_key):
        grid = Gtk.Grid()
        grid.set_row_spacing(8)
        grid.set_column_spacing(8)
        grid.set_halign(Gtk.Align.CENTER)
        for index, key in enumerate(KEYS):
            button = Gtk.Button(label=key)
            button.add_css_class("keypad-button")
            # GTK4 CSS has no min-width/min-height, so the tap-target size
            # lives here, not in style.css (measured: min-width is ignored).
            button.set_size_request(84, 48)
            button.connect("clicked", lambda _b, k=key: on_key(k))
            grid.attach(button, index % 3, index // 3, 1, 1)
        return grid

    # -- dial page ------------------------------------------------------

    def show_dial(self, address=""):
        # A call in progress owns this window: the Call button brings its
        # controls back instead of replacing them with the dial pad.
        if self.call is not None and self.call.get("state") != "ended":
            self._refresh_call_page(self.call)
            self.stack.set_visible_child_name("call")
            self.present()
            return
        self.call = None
        self.dial_error.set_visible(False)
        self.dial_entry.set_text(address or "")
        self.stack.set_visible_child_name("dial")
        self.present()

    def clear_call_if(self, call_id):
        """Recovery found no active call: drop a call page only if it is still
        the call that was there when recovery started. A dial page stays put —
        reconnecting must not hide the dial pad."""
        if (
            self.call is not None
            and self.call.get("id") == call_id
            and self.stack.get_visible_child_name() == "call"
        ):
            self.call = None
            self.hide()

    def _on_dial_key(self, key):
        self.dial_entry.set_text(self.dial_entry.get_text() + key)

    def _on_dial(self, *args):
        number = self.dial_entry.get_text().strip()
        if not number:
            self._show_dial_error("Enter a number first")
            return
        self.dial_error.set_visible(False)
        self.client.dial(number, self._on_dial_response)

    def _on_dial_response(self, result, error):
        if error is not None or not result:
            self._show_dial_error(
                ("Couldn't call: " + error.message) if error else "Couldn't place the call"
            )
            return
        call = result.get("call") or {}
        current = self.call
        if current is not None:
            if current.get("id") != call.get("id"):
                return  # a different call is already on screen
            if current.get("state") != "dialing":
                return  # a call.updated event already moved this call on
        self.handle_call(call)

    def _show_dial_error(self, message):
        self.dial_error.set_label(message)
        self.dial_error.set_visible(True)

    # -- call page ------------------------------------------------------

    def handle_call(self, call):
        """Show/update the call page from a Call object (or clear it)."""
        if call is None or call.get("state") == "ended":
            # An ended event for call A must not wipe out call B's screen.
            if call is None or self.call is None or self.call.get("id") == call.get("id"):
                self.call = None
                self.hide()
            return
        self.call = call
        self._refresh_call_page(call)
        self.stack.set_visible_child_name("call")
        self.present()

    def _refresh_call_page(self, call):
        address = call.get("address") or ""
        name = call.get("name") or address or "Unknown number"
        self.call_name.set_label(name)
        self.call_detail.set_label(address if call.get("name") else "")

        state = call.get("state")
        direction = call.get("direction")
        incoming_ring = state == "ringing" and direction == "in"
        if incoming_ring:
            self.call_state.set_label("Incoming call")
        else:
            self.call_state.set_label(STATE_TEXT.get(state, state or ""))

        self.call_keypad_wrap.set_visible(state in ("active", "held"))

        if incoming_ring:
            buttons = [
                ("Decline", "destructive-action", self._on_decline),
                ("Answer", "suggested-action", self._on_answer),
            ]
        elif state in ("dialing", "ringing"):
            buttons = [("Cancel", "destructive-action", self._on_hangup)]
        else:
            buttons = [("Hang up", "destructive-action", self._on_hangup)]
        self._set_actions(buttons)

    def _set_actions(self, buttons):
        while (child := self.call_actions.get_first_child()) is not None:
            self.call_actions.remove(child)
        for label, css_class, handler in buttons:
            button = Gtk.Button(label=label)
            button.add_css_class(css_class)
            button.add_css_class("pill")
            button.connect("clicked", handler)
            self.call_actions.append(button)

    def _on_answer(self, *args):
        self._call_action(self.client.answer_call)

    def _on_decline(self, *args):
        self._call_action(self.client.hangup_call)

    def _on_hangup(self, *args):
        self._call_action(self.client.hangup_call)

    def _call_action(self, action):
        if self.call is None:
            return
        call_id = self.call["id"]
        action(call_id, lambda result, error: self._on_call_response(call_id, result, error))

    def _on_call_response(self, call_id, result, error):
        # A late reply for call A must not touch call B that is on screen now.
        if self.call is None or self.call.get("id") != call_id:
            return
        if error is not None:
            self.call_state.set_label(error.message)
            return
        if result and "call" in result:
            self.handle_call(result.get("call"))

    def _on_call_key(self, key):
        if self.call is None:
            return
        if self.call.get("state") in ("active", "held"):
            self.client.send_dtmf(self.call["id"], key)
