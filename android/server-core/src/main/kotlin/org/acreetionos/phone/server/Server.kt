package org.acreetionos.phone.server

import io.ktor.http.ContentType
import io.ktor.http.HttpStatusCode
import io.ktor.server.application.Application
import io.ktor.server.application.ApplicationCall
import io.ktor.server.cio.CIO
import io.ktor.server.engine.EmbeddedServer
import io.ktor.server.engine.embeddedServer
import io.ktor.server.request.receiveText
import io.ktor.server.response.header
import io.ktor.server.response.respondText
import io.ktor.server.response.respondTextWriter
import io.ktor.server.routing.Route
import io.ktor.server.routing.get
import io.ktor.server.routing.post
import io.ktor.server.routing.route
import io.ktor.server.routing.routing
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONArray
import org.json.JSONObject
import java.security.MessageDigest

/**
 * Starts/stops the phone-side HTTP + SSE server (PROTOCOL.md v1).
 *
 * `devControl` adds the dev-only `/mock/...` routes used by the JVM
 * DevServer — the Android app never enables it.
 */
class PhoneServer(
    private val backend: PhoneBackend,
    private val hub: EventHub,
    private val token: String,
    private val port: Int,
    private val host: String = "0.0.0.0",
    private val devControl: Boolean = false,
) {
    private var engine: EmbeddedServer<*, *>? = null

    @Synchronized
    fun start() {
        if (engine != null) return
        val server = embeddedServer(CIO, port = port, host = host) {
            phoneModule(backend, hub, token, devControl)
        }
        server.start(wait = false)
        engine = server
    }

    @Synchronized
    fun stop() {
        engine?.stop(300, 1000)
        engine = null
    }
}

private const val HEARTBEAT_MILLIS = 10_000L

fun Application.phoneModule(backend: PhoneBackend, hub: EventHub, token: String, devControl: Boolean = false) {
    routing {
        route("/api/v1") {
            get("/health") {
                if (!call.checkAuth(token)) return@get
                call.api {
                    val body = JSONObject()
                        .put("ok", true)
                        .put("protocol", PROTOCOL_VERSION)
                        .put("device", backend.device())
                        .put("app", JSONObject().put("name", APP_NAME).put("version", APP_VERSION))
                    call.respondJson(200, body)
                }
            }

            get("/conversations") {
                if (!call.checkAuth(token)) return@get
                call.api {
                    val limit = call.intParam("limit", 50, 1, 500)
                    call.respondJson(200, JSONObject().put("conversations", JSONArray(backend.conversations(limit))))
                }
            }

            get("/conversations/{id}/messages") {
                if (!call.checkAuth(token)) return@get
                call.api {
                    val id = call.pathParam("id")
                    val limit = call.intParam("limit", 200, 1, 1000)
                    call.respondJson(200, JSONObject().put("messages", JSONArray(backend.messages(id, limit))))
                }
            }

            post("/conversations/{id}/messages") {
                if (!call.checkAuth(token)) return@post
                call.api {
                    val id = call.pathParam("id")
                    val body = call.jsonBody() ?: throw ApiException(400, "bad_request", "Body must be a JSON object")
                    val text = body.str("body")?.trim().orEmpty()
                    if (text.isEmpty()) throw ApiException(400, "bad_request", "body is required")
                    call.respondJson(201, JSONObject().put("message", backend.sendMessage(id, text)))
                }
            }

            post("/messages") {
                if (!call.checkAuth(token)) return@post
                call.api {
                    val body = call.jsonBody() ?: throw ApiException(400, "bad_request", "Body must be a JSON object")
                    val to = body.str("to")?.trim().orEmpty()
                    val text = body.str("body")?.trim().orEmpty()
                    if (to.isEmpty() || text.isEmpty()) throw ApiException(400, "bad_request", "to and body are required")
                    call.respondJson(201, backend.sendTo(to, text))
                }
            }

            post("/conversations/{id}/read") {
                if (!call.checkAuth(token)) return@post
                call.api {
                    backend.markRead(call.pathParam("id"))
                    call.respondJson(200, JSONObject().put("ok", true))
                }
            }

            get("/calls/active") {
                if (!call.checkAuth(token)) return@get
                call.api {
                    val active = backend.activeCall()
                    val body = JSONObject()
                    if (active == null) body.put("call", JSONObject.NULL) else body.put("call", active)
                    call.respondJson(200, body)
                }
            }

            post("/calls") {
                if (!call.checkAuth(token)) return@post
                call.api {
                    val body = call.jsonBody() ?: throw ApiException(400, "bad_request", "Body must be a JSON object")
                    val to = body.str("to")?.trim().orEmpty()
                    if (to.isEmpty()) throw ApiException(400, "bad_request", "to is required")
                    call.respondJson(201, JSONObject().put("call", backend.dial(to)))
                }
            }

            post("/calls/{id}/answer") {
                if (!call.checkAuth(token)) return@post
                call.api {
                    call.respondJson(200, JSONObject().put("call", backend.answer(call.pathParam("id"))))
                }
            }

            post("/calls/{id}/hangup") {
                if (!call.checkAuth(token)) return@post
                call.api {
                    backend.hangup(call.pathParam("id"))
                    call.respondJson(200, JSONObject().put("call", JSONObject.NULL))
                }
            }

            post("/calls/{id}/dtmf") {
                if (!call.checkAuth(token)) return@post
                call.api {
                    val id = call.pathParam("id")
                    val body = call.jsonBody() ?: throw ApiException(400, "bad_request", "Body must be a JSON object")
                    val digit = body.str("digit").orEmpty()
                    if (digit.length != 1 || digit[0] !in "0123456789*#") {
                        throw ApiException(400, "bad_request", "digit must be one of 0-9 * #")
                    }
                    backend.dtmf(id, digit)
                    call.respondJson(200, JSONObject().put("ok", true))
                }
            }

            get("/events") {
                if (!call.checkAuth(token)) return@get
                call.response.header("Cache-Control", "no-cache")
                call.respondTextWriter(ContentType.Text.EventStream) {
                    val subscription = hub.subscribe()
                    try {
                        write("event: hello\ndata: ${helloJson(backend)}\n\n")
                        flush()
                        while (true) {
                            val event = withTimeoutOrNull(HEARTBEAT_MILLIS) { subscription.receive() }
                            if (event == null) {
                                write(": ping\n\n")
                                flush()
                            } else {
                                write("event: ${event.name}\ndata: ${event.json}\n\n")
                                flush()
                            }
                        }
                    } finally {
                        // Runs on client disconnect (write throws) as well as on
                        // server stop (coroutine cancelled).
                        hub.unsubscribe(subscription)
                    }
                }
            }
        }

        if (devControl) mockRoutes(backend)

        // Anything that didn't match a real route still answers in the
        // protocol's error shape instead of Ktor's plain-text 404.
        route("{...}") {
            handle {
                call.respondError(404, "not_found", "No such endpoint")
            }
        }
    }
}

private fun helloJson(backend: PhoneBackend): String = JSONObject()
    .put("protocol", PROTOCOL_VERSION)
    .put("device", backend.device())
    .put("app", JSONObject().put("name", APP_NAME).put("version", APP_VERSION))
    .toString()

// -- auth ---------------------------------------------------------------

private fun ApplicationCall.presentedToken(): String? {
    val header = request.headers["Authorization"]
    if (header != null && header.startsWith("Bearer ")) return header.removePrefix("Bearer ").trim()
    // PROTOCOL.md: the SSE endpoint also accepts ?token= for clients that
    // can't set headers.
    return request.queryParameters["token"]
}

private fun constantTimeEquals(a: String, b: String): Boolean =
    MessageDigest.isEqual(a.toByteArray(Charsets.UTF_8), b.toByteArray(Charsets.UTF_8))

/** Sends the 401 and returns false if the request has no valid token. */
private suspend fun ApplicationCall.checkAuth(token: String): Boolean {
    val presented = presentedToken()
    if (presented == null || !constantTimeEquals(presented, token)) {
        respondError(401, "unauthorized", "Missing or invalid token")
        return false
    }
    return true
}

// -- plumbing -----------------------------------------------------------

private suspend fun ApplicationCall.respondJson(status: Int, body: JSONObject) =
    respondText(body.toString(), ContentType.Application.Json, HttpStatusCode.fromValue(status))

private suspend fun ApplicationCall.respondError(status: Int, code: String, message: String) =
    respondJson(status, apiError(code, message))

private suspend fun ApplicationCall.jsonBody(): JSONObject? =
    try {
        JSONObject(receiveText())
    } catch (e: Exception) {
        null
    }

private fun ApplicationCall.intParam(name: String, default: Int, low: Int, high: Int): Int {
    val raw = request.queryParameters[name] ?: return default
    return (raw.toIntOrNull() ?: default).coerceIn(low, high)
}

private fun ApplicationCall.pathParam(name: String): String =
    parameters[name] ?: throw ApiException(400, "bad_request", "Missing $name")

/** Runs a route body, turning ApiException into its error response and anything else into 500. */
private suspend fun ApplicationCall.api(block: suspend () -> Unit) {
    try {
        block()
    } catch (e: ApiException) {
        respondError(e.status, e.code, e.message)
    } catch (e: CancellationException) {
        throw e
    } catch (e: Exception) {
        respondError(500, "internal", e.message ?: e.javaClass.simpleName)
    }
}

// -- dev-only control routes (JVM DevServer only, never on the phone) ---

private fun Route.mockRoutes(backend: PhoneBackend) {
    if (backend !is FakeBackend) return
    post("/mock/sms") {
        val body = call.jsonBody() ?: throw ApiException(400, "bad_request", "Body must be a JSON object")
        val address = (body.str("address") ?: body.str("to")).orEmpty().trim()
        if (address.isEmpty()) {
            call.respondError(400, "bad_request", "address is required")
            return@post
        }
        val message = backend.incomingSms(address, body.str("body").orEmpty(), body.str("name"))
        call.respondJson(200, JSONObject().put("message", message))
    }
    post("/mock/incoming-call") {
        val body = call.jsonBody() ?: throw ApiException(400, "bad_request", "Body must be a JSON object")
        val address = (body.str("address") ?: body.str("to")).orEmpty().trim()
        if (address.isEmpty()) {
            call.respondError(400, "bad_request", "address is required")
            return@post
        }
        val callJson = backend.incomingCall(address, body.str("name"))
        call.respondJson(200, JSONObject().put("call", callJson))
    }
}
