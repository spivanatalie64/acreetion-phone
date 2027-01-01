package org.acreetionos.phone.server

/**
 * Development phone for the JVM: the real [PhoneServer] code the Android app
 * runs, backed by [FakeBackend] instead of the Telephony stack, plus the
 * dev-only `/mock/sms` and `/mock/incoming-call` control routes (the same
 * ones `tests/mockphone.py` exposes).
 *
 * Run with:
 *   ./gradlew :server-core:run --args="8790 test-token"
 *
 * Then point the desktop app at http://127.0.0.1:8790 with that token:
 *   ./desktop/acreetion-phone --host 127.0.0.1 --port 8790 --token test-token
 */
fun main(args: Array<String>) {
    val port = args.getOrNull(0)?.toIntOrNull() ?: 8790
    val token = args.getOrNull(1) ?: "test-token"

    val hub = EventHub()
    val backend = FakeBackend(hub)
    val server = PhoneServer(backend, hub, token, port, host = "127.0.0.1", devControl = true)
    server.start()
    println("[devserver] dev phone server on http://127.0.0.1:$port  token=$token")
    println("[devserver] same routes as the Android app; /mock/sms and /mock/incoming-call are dev-only")
    Runtime.getRuntime().addShutdownHook(Thread { server.stop() })
    Thread.currentThread().join()
}
