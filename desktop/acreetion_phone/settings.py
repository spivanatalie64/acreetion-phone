"""Connection settings for the phone bridge.

Host/port/token live in ~/.config/acreetion-phone/config.json (0600). The
window edits a copy and only hands the new config back after it has been
written to disk, so a half-filled form never knocks the running app off
the phone.
"""
from __future__ import annotations

from gi.repository import Adw, Gtk

from . import config as config_module
from .client import PhoneClient


class SettingsWindow(Gtk.Window):
    def __init__(self, parent, config, on_saved):
        super().__init__(title="Settings", transient_for=parent, modal=True)
        self.set_default_size(460, 520)
        self.config = dict(config)
        self.on_saved = on_saved
        self._test_generation = 0

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title="Phone connection"))
        save_button = Gtk.Button(label="Save")
        save_button.add_css_class("suggested-action")
        save_button.connect("clicked", self._on_save)
        header.pack_end(save_button)
        toolbar.add_top_bar(header)

        page = Adw.PreferencesPage()

        group = Adw.PreferencesGroup()
        group.set_title("Phone")
        group.set_description(
            "The acreetion-phone server running on your phone, reachable on the same network."
        )

        self.host_row = Adw.EntryRow()
        self.host_row.set_title("Host")
        self.host_row.set_text(str(self.config.get("host", "")))
        group.add(self.host_row)

        self.port_row = Adw.EntryRow()
        self.port_row.set_title("Port")
        self.port_row.set_text(str(self.config.get("port", 8790)))
        group.add(self.port_row)

        self.token_row = Adw.PasswordEntryRow()
        self.token_row.set_title("Token")
        self.token_row.set_text(str(self.config.get("token", "")))
        group.add(self.token_row)

        page.add(group)

        status_group = Adw.PreferencesGroup()
        status_group.set_title("Connection")
        self.test_row = Adw.ActionRow()
        self.test_row.set_title("Test connection")
        self.test_row.set_subtitle("Check these settings against the phone without saving them")
        self.test_row.set_activatable(True)
        self.test_row.connect("activated", self._on_test)
        status_group.add(self.test_row)
        page.add(status_group)

        toolbar.set_content(page)
        self.set_child(toolbar)

    def _form_config(self):
        try:
            port = int(self.port_row.get_text().strip())
        except ValueError:
            port = 0
        scheme = self.config.get("scheme", "http")
        return {
            "host": self.host_row.get_text().strip(),
            "port": port,
            "token": self.token_row.get_text().strip(),
            # Keep the scheme the config file already chose (e.g. https to a
            # TLS proxy) instead of silently downgrading it to http.
            "scheme": scheme if scheme in ("http", "https") else "http",
        }

    def _on_save(self, *args):
        form = self._form_config()
        if not form["host"]:
            self.test_row.set_subtitle("Host can't be empty")
            return
        if not (0 < form["port"] < 65536):
            self.test_row.set_subtitle("Port has to be a number between 1 and 65535")
            return
        config_module.save(form)
        self.on_saved(form)
        self.close()

    def _on_test(self, *args):
        form = self._form_config()
        if not form["host"] or not (0 < form["port"] < 65536):
            self.test_row.set_subtitle("Fill in a host and a valid port first")
            return
        self.test_row.set_subtitle("Testing…")
        self._test_generation += 1
        generation = self._test_generation
        # One-shot client: same code path the app uses, but it never starts
        # the event stream, so it can't disturb the live connection.
        probe = PhoneClient(form)
        probe.health(lambda result, error: self._on_test_result(generation, form, result, error))

    def _on_test_result(self, generation, form, result, error):
        # A test that has been superseded (button pressed again, or the form
        # edited since) must not paint its result over the current one.
        if generation != self._test_generation or self._form_config() != form:
            return
        if error is not None or not result:
            message = error.message if error is not None else "No answer from the phone"
            self.test_row.set_subtitle("Failed: " + message)
            return
        device = result.get("device") or {}
        name = device.get("name") or device.get("model") or "phone"
        protocol = result.get("protocol", "?")
        self.test_row.set_subtitle(f"Connected to {name} (protocol {protocol})")
