# acreetion-phone

Text and call from your phone, from the desktop, over your own LAN.
No cloud, no telemetry, nothing leaves the network.

Two halves on one protocol ([`PROTOCOL.md`](PROTOCOL.md)):

- **`desktop/`** — GTK4 + libadwaita app (Python). Talks to a phone running the server
  side of the protocol.
- **`android/`** — the Android app that *is* the phone side: Ktor server, SMS via
  `SmsManager` + the SMS provider, calls via the system dialer + `TelecomManager`, a
  foreground service, and a small settings UI. See [`android/README.md`](android/README.md).
- **`tests/mockphone.py`** — a stand-in phone that implements the protocol with in-memory
  data, so the desktop app can be run and tested without a phone.

## Status

- Desktop app: implemented and verified against the mock phone and against the Android
  app's `:server-core` — conversation list, unread counts, threads, sending with delivery
  status, incoming SMS + desktop notification, new message by number, dial pad, in-call
  state, DTMF, hang up, incoming call answer/decline, settings with connection test,
  reconnect on phone restart.
- Android app: implemented, built with Gradle on ssh-us, verified on the
  `acreetion_phone_gate` emulator (API 35) with the real desktop client — SMS receive/send
  with status, conversations from the SMS provider, mark read, dial, call state, hang up,
  decline. With the default phone app role granted: answer from the desktop, real DTMF,
  and the app's own in-call UI (incoming full-screen screen, in-call screen, DTMF pad,
  call notification, ringtone); without the role, answering is refused with an honest
  error (see `PROTOCOL.md` / `android/README.md`). Release builds are signed with a key
  kept on ssh-us (`android/keystore.properties` points at it; neither is in the repo) —
  see `android/README.md` § Release build.

## Requirements

Arch: `sudo pacman -S gtk4 libadwaita python-gobject`

## Install the desktop app

    make -C desktop install

Installs into `~/.local` (override with `PREFIX=/usr` for a system-wide install): the
`acreetion-phone` launcher in `$(PREFIX)/bin`, the package and `style.css` under
`$(PREFIX)/share/acreetion-phone/`, the desktop entry in `$(PREFIX)/share/applications/`
and the icon in the hicolor icon theme — after that it's in the application menu and
`acreetion-phone` starts it from any terminal. `make -C desktop uninstall` removes those
files again; `make -C desktop test` runs the test suite.

## Run it against the mock phone

Terminal 1:

    python3 tests/mockphone.py --port 8790 --token test-token

Terminal 2:

    ./desktop/acreetion-phone --host 127.0.0.1 --port 8790 --token test-token

Simulate something arriving:

    curl -s -X POST http://127.0.0.1:8790/mock/sms \
        -H 'Content-Type: application/json' \
        -d '{"address":"+14055550142","name":"Ada Lovelace","body":"Are you there?"}'

    curl -s -X POST http://127.0.0.1:8790/mock/incoming-call \
        -H 'Content-Type: application/json' \
        -d '{"address":"+14055550142","name":"Ada Lovelace"}'

## Run it against your phone

Build and install the Android app (see [`android/README.md`](android/README.md)), open it,
grant the permissions and tap **Start server**. Then in the desktop app menu →
**Settings…** and enter the phone's LAN address (shown in the app), port (default `8790`)
and the token shown on the phone. Saved to `~/.config/acreetion-phone/config.json` (0600).

Host, port and token can be overridden for one run with `--host`, `--port`, `--token`
(not saved). One exception: if you open Settings… while running with overrides, the form
is prefilled with them, and pressing **Save** writes those values to the config file.

## What the desktop app does

- Conversation list with unread counts, last message and time
- Thread view with timestamps and outgoing status (sending…, sent, delivered, failed)
- Send SMS, start a new conversation by number
- Call from a thread (dial pad prefilled) or from the dial pad, see the call state, send
  DTMF while the call is active, hang up
- Incoming calls: answer or decline from the call window + a desktop notification
- Desktop notification for incoming SMS
- Reconnects on its own when the phone drops off; banner when unreachable
- Settings window with a **Test connection** row that checks host/port/token without saving

## What stays on the phone

Call audio never goes to the desktop. Calls run on the phone's telephony stack — put it on
speakerphone. The desktop is a remote control: dial, answer, DTMF, hang up.

Answering an incoming call from the desktop needs the Android app to be the default phone
app (an `InCallService`); Android does not let ordinary apps pick up calls. The app can
request that role from its main screen and ships its own in-call UI for it; without the
role the answer button comes back with that error.

## Tests

    python3 -m unittest discover -s tests -v

CI (`.github/workflows/tests.yml`, GitHub-hosted free runners) runs that suite and
`./gradlew :server-core:test :app:assembleDebug` on every pull request and on pushes to
`main`. The release APK is still built on ssh-us — the signing key never goes to CI.

- `tests/test_protocol.py` — the mock phone checked against `PROTOCOL.md` over plain HTTP
  (auth, conversations, messages, calls, SSE events).
- `tests/test_desktop_client.py` — `PhoneClient` against the mock phone, driving the GLib
  main context by hand, no display needed.

## Layout

    PROTOCOL.md                      the wire protocol (v1)
    desktop/
      acreetion-phone                launcher script (run from the source tree)
      org.acreetionos.Phone.desktop  desktop entry
      acreetion_phone/
        app.py                       Adw.Application, CLI, notifications, CSS
        window.py                    conversations, thread, compose, event handling
        callwindow.py                dial pad, incoming call, in-call controls
        settings.py                  host/port/token + test connection
        client.py                    HTTP + SSE client (stdlib, threads → GLib main loop)
        config.py                    ~/.config/acreetion-phone/config.json (0600)
        style.css                    bubbles, badges, dial pad
    android/
      README.md                      build, install, what v1 does/doesn't do
      gradlew                        Gradle 8.13 wrapper (build runs on ssh-us)
      server-core/                   Ktor protocol server + tests + DevServer (pure JVM)
      app/                           Android app (org.acreetionos.phone)
    tests/
      mockphone.py                   mock phone server + /mock/* control endpoints
      test_protocol.py
      test_desktop_client.py

## License

GPL-3.0 — see [`LICENSE`](LICENSE).
