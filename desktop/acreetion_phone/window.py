"""Main window for acreetion-phone: conversations, thread view, compose."""
from __future__ import annotations

import time

from gi.repository import Adw, Gio, GLib, Gtk, Pango

from .callwindow import CallWindow
from .settings import SettingsWindow


def _format_stamp(timestamp_ms):
    if not timestamp_ms:
        return ""
    when = time.localtime(timestamp_ms / 1000)
    now = time.localtime()
    if when.tm_year == now.tm_year and when.tm_yday == now.tm_yday:
        return time.strftime("%H:%M", when)
    if when.tm_year == now.tm_year:
        return time.strftime("%b %d", when)
    return time.strftime("%Y-%m-%d", when)


def _format_message_time(timestamp_ms):
    if not timestamp_ms:
        return ""
    when = time.localtime(timestamp_ms / 1000)
    now = time.localtime()
    if when.tm_year == now.tm_year and when.tm_yday == now.tm_yday:
        return time.strftime("%H:%M", when)
    if when.tm_year == now.tm_year:
        return time.strftime("%b %d, %H:%M", when)
    return time.strftime("%Y-%m-%d %H:%M", when)


def _display_name(conv_or_msg):
    return conv_or_msg.get("name") or conv_or_msg.get("address") or "Unknown number"


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, application, config, client, problems=None):
        super().__init__(application=application)
        self.config = dict(config)
        self.client = client
        self.set_title("Phone")
        self.set_default_size(1000, 720)

        self._conversations = {}       # id -> conversation dict
        self._conv_order = []          # conversation ids, newest first
        self._conversation_rows = {}   # id -> Gtk.ListBoxRow (strong ref, doubles as id lookup)
        self._current_conv = None
        self._selected_address = ""
        self._messages = {}            # conversation id -> list of message dicts
        self._bubble_meta = {}         # message id -> Gtk.Label (timestamp/status line)
        self._drafts = {}              # conversation id -> unsent text typed in its entry
        self._pending_updates = {}     # message id -> sms.updated that outran its message
        self._problems = list(problems or [])
        self._call_window = None
        self._settings_window = None
        self._error_timeout = None
        self._state = "disconnected"

        self._build_ui()

        self.client.set_handlers(self._on_event, self._on_state)
        if self._problems:
            # The saved settings contain values we refuse to use (never
            # silently substituted): don't connect anywhere the user didn't
            # configure — say what's wrong and send them to Settings.
            self._state = "needs_fix"
            self.banner.set_title("Saved settings need a fix: " + "; ".join(self._problems))
            self.banner.set_button_label("Settings")
            self.banner.set_revealed(True)
        else:
            self.client.start()

    # -- UI construction ------------------------------------------------

    def _build_ui(self):
        self.split = Adw.NavigationSplitView()
        self.split.set_min_sidebar_width(300)
        self.split.set_max_sidebar_width(400)
        self.split.set_sidebar_width_fraction(0.32)
        self.split.set_sidebar(self._build_sidebar())
        self.split.set_content(self._build_content())
        # Collapsed (narrow window): land on the conversation list, not an
        # empty thread.
        self.split.set_show_content(False)
        self.set_content(self.split)

        refresh_action = Gio.SimpleAction.new("refresh", None)
        refresh_action.connect("activate", lambda *a: self._refresh_conversations())
        self.add_action(refresh_action)

        # Dial pad without needing a conversation first (an empty inbox used
        # to leave no way to place a call from the desktop at all).
        dial_action = Gio.SimpleAction.new("dial", None)
        dial_action.connect("activate", lambda *a: self._get_call_window().show_dial(""))
        self.add_action(dial_action)

        settings_action = Gio.SimpleAction.new("settings", None)
        settings_action.connect("activate", self._open_settings)
        self.add_action(settings_action)

        self._update_compose_state()
        self.connect("close-request", self._on_close_request)

    def _build_sidebar(self):
        page = Adw.NavigationPage(title="Messages", tag="conversations")
        toolbar = Adw.ToolbarView()

        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="Messages"))

        new_button = Gtk.Button(icon_name="list-add-symbolic")
        new_button.set_tooltip_text("New message")
        new_button.connect("clicked", self._on_new_message)
        header.pack_start(new_button)

        menu = Gio.Menu()
        menu.append("Dial number…", "win.dial")
        menu.append("Refresh", "win.refresh")
        menu.append("Settings…", "win.settings")
        menu_button = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu)
        menu_button.set_tooltip_text("Menu")
        header.pack_end(menu_button)
        toolbar.add_top_bar(header)

        self.banner = Adw.Banner()
        self.banner.set_revealed(False)
        self.banner.connect("button-clicked", self._on_banner_button)
        toolbar.add_top_bar(self.banner)

        self.conv_list = Gtk.ListBox()
        self.conv_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.conv_list.set_activate_on_single_click(True)
        self.conv_list.add_css_class("navigation-sidebar")
        self.conv_list.connect("row-activated", self._on_row_activated)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        scrolled.set_child(self.conv_list)

        empty = Gtk.Label(label="No conversations yet")
        empty.add_css_class("dim-label")
        empty.set_halign(Gtk.Align.CENTER)
        empty.set_valign(Gtk.Align.CENTER)

        self.sidebar_stack = Gtk.Stack()
        self.sidebar_stack.set_vexpand(True)
        self.sidebar_stack.add_named(scrolled, "list")
        self.sidebar_stack.add_named(empty, "empty")
        self.sidebar_stack.set_visible_child_name("empty")
        toolbar.set_content(self.sidebar_stack)

        page.set_child(toolbar)
        return page

    def _build_content(self):
        page = Adw.NavigationPage(title="Conversation", tag="thread")
        toolbar = Adw.ToolbarView()

        self.thread_title = Adw.WindowTitle(title="", subtitle="")
        header = Adw.HeaderBar()
        header.set_title_widget(self.thread_title)

        self.call_button = Gtk.Button(icon_name="call-start-symbolic")
        self.call_button.set_tooltip_text("Call")
        self.call_button.connect("clicked", self._on_call_clicked)
        header.pack_end(self.call_button)
        toolbar.add_top_bar(header)

        self.thread_banner = Adw.Banner()
        self.thread_banner.set_revealed(False)
        toolbar.add_top_bar(self.thread_banner)

        self.content_stack = Gtk.Stack()
        self.content_stack.set_vexpand(True)
        self.content_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        placeholder = Gtk.Label(label="Select a conversation")
        placeholder.add_css_class("dim-label")
        placeholder.set_halign(Gtk.Align.CENTER)
        placeholder.set_valign(Gtk.Align.CENTER)
        self.content_stack.add_named(placeholder, "empty")

        loading = Gtk.Spinner()
        loading.set_halign(Gtk.Align.CENTER)
        loading.set_valign(Gtk.Align.CENTER)
        loading.start()
        self.content_stack.add_named(loading, "loading")

        self.thread_scroll = Gtk.ScrolledWindow()
        self.thread_scroll.set_vexpand(True)
        self.thread_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.thread_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        # Messages sit at the bottom of the view like every messenger, and
        # scroll up once there are more of them than fit.
        self.thread_box.set_valign(Gtk.Align.END)
        self.thread_box.set_margin_top(16)
        self.thread_box.set_margin_bottom(16)
        self.thread_box.set_margin_start(16)
        self.thread_box.set_margin_end(16)
        self.thread_scroll.set_child(self.thread_box)
        self.content_stack.add_named(self.thread_scroll, "thread")

        toolbar.set_content(self.content_stack)

        compose = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        compose.set_margin_top(8)
        compose.set_margin_bottom(8)
        compose.set_margin_start(10)
        compose.set_margin_end(10)

        self.entry = Gtk.Entry()
        self.entry.set_placeholder_text("Text message")
        self.entry.set_hexpand(True)
        self.entry.connect("activate", self._on_send)
        compose.append(self.entry)

        self.send_button = Gtk.Button(label="Send")
        self.send_button.add_css_class("suggested-action")
        self.send_button.connect("clicked", self._on_send)
        compose.append(self.send_button)

        toolbar.add_bottom_bar(compose)

        page.set_child(toolbar)
        return page

    def _update_compose_state(self):
        has_conv = self._current_conv is not None
        self.entry.set_sensitive(has_conv)
        self.send_button.set_sensitive(has_conv)
        self.call_button.set_sensitive(bool(self._selected_address))

    # -- connection state -----------------------------------------------

    def _on_state(self, state, detail):
        self._state = state
        if state == "connected":
            self.banner.set_revealed(False)
            self._refresh_conversations()
            self._refresh_active_call()
            if self._current_conv:
                conv_id = self._current_conv
                self.client.get_messages(
                    conv_id, lambda res, err: self._on_messages(conv_id, res, err)
                )
        elif state == "connecting":
            self.banner.set_title("Connecting to the phone…")
            self.banner.set_button_label("")
            self.banner.set_revealed(True)
        elif state == "unconfigured":
            self.banner.set_title("No phone set up yet — add its address in Settings.")
            self.banner.set_button_label("Settings")
            self.banner.set_revealed(True)
        else:  # disconnected
            self.banner.set_title(detail or "Can't reach the phone")
            self.banner.set_button_label("Retry")
            self.banner.set_revealed(True)

    def _on_banner_button(self, *args):
        if self._state in ("unconfigured", "needs_fix"):
            self._open_settings()
        else:
            # configure() stops the old stream and starts a fresh one.
            self.client.configure(self.config)

    # -- conversations list ---------------------------------------------

    def _refresh_conversations(self, then=None):
        # The continuation rides on this request's own callback: two
        # overlapping refreshes must not overwrite each other's continuation.
        self.client.list_conversations(
            lambda result, error: self._on_conversations(result, error, then)
        )

    def _on_conversations(self, result, error, then=None):
        if error is not None or not result:
            return
        conversations = {}
        for conv in result.get("conversations", []):
            conversations[conv["id"]] = conv
        self._conversations = conversations
        self._conv_order = sorted(
            conversations,
            key=lambda cid: conversations[cid].get("timestamp_ms", 0),
            reverse=True,
        )
        self._render_conversations()
        if then is not None:
            then()

    def _render_conversations(self):
        while (child := self.conv_list.get_first_child()) is not None:
            self.conv_list.remove(child)
        self._conversation_rows = {}
        for conv_id in self._conv_order:
            row = self._build_row(self._conversations[conv_id])
            self._conversation_rows[conv_id] = row
            self.conv_list.append(row)
        if self._current_conv in self._conversation_rows:
            self.conv_list.select_row(self._conversation_rows[self._current_conv])
        self.sidebar_stack.set_visible_child_name("list" if self._conv_order else "empty")

    def _build_row(self, conv):
        row = Gtk.ListBoxRow()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.set_margin_top(10)
        box.set_margin_bottom(10)
        box.set_margin_start(12)
        box.set_margin_end(12)

        avatar = Adw.Avatar()
        avatar.set_text(_display_name(conv))
        avatar.set_show_initials(True)
        avatar.set_size(40)
        avatar.set_valign(Gtk.Align.CENTER)
        box.append(avatar)

        middle = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        middle.set_hexpand(True)
        middle.set_valign(Gtk.Align.CENTER)

        title = Gtk.Label(label=_display_name(conv))
        title.set_xalign(0)
        title.set_hexpand(True)
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.add_css_class("heading")
        middle.append(title)

        preview_text = "No messages"
        last = conv.get("last_message")
        if last:
            body = last.get("body") or ""
            preview_text = ("You: " + body) if last.get("direction") == "out" else body
        preview = Gtk.Label(label=preview_text)
        preview.set_xalign(0)
        preview.set_hexpand(True)
        preview.set_ellipsize(Pango.EllipsizeMode.END)
        preview.add_css_class("dim-label")
        middle.append(preview)
        box.append(middle)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        right.set_valign(Gtk.Align.CENTER)
        right.set_halign(Gtk.Align.END)

        stamp = Gtk.Label(label=_format_stamp(conv.get("timestamp_ms", 0)))
        stamp.add_css_class("caption")
        stamp.add_css_class("dim-label")
        stamp.set_halign(Gtk.Align.END)
        right.append(stamp)

        unread = int(conv.get("unread") or 0)
        if unread > 0:
            badge = Gtk.Label(label="9+" if unread > 9 else str(unread))
            badge.add_css_class("unread-badge")
            badge.set_halign(Gtk.Align.END)
            right.append(badge)

        box.append(right)
        row.set_child(box)
        return row

    def _on_row_activated(self, listbox, row):
        for conv_id, candidate in self._conversation_rows.items():
            if candidate is row:
                self._open_conversation(conv_id)
                return

    # -- one conversation -----------------------------------------------

    def _open_conversation(self, conv_id):
        conv = self._conversations.get(conv_id)
        if conv is None:
            return
        already = conv_id == self._current_conv
        if not already:
            # A draft belongs to the conversation it was typed in. Carrying
            # the entry across would make Send text the wrong person.
            if self._current_conv is not None:
                self._drafts[self._current_conv] = self.entry.get_text()
            self.entry.set_text(self._drafts.get(conv_id, ""))
        self._current_conv = conv_id
        self.thread_title.set_title(_display_name(conv))
        self.thread_title.set_subtitle(conv.get("address", "") if conv.get("name") else "")
        self._selected_address = conv.get("address") or ""
        self._update_compose_state()
        self.split.set_show_content(True)

        if conv.get("unread"):
            conv["unread"] = 0
            self.client.mark_read(conv_id)
            self._render_conversations()

        if already and conv_id in self._messages:
            # Re-activating the open conversation just brings the thread
            # back; no need to refetch and flash a spinner.
            return
        self._clear_thread()
        self.content_stack.set_visible_child_name("loading")
        self.client.get_messages(
            conv_id, lambda res, err: self._on_messages(conv_id, res, err)
        )

    def _on_messages(self, conv_id, result, error):
        if conv_id != self._current_conv:
            return  # user moved on before the reply landed
        if error is not None and error.code == "not_found":
            # The conversation is gone on the phone (deleted there, or the
            # phone's message store was reset). Drop back to the empty view
            # and let the list refresh say what exists now, instead of
            # leaving a dead thread on screen.
            self._current_conv = None
            self._selected_address = ""
            self.thread_title.set_title("")
            self.thread_title.set_subtitle("")
            self._update_compose_state()
            self._clear_thread()
            self.content_stack.set_visible_child_name("empty")
            self.split.set_show_content(False)
            self.conv_list.unselect_all()
            self._refresh_conversations()
            return
        if error is not None or not result:
            message = error.message if error is not None else "No response from the phone"
            self._show_thread_placeholder("Couldn't load messages: " + message)
            return
        loaded = list(result.get("messages") or [])
        known = {m.get("id"): m for m in loaded if m.get("id")}
        for msg in self._messages.get(conv_id, []):
            # Anything that arrived over the event stream while this request
            # was in flight is newer than the snapshot: keep it, and let its
            # status updates win over the snapshot's older copy.
            mid = msg.get("id")
            if not mid:
                continue
            if mid in known:
                known[mid].update(msg)
            else:
                loaded.append(msg)
        loaded.sort(key=lambda m: m.get("timestamp_ms", 0))
        self._messages[conv_id] = loaded
        self._render_thread(conv_id)

    def _show_thread_placeholder(self, text):
        self._clear_thread()
        label = Gtk.Label(label=text)
        label.add_css_class("dim-label")
        label.set_wrap(True)
        label.set_halign(Gtk.Align.CENTER)
        label.set_valign(Gtk.Align.END)
        self.thread_box.append(label)
        self.content_stack.set_visible_child_name("thread")

    def _clear_thread(self):
        while (child := self.thread_box.get_first_child()) is not None:
            self.thread_box.remove(child)
        self._bubble_meta = {}

    def _render_thread(self, conv_id):
        self._clear_thread()
        for msg in self._messages.get(conv_id, []):
            self.thread_box.append(self._bubble_row(msg))
        self.content_stack.set_visible_child_name("thread")
        self._scroll_to_bottom()

    def _bubble_row(self, msg):
        out = msg.get("direction") == "out"

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        row.set_halign(Gtk.Align.END if out else Gtk.Align.START)

        bubble = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        bubble.add_css_class("bubble")
        bubble.add_css_class("bubble-out" if out else "bubble-in")

        body = Gtk.Label(label=msg.get("body", ""))
        body.set_wrap(True)
        body.set_max_width_chars(50)
        body.set_selectable(True)
        body.set_xalign(0)
        bubble.append(body)

        meta = Gtk.Label(label=self._message_meta(msg))
        meta.set_halign(Gtk.Align.END)
        meta.add_css_class("bubble-meta")
        bubble.append(meta)

        row.append(bubble)
        if msg.get("id"):
            self._bubble_meta[msg["id"]] = meta
        return row

    def _message_meta(self, msg):
        text = _format_message_time(msg.get("timestamp_ms", 0))
        if msg.get("direction") == "out":
            status = msg.get("status", "")
            label = {
                "pending": "sending…",
                "sent": "sent",
                "delivered": "delivered",
                "failed": "failed",
            }.get(status, "")
            if label:
                text = f"{text} · {label}"
        return text

    def _scroll_to_bottom(self):
        # Twice: once now and once after the new bubbles have been
        # measured. Otherwise the adjustment still reports the old height
        # and the view stops short of the newest message.
        self._scroll_to_bottom_now()
        GLib.timeout_add(60, self._scroll_to_bottom_later)

    def _scroll_to_bottom_later(self):
        self._scroll_to_bottom_now()
        return False

    def _scroll_to_bottom_now(self):
        adjustment = self.thread_scroll.get_vadjustment()
        adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())

    # -- sending --------------------------------------------------------

    def _on_send(self, *args):
        if not self._current_conv:
            return
        text = self.entry.get_text().strip()
        if not text:
            return
        conv_id = self._current_conv
        self.entry.set_text("")
        self._drafts.pop(conv_id, None)
        self.client.send_message(
            conv_id, text, lambda res, err: self._on_message_sent(conv_id, text, res, err)
        )

    def _on_message_sent(self, conv_id, text, result, error):
        if error is not None or not result:
            if self._current_conv == conv_id:
                # Hand the text back instead of eating it — but only into the
                # conversation it was meant for.
                if self.entry.get_text() == "":
                    self.entry.set_text(text)
            else:
                self._drafts[conv_id] = text
            self._show_error(
                ("Couldn't send: " + error.message) if error else "Couldn't send"
            )
            return
        msg = result.get("message") or {}
        self._note_conversation_message(msg)
        self._append_bubble(msg)

    def _append_bubble(self, msg):
        if not msg:
            return
        conv_id = msg.get("conversation_id")
        if conv_id != self._current_conv:
            return
        messages = self._messages.setdefault(conv_id, [])
        if any(item.get("id") == msg.get("id") for item in messages):
            # The message already exists (event or reload): still fold in a
            # status update that arrived before the reply did.
            pending = self._pending_updates.pop(msg.get("id"), None)
            if pending is not None:
                for item in messages:
                    if item.get("id") == msg.get("id"):
                        item.update(pending)
                meta = self._bubble_meta.get(msg.get("id"))
                if meta is not None:
                    meta.set_label(self._message_meta(pending))
            return
        # Status events can outrun the HTTP reply that introduces the
        # message (delivery reports are scheduled independently on the
        # phone): fold in anything that arrived for it already.
        pending = self._pending_updates.pop(msg.get("id"), None)
        if pending is not None:
            msg.update(pending)
        messages.append(msg)
        if self.content_stack.get_visible_child_name() == "thread":
            self.thread_box.append(self._bubble_row(msg))
            self._scroll_to_bottom()

    def _note_conversation_message(self, msg, unread_increment=False):
        """Keep the sidebar row in step with a message the phone told us about."""
        if not msg:
            return
        conv_id = msg.get("conversation_id")
        conv = self._conversations.get(conv_id)
        if conv is None:
            # Conversation we've never seen: let the phone describe it.
            self._refresh_conversations()
            return
        conv["last_message"] = {
            "id": msg.get("id"),
            "body": msg.get("body", ""),
            "direction": msg.get("direction", ""),
            "timestamp_ms": msg.get("timestamp_ms", 0),
            "status": msg.get("status", ""),
        }
        conv["timestamp_ms"] = msg.get("timestamp_ms", conv.get("timestamp_ms", 0))
        if unread_increment:
            conv["unread"] = int(conv.get("unread") or 0) + 1
        self._conv_order = sorted(
            self._conversations,
            key=lambda cid: self._conversations[cid].get("timestamp_ms", 0),
            reverse=True,
        )
        self._render_conversations()

    # -- events from the phone -------------------------------------------

    def _on_event(self, event, payload):
        if event == "sms.received":
            self._on_sms_received(payload.get("message") or {})
        elif event == "sms.updated":
            self._on_sms_updated(payload.get("message") or {})
        elif event in ("call.incoming", "call.updated"):
            self._on_call_event(payload.get("call"))

    def _on_sms_received(self, msg):
        if not msg:
            return
        conv_id = msg.get("conversation_id")
        is_current = conv_id == self._current_conv
        self._note_conversation_message(msg, unread_increment=not is_current)
        if is_current:
            self.client.mark_read(conv_id)
            self._append_bubble(msg)
        else:
            self.get_application().notify(
                _display_name(msg), msg.get("body") or "New message"
            )

    def _on_sms_updated(self, msg):
        if not msg:
            return
        conv_id = msg.get("conversation_id")
        conv = self._conversations.get(conv_id)
        if conv is not None:
            last = conv.get("last_message")
            if last and last.get("id") == msg.get("id"):
                last["status"] = msg.get("status", last.get("status"))
                self._render_conversations()
        found = False
        for item in self._messages.get(conv_id, []):
            if item.get("id") == msg.get("id"):
                item.update(msg)
                found = True
        if not found and msg.get("id"):
            # Can arrive before the reply that introduces the message: keep
            # it and fold it in when the bubble is appended.
            self._pending_updates[msg.get("id")] = msg
        meta = self._bubble_meta.get(msg.get("id"))
        if meta is not None:
            meta.set_label(self._message_meta(msg))

    # -- calls ----------------------------------------------------------

    def _get_call_window(self):
        if self._call_window is None:
            self._call_window = CallWindow(self, self.client)
        return self._call_window

    def _on_call_clicked(self, *args):
        self._get_call_window().show_dial(self._selected_address)

    def _refresh_active_call(self):
        # Remember which call (if any) the window showed when the request
        # went out, so a null answer only clears that stale call.
        window = self._call_window
        previous_id = window.call.get("id") if (window is not None and window.call) else None
        self.client.active_call(
            lambda result, error: self._on_active_call(result, error, previous_id)
        )

    def _on_active_call(self, result, error, previous_id=None):
        if error is not None or not result:
            return
        call = result.get("call")
        if call:
            self._get_call_window().handle_call(call)
        elif previous_id and self._call_window is not None:
            # A call ended while we were disconnected and its ended event was
            # missed; recovery returning null is the only notice there is.
            self._call_window.clear_call_if(previous_id)

    def _on_call_event(self, call):
        if call and call.get("state") == "ringing" and call.get("direction") == "in":
            self.get_application().notify("Incoming call", _display_name(call))
        self._get_call_window().handle_call(call)

    # -- new message ----------------------------------------------------

    def _on_new_message(self, *args):
        self._open_new_message_dialog()

    def _open_new_message_dialog(self, address="", body=""):
        dialog = Adw.AlertDialog()
        dialog.set_heading("New message")
        dialog.set_body("Send a text to a number.")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        number_entry = Gtk.Entry()
        number_entry.set_placeholder_text("Phone number")
        number_entry.set_input_purpose(Gtk.InputPurpose.PHONE)
        number_entry.set_text(address)
        text_entry = Gtk.Entry()
        text_entry.set_placeholder_text("Message")
        text_entry.set_text(body)
        box.append(number_entry)
        box.append(text_entry)
        dialog.set_extra_child(box)

        dialog.add_response("cancel", "Cancel")
        dialog.add_response("send", "Send")
        dialog.set_response_appearance("send", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("send")
        dialog.set_close_response("cancel")
        dialog.connect("response", self._on_new_message_response, number_entry, text_entry)
        dialog.present(self)

    def _on_new_message_response(self, dialog, response, number_entry, text_entry):
        if response != "send":
            return
        address = number_entry.get_text().strip()
        body = text_entry.get_text().strip()
        if not address or not body:
            self._show_error("New message needs both a number and a message")
            return
        self.client.send_to(
            address, body, lambda res, err: self._on_new_message_sent(address, body, res, err)
        )

    def _on_new_message_sent(self, address, body, result, error):
        if error is not None or not result:
            self._show_error(
                ("Couldn't send: " + error.message) if error else "Couldn't send"
            )
            # Hand the form back with what was typed instead of losing it
            # (the dismissed dialog's text is gone otherwise).
            self._open_new_message_dialog(address, body)
            return
        conv_id = result.get("conversation_id")
        if not conv_id:
            self._refresh_conversations()
            return
        # Ask the phone for the list first (the conversation may be brand
        # new), then open the thread it belongs to.
        def _open():
            if conv_id in self._conversations:
                self._open_conversation(conv_id)

        self._refresh_conversations(then=_open)

    # -- error banner in the thread ---------------------------------------

    def _show_error(self, message):
        self.thread_banner.set_title(message)
        self.thread_banner.set_revealed(True)
        if self._error_timeout is not None:
            GLib.source_remove(self._error_timeout)
        self._error_timeout = GLib.timeout_add_seconds(6, self._hide_error)

    def _hide_error(self):
        self._error_timeout = None
        self.thread_banner.set_revealed(False)
        return False

    # -- settings -------------------------------------------------------

    def _open_settings(self, *args):
        if self._settings_window is not None:
            self._settings_window.present()
            return
        self._settings_window = SettingsWindow(self, self.config, self._on_settings_saved)
        self._settings_window.connect("close-request", self._on_settings_window_closed)
        self._settings_window.present()

    def _on_settings_window_closed(self, *args):
        self._settings_window = None
        return False

    def _on_settings_saved(self, new_config):
        self.config = dict(new_config)
        self._problems = []
        self.client.configure(self.config)

    # -- shutdown -------------------------------------------------------

    def _on_close_request(self, *args):
        self.client.stop()
        self.get_application().quit()
        return False
