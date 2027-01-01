# acreetion-phone Android app

The phone side of the acreetion-phone protocol ([`../PROTOCOL.md`](../PROTOCOL.md)): runs the
HTTP + SSE server on the phone, reads and sends SMS, places and tracks calls, and pushes
events to the desktop app.

## Modules

- **`:server-core`** — pure Kotlin/JVM: the protocol routes on Ktor (CIO engine), token auth,
  SSE with per-subscriber channels and 10 s `: ping`, the `PhoneBackend` interface, the
  `EventHub`, plus a `FakeBackend` and a `DevServer` main for testing without a device.
  No Android imports, so it is JUnit-tested on the build server.
- **`:app`** — the Android app (`org.acreetionos.phone`, minSdk 26, target/compile SDK 35):
  - `SmsRepository` — reads `content://sms` (READ_SMS), contact names via `PhoneLookup`
    (READ_CONTACTS, optional), sends with `SmsManager` (SEND_SMS) + sent/delivered
    PendingIntents, turns `SMS_RECEIVED` broadcasts into `sms.received`. Messages sent from
    the desktop live in a small SQLite store (`LocalStore`) because a non-default SMS app
    can't write into the system provider; read markers there do the same job for unread
    counts.
  - `CallController` — dial via `TelecomManager.placeCall` (CALL_PHONE). With the default
    phone app role held it tracks calls from the telecom `Call` objects (via
    `PhoneInCallService`) and answers / sends DTMF / disconnects through the `Call`; without
    the role it falls back to `PhoneStateListener` (READ_PHONE_STATE; caller number needs
    READ_CALL_LOG) and `TelecomManager.endCall()` (ANSWER_PHONE_CALLS).
  - `PhoneInCallService` — the `InCallService` for the default phone app role: call
    tracking, call notification (`CATEGORY_CALL`, full-screen intent for ringing, ongoing
    while in call) and ringtone.
  - `InCallActivity` — this app's in-call UI (shown instead of the system dialer's when the
    app holds the role): full-screen incoming screen (Answer / Decline), in-call screen
    (Hang up, speaker toggle, DTMF pad).
  - `DialerActivity` — `ACTION_DIAL` target: number pad → Call (also the intent-filter the
    role qualification looks for).
  - `PhoneService` — foreground service (`dataSync`) owning the server and the listener.
  - `MainActivity` — start/stop, LAN URL, token, port, permission status, phone app role.

## Build

Toolchain: JDK 17, Android SDK with platform 35 and build-tools 35.0.0, Gradle wrapper
(8.13).

    cd android
    echo "sdk.dir=$HOME/android-sdk" > local.properties   # not committed
    JAVA_HOME=/usr/lib/jvm/java-17-openjdk ./gradlew :server-core:test :app:assembleDebug

The APK lands in `app/build/outputs/apk/debug/app-debug.apk`.

### Release build (signed)

`app/build.gradle.kts` reads an optional, gitignored `android/keystore.properties`:

    storeFile=/home/natalie/android-keystores/acreetion-phone.jks
    storePassword=…
    keyAlias=acreetion-phone
    keyPassword=…

With it present:

    ./gradlew :server-core:test :app:assembleRelease
    # app/build/outputs/apk/release/app-release.apk
    ~/android-sdk/build-tools/35.0.0/apksigner verify --print-certs \
        app/build/outputs/apk/release/app-release.apk

Without the properties file the release APK stays unsigned (debug builds are unaffected).
The keystore and the properties file live only on ssh-us — `~/android-keystores/acreetion-phone.jks`
and `android/keystore.properties` in the build checkout (0600) — never in the repo. That
key is the app's identity for future updates: keep a backup of the `.jks` and its password;
losing it means uninstall/reinstall on every phone that already has the app.

On this setup the Gradle build runs on **ssh-us** (Arch, JDK 17, Android SDK in
`~/android-sdk`), not on the laptop: the repo is checked out at `~/builds/acreetion-phone`
there and `platforms;android-35` + `build-tools;35.0.0` were installed with `sdkmanager`.
The laptop only runs the emulator and the desktop app.

### Try the server without a phone (JVM)

    ./gradlew :server-core:run --args="8790 test-token"

That's the real server code with `FakeBackend` plus dev-only `/mock/sms` and
`/mock/incoming-call` routes. Point the desktop app at `127.0.0.1:8790` with that token.

### Install on a device or emulator

    adb install -r app-debug.apk
    # or grant from the app's Permissions card
    adb shell pm grant org.acreetionos.phone android.permission.RECEIVE_SMS
    # READ_SMS, SEND_SMS, READ_PHONE_STATE, CALL_PHONE, ANSWER_PHONE_CALLS,
    # READ_CALL_LOG, READ_CONTACTS, POST_NOTIFICATIONS

Open the app, tap **Start server**, then in the desktop app menu → Settings… enter the
phone's LAN address (shown in the app), the port and the token.

## Default phone app role (optional, recommended)

Android only lets the **default phone app** (`InCallService`) pick up a call or inject
DTMF. The app can hold that role: MainActivity has a "Phone app role" card with a
**Make default phone app** button (`RoleManager.ROLE_DIALER` on Android 10+; on 8–9 a link
to the system default-apps settings). From adb:

    adb shell cmd role add-role-holder android.app.role.DIALER org.acreetionos.phone

With the role held:

- `POST /calls/<id>/answer` answers the call (`Call.answer`) → `call.updated active`.
- `POST /calls/<id>/dtmf` plays the tone through the in-call connection
  (`playDtmfTone` / `stopDtmfTone`).
- Calls are tracked from the telecom `Call` objects: number, direction, states ringing /
  dialing / active / held / ended; hang up and decline are `Call.disconnect()`.
- The phone gets its own in-call UI, which a default dialer has to provide: full-screen
  incoming screen (Answer / Decline), in-call screen (Hang up, speaker toggle, DTMF pad),
  a call notification (`CATEGORY_CALL`, full-screen intent for incoming, ongoing while in
  call) and a ringtone. `DialerActivity` handles `ACTION_DIAL` (dial pad → Call).

Without the role (v1 behaviour, unchanged):

- `answer` → `400 bad_request` ("Answer on the phone — answering from the desktop needs
  this app to be the default phone app").
- `dtmf` → `200 {"ok": true}` as a logged no-op.
- Call state from `PhoneStateListener`; hang up / decline via `TelecomManager.endCall()`;
  the system dialer's own in-call UI shows on the phone.

## Known limits

- Conversation id is the address itself (stable, as PROTOCOL.md requires).
- Sending: status goes pending → sent (SENT PendingIntent result) → delivered (DELIVERY
  PendingIntent result, if the carrier sends delivery reports; the emulator's fake network
  does not).
- Not the default SMS app: reads the provider with READ_SMS, writes only its own store.
  Unread counts combine the provider's unread flag with local read markers.
- No video calls, conference calls, call waiting, bluetooth route picker, dual-SIM
  selection or call log UI. Speaker toggle uses `InCallService.setAudioRoute`.
- Emulator quirk for testing: the emulator's fake modem rejects `ATD` numbers containing a
  `+` (`+CME ERROR: 50`, "incorrect parameters") — dial digit-only numbers on the emulator.

## Verified

- `./gradlew :server-core:test` — 18 JUnit protocol tests (auth, conversations, messages,
  send, read, calls, SSE, error shapes).
- The desktop `PhoneClient` against `:server-core:run` — 21/21 checks.
- On the `acreetion_phone_gate` emulator (API 35), real APK from ssh-us, real `PhoneClient`
  over `adb forward`: incoming SMS via `adb emu sms send` → `sms.received`; provider-backed
  conversation + unread + mark read; send → `sent` event; incoming call via
  `adb emu gsm call` → `call.incoming` with the number → answer refused → accept on phone
  → active → cancel → ended; dial from desktop → active → hang up; decline ringing call.
  All checks passed.
- Same emulator with `ROLE_DIALER` granted: dial from desktop → dialing → active → hang up
  → ended; incoming call → `call.incoming` with number → answer from the desktop → active
  → DTMF played (logcat) → hang up → ended; decline from desktop; role removed → answer
  refused with the honest 400 again, decline still works; fallback dial → active → hang up
  works. Screenshot-checked: lock-screen incoming (Answer / Decline), in-call (Hang up,
  Keypad, Speaker), DTMF pad; `ACTION_DIAL` opens the dialer with the number prefilled.
