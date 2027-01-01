package org.acreetionos.phone.server

import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test
import java.io.BufferedReader
import java.io.InputStreamReader
import java.net.ServerSocket
import java.net.URI
import java.net.http.HttpClient
import java.net.http.HttpRequest
import java.net.http.HttpResponse
import java.time.Duration
import java.util.concurrent.CopyOnWriteArrayList

/**
 * Protocol tests: PROTOCOL.md v1 over real HTTP against the CIO engine,
 * with the in-memory FakeBackend standing in for the phone's radio.
 */
class ServerTest {
    private lateinit var hub: EventHub
    private lateinit var backend: FakeBackend
    private lateinit var server: PhoneServer
    private var port: Int = 0
    private val http: HttpClient = HttpClient.newHttpClient()

    @Before
    fun setUp() {
        hub = EventHub()
        backend = FakeBackend(hub)
        port = ServerSocket(0).use { it.localPort }
        server = PhoneServer(backend, hub, TOKEN, port, host = "127.0.0.1", devControl = true)
        server.start()
    }

    @After
    fun tearDown() {
        server.stop()
    }

    // -- helpers --------------------------------------------------------

    private fun request(
        method: String,
        path: String,
        body: String? = null,
        token: String? = TOKEN,
    ): Pair<Int, JSONObject> {
        val builder = HttpRequest.newBuilder(URI("http://127.0.0.1:$port$path")).timeout(Duration.ofSeconds(5))
        if (token != null) builder.header("Authorization", "Bearer $token")
        when {
            body != null -> builder.header("Content-Type", "application/json")
                .method(method, HttpRequest.BodyPublishers.ofString(body))
            method == "POST" -> builder.method(method, HttpRequest.BodyPublishers.ofString("{}"))
            else -> builder.method(method, HttpRequest.BodyPublishers.noBody())
        }
        val response = http.send(builder.build(), HttpResponse.BodyHandlers.ofString())
        return response.statusCode() to JSONObject(response.body())
    }

    private class SseReader(url: String, token: String?) {
        val events = CopyOnWriteArrayList<Pair<String, JSONObject>>()

        init {
            val builder = HttpRequest.newBuilder(URI(url)).timeout(Duration.ofSeconds(5))
            if (token != null) builder.header("Authorization", "Bearer $token")
            val response = HttpClient.newHttpClient().send(builder.build(), HttpResponse.BodyHandlers.ofInputStream())
            val thread = Thread {
                try {
                    BufferedReader(InputStreamReader(response.body())).use { reader ->
                        var event: String? = null
                        val data = ArrayList<String>()
                        while (true) {
                            val line = reader.readLine() ?: break
                            when {
                                line.isEmpty() -> {
                                    if (data.isNotEmpty()) {
                                        events.add((event ?: "message") to JSONObject(data.joinToString("\n")))
                                        data.clear()
                                    }
                                    event = null
                                }
                                line.startsWith(":") -> Unit // heartbeat
                                line.startsWith("event:") -> event = line.removePrefix("event:").trim()
                                line.startsWith("data:") ->
                                    data.add(line.removePrefix("data:").removePrefix(" "))
                            }
                        }
                    }
                } catch (e: Exception) {
                    // stream closed
                }
            }
            thread.isDaemon = true
            thread.start()
        }

        fun waitFor(name: String, timeoutMs: Long = 5000, pred: (JSONObject) -> Boolean = { true }): JSONObject {
            val deadline = System.currentTimeMillis() + timeoutMs
            while (System.currentTimeMillis() < deadline) {
                events.firstOrNull { it.first == name && pred(it.second) }?.let { return it.second }
                Thread.sleep(20)
            }
            fail("no $name event within ${timeoutMs}ms; got ${events.map { it.first }}")
            throw AssertionError()
        }
    }

    private fun sse(token: String? = TOKEN, queryToken: Boolean = false): SseReader {
        val url = "http://127.0.0.1:$port/api/v1/events" + if (queryToken) "?token=$TOKEN" else ""
        return SseReader(url, if (queryToken) null else token)
    }

    // -- auth & health --------------------------------------------------

    @Test
    fun healthRequiresToken() {
        val (missingStatus, missingBody) = request("GET", "/api/v1/health", token = null)
        assertEquals(401, missingStatus)
        assertEquals("unauthorized", missingBody.getJSONObject("error").getString("code"))

        val (wrongStatus, _) = request("GET", "/api/v1/health", token = "wrong")
        assertEquals(401, wrongStatus)

        val (status, body) = request("GET", "/api/v1/health")
        assertEquals(200, status)
        assertTrue(body.getBoolean("ok"))
        assertEquals(1, body.getInt("protocol"))
        assertEquals("fakebackend", body.getJSONObject("device").getString("model"))
    }

    @Test
    fun unknownEndpointIs404() {
        val (status, body) = request("GET", "/api/v1/nope")
        assertEquals(404, status)
        assertEquals("not_found", body.getJSONObject("error").getString("code"))
    }

    @Test
    fun eventsRequireToken() {
        val response = http.send(
            HttpRequest.newBuilder(URI("http://127.0.0.1:$port/api/v1/events?token=wrong")).timeout(Duration.ofSeconds(5)).build(),
            HttpResponse.BodyHandlers.ofString(),
        )
        assertEquals(401, response.statusCode())
    }

    // -- conversations & messages ----------------------------------------

    @Test
    fun conversationsSortedNewestFirst() {
        val (status, body) = request("GET", "/api/v1/conversations")
        assertEquals(200, status)
        val conversations = body.getJSONArray("conversations")
        assertTrue(conversations.length() >= 2)
        val stamps = (0 until conversations.length()).map { conversations.getJSONObject(it).getLong("timestamp_ms") }
        assertEquals(stamps.sortedDescending(), stamps)
        val first = conversations.getJSONObject(0)
        assertEquals("+14055550142", first.getString("id"))
        assertEquals("Ada Lovelace", first.getString("name"))
        assertEquals(1, first.getInt("unread"))
        assertTrue(first.getJSONObject("last_message").has("body"))
    }

    @Test
    fun messagesOldestFirstAnd404ForUnknown() {
        val (status, body) = request("GET", "/api/v1/conversations/%2B14055550142/messages")
        assertEquals(200, status)
        val messages = body.getJSONArray("messages")
        assertTrue(messages.length() >= 3)
        val stamps = (0 until messages.length()).map { messages.getJSONObject(it).getLong("timestamp_ms") }
        assertEquals(stamps.sorted(), stamps)

        val (missingStatus, missingBody) = request("GET", "/api/v1/conversations/does-not-exist/messages")
        assertEquals(404, missingStatus)
        assertEquals("not_found", missingBody.getJSONObject("error").getString("code"))
    }

    @Test
    fun sendMessageGoesPendingThenDelivered() {
        val reader = sse()
        reader.waitFor("hello")

        val (status, body) = request(
            "POST", "/api/v1/conversations/%2B14055550142/messages", """{"body": "hello from test"}""",
        )
        assertEquals(201, status)
        val message = body.getJSONObject("message")
        assertEquals("out", message.getString("direction"))
        assertEquals("hello from test", message.getString("body"))
        assertEquals("+14055550142", message.getString("conversation_id"))

        val delivered = reader.waitFor("sms.updated") {
            val m = it.getJSONObject("message")
            m.getString("id") == message.getString("id") && m.getString("status") == "delivered"
        }
        assertEquals("out", delivered.getJSONObject("message").getString("direction"))
    }

    @Test
    fun sendMessageNeedsBody() {
        val (status, body) = request("POST", "/api/v1/conversations/%2B14055550142/messages", """{"body": "  "}""")
        assertEquals(400, status)
        assertEquals("bad_request", body.getJSONObject("error").getString("code"))
    }

    @Test
    fun sendToNewNumberCreatesConversation() {
        val (status, body) = request("POST", "/api/v1/messages", """{"to": "+14055550123", "body": "new thread"}""")
        assertEquals(201, status)
        assertEquals("+14055550123", body.getString("conversation_id"))
        assertEquals("out", body.getJSONObject("message").getString("direction"))

        val (listStatus, listBody) = request("GET", "/api/v1/conversations")
        assertEquals(200, listStatus)
        val ids = (0 until listBody.getJSONArray("conversations").length())
            .map { listBody.getJSONArray("conversations").getJSONObject(it).getString("id") }
        assertTrue(ids.contains("+14055550123"))
    }

    @Test
    fun sendToNeedsToAndBody() {
        val (status, _) = request("POST", "/api/v1/messages", """{"to": "+14055550123"}""")
        assertEquals(400, status)
    }

    @Test
    fun readClearsUnread() {
        val (_, before) = request("GET", "/api/v1/conversations")
        val unreadConv = (0 until before.getJSONArray("conversations").length())
            .map { before.getJSONArray("conversations").getJSONObject(it) }
            .first { it.getInt("unread") > 0 }
        val id = unreadConv.getString("id")

        val (status, body) = request("POST", "/api/v1/conversations/${java.net.URLEncoder.encode(id, "UTF-8")}/read")
        assertEquals(200, status)
        assertTrue(body.getBoolean("ok"))

        val (_, after) = request("GET", "/api/v1/conversations")
        val same = (0 until after.getJSONArray("conversations").length())
            .map { after.getJSONArray("conversations").getJSONObject(it) }
            .first { it.getString("id") == id }
        assertEquals(0, same.getInt("unread"))
    }

    // -- events -----------------------------------------------------------

    @Test
    fun eventsHelloAndIncomingSms() {
        val reader = sse(queryToken = true)
        val hello = reader.waitFor("hello")
        assertEquals(1, hello.getInt("protocol"))

        val (status, _) = request("POST", "/mock/sms", """{"address": "+14055550142", "body": "incoming from test"}""", token = null)
        assertEquals(200, status)
        val received = reader.waitFor("sms.received")
        val message = received.getJSONObject("message")
        assertEquals("incoming from test", message.getString("body"))
        assertEquals("in", message.getString("direction"))
        assertEquals("received", message.getString("status"))
    }

    // -- calls ------------------------------------------------------------

    @Test
    fun activeCallIsNullWhenIdle() {
        val (status, body) = request("GET", "/api/v1/calls/active")
        assertEquals(200, status)
        assertTrue(body.isNull("call"))
    }

    @Test
    fun dialActiveHangupFlow() {
        val (status, body) = request("POST", "/api/v1/calls", """{"to": "+14055550111"}""")
        assertEquals(201, status)
        val call = body.getJSONObject("call")
        assertEquals("out", call.getString("direction"))
        assertEquals("dialing", call.getString("state"))

        val (_, activeBody) = request("GET", "/api/v1/calls/active")
        assertEquals(call.getString("id"), activeBody.getJSONObject("call").getString("id"))

        val (hangupStatus, hangupBody) = request("POST", "/api/v1/calls/${call.getString("id")}/hangup")
        assertEquals(200, hangupStatus)
        assertTrue(hangupBody.isNull("call"))

        val (_, afterBody) = request("GET", "/api/v1/calls/active")
        assertTrue(afterBody.isNull("call"))
    }

    @Test
    fun dialNeedsNumber() {
        val (status, _) = request("POST", "/api/v1/calls", """{"to": ""}""")
        assertEquals(400, status)
    }

    @Test
    fun incomingCallAnswerDtmfHangupEvents() {
        val reader = sse()
        reader.waitFor("hello")

        val (status, body) = request("POST", "/mock/incoming-call", """{"address": "+14055550142", "name": "Ada Lovelace"}""", token = null)
        assertEquals(200, status)
        val call = body.getJSONObject("call")
        assertEquals("in", call.getString("direction"))
        assertEquals("ringing", call.getString("state"))
        val id = call.getString("id")

        reader.waitFor("call.incoming") { it.getJSONObject("call").getString("id") == id }

        // DTMF before the call is active is refused.
        val (earlyDtmf, _) = request("POST", "/api/v1/calls/$id/dtmf", """{"digit": "5"}""")
        assertEquals(400, earlyDtmf)

        val (answerStatus, answerBody) = request("POST", "/api/v1/calls/$id/answer")
        assertEquals(200, answerStatus)
        assertEquals("active", answerBody.getJSONObject("call").getString("state"))
        reader.waitFor("call.updated") {
            it.getJSONObject("call").let { c -> c.getString("id") == id && c.getString("state") == "active" }
        }

        // Answering twice is a bad request.
        val (againStatus, _) = request("POST", "/api/v1/calls/$id/answer")
        assertEquals(400, againStatus)

        val (dtmfStatus, dtmfBody) = request("POST", "/api/v1/calls/$id/dtmf", """{"digit": "5"}""")
        assertEquals(200, dtmfStatus)
        assertTrue(dtmfBody.getBoolean("ok"))

        val (badDtmfStatus, _) = request("POST", "/api/v1/calls/$id/dtmf", """{"digit": "x"}""")
        assertEquals(400, badDtmfStatus)

        val (hangupStatus, hangupBody) = request("POST", "/api/v1/calls/$id/hangup")
        assertEquals(200, hangupStatus)
        assertTrue(hangupBody.isNull("call"))
        reader.waitFor("call.updated") {
            it.getJSONObject("call").let { c -> c.getString("id") == id && c.getString("state") == "ended" }
        }
    }

    @Test
    fun unknownCallIs404() {
        val (status, body) = request("POST", "/api/v1/calls/nope/answer")
        assertEquals(404, status)
        assertEquals("not_found", body.getJSONObject("error").getString("code"))
    }

    @Test
    fun secondDialWhileActiveIsBadRequest() {
        val (firstStatus, _) = request("POST", "/api/v1/calls", """{"to": "+14055550111"}""")
        assertEquals(201, firstStatus)
        val (secondStatus, _) = request("POST", "/api/v1/calls", """{"to": "+14055550222"}""")
        assertEquals(400, secondStatus)
    }

    @Test
    fun malformedJsonBodyIsBadRequest() {
        val (status, body) = request("POST", "/api/v1/messages", "not json")
        assertEquals(400, status)
        assertEquals("bad_request", body.getJSONObject("error").getString("code"))
    }

    companion object {
        private const val TOKEN = "test-token"
    }
}
