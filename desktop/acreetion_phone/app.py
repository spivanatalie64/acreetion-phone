"""Application entry point for acreetion-phone."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, Gtk  # noqa: E402

from . import config as config_module  # noqa: E402
from .client import PhoneClient  # noqa: E402
from .window import MainWindow  # noqa: E402


class PhoneApplication(Adw.Application):
    def __init__(self, cfg, client, problems=None):
        # NON_UNIQUE: tests and the mock phone run alongside a real instance
        # without fighting over the D-Bus name.
        super().__init__(
            application_id="org.acreetionos.Phone",
            flags=Gio.ApplicationFlags.NON_UNIQUE,
        )
        self.config = cfg
        self.client = client
        self.problems = list(problems or [])
        self.window = None

    def do_startup(self):
        Adw.Application.do_startup(self)
        self._load_css()

        # Default action for desktop notifications: bring the window up.
        present_action = Gio.SimpleAction.new("present", None)
        present_action.connect("activate", lambda *a: self._present())
        self.add_action(present_action)

    def do_activate(self):
        self._present()

    def _present(self):
        if self.window is None:
            self.window = MainWindow(
                application=self,
                config=self.config,
                client=self.client,
                problems=self.problems,
            )
        self.window.present()

    def notify(self, title, body):
        notification = Gio.Notification.new(str(title))
        notification.set_body(str(body))
        notification.set_default_action("app.present")
        self.send_notification(None, notification)

    def _load_css(self):
        path = Path(__file__).with_name("style.css")
        if not path.exists():
            return
        provider = Gtk.CssProvider()
        provider.load_from_path(str(path))
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="acreetion-phone",
        description="Text and call from your phone over the LAN.",
    )
    parser.add_argument("--host", help="phone address (overrides the saved config for this run)")
    parser.add_argument("--port", type=int, help="phone port (overrides the saved config for this run)")
    parser.add_argument("--token", help="shared token (overrides the saved config for this run)")
    args = parser.parse_args(argv)

    cfg, problems = config_module.load()
    if args.host:
        cfg["host"] = args.host
    if args.port:
        cfg["port"] = args.port
    if args.token:
        cfg["token"] = args.token
    if args.host or args.port or args.token:
        # Overrides replace the saved values for this run, so a complaint
        # about a saved host/port/token no longer applies.
        problems = [p for p in problems if not p.startswith(("port ", "scheme "))]

    client = PhoneClient(cfg)
    app = PhoneApplication(cfg, client, problems)
    return app.run([sys.argv[0]])


if __name__ == "__main__":
    raise SystemExit(main())
