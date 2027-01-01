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
  - `CallController` — `ACTION_CALL` to dial (CALL_PHONE), `PhoneStateListener` for call
    state (READ_PHONE_STATE; caller number needs READ_CALL_LOG), `TelecomManager.endCall()`
    to hang up or decline (ANSWER_PHONE_CALLS).
  - `PhoneService` — foreground service (`dataSync`) owning the server and the listener.
  - `MainActivity` — start/stop, LAN URL, token, port, permission status.

## Build

Toolchain: JDK 17, Android SDK with platform 35 and build-tools 35.0.0, Gradle wrapper
(8.13).

    cd android
    echo "sdk.dir=$HOME/android-sdk" > local.properties   # not committed
    JAVA_HOME=/usr/lib/jvm/java-17-openjdk ./gradlew :server-core:test :app:assembleDebug

The APK lands in `app/build/outputs/apk/debug/app-debug.apk`.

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

## What v1 does and does not do

- Conversation id is the address itself (stable, as PROTOCOL.md requires).
- Sending: status goes pending → sent (SENT PendingIntent result) → delivered (DELIVERY
  PendingIntent result, if the carrier sends delivery reports; the emulator's fake network
  does not).
- Answering an incoming call from the desktop is **refused** with a 400 saying it needs the
  default phone app: Android only lets the default dialer (`InCallService`) pick up calls.
  Decline/hang up works (`endCall()`), and so does dialling + call-state tracking.
- DTMF is a logged no-op (no in-call connection unless the app is the default phone app).
- Not the default SMS app: reads the provider with READ_SMS, writes only its own store.
  Unread counts combine the provider's unread flag with local read markers.
- Not the default phone app either: calls go through the system dialer, so the in-call UI
  on the phone is the system one.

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
