package org.acreetionos.phone.server

import org.json.JSONObject
import java.util.UUID
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.TimeUnit

/**
 * In-memory phone for JVM tests and the DevServer. Mirrors what the Android
 * backend does over the wire: seeded conversations, outgoing SMS that go
 * pending → sent → delivered, a single active call with state changes, and
 * an event for every change.
 */
class FakeBackend(private val hub: EventHub) : PhoneBackend {
    private val lock = Any()
    private val conversations = LinkedHashMap<String, JSONObject>()
    private val messages = HashMap<String, MutableList<JSONObject>>()
    private val calls = HashMap<String, JSONObject>()
    private var activeCallId: String? = null

    private val timers: ScheduledExecutorService = Executors.newSingleThreadScheduledExecutor { r ->
        Thread(r, "fake-phone-timer").apply { isDaemon = true }
    }

    init {
        seed()
    }

    private fun newId(prefix: String) = "$prefix-" + UUID.randomUUID().toString().take(8)

    private fun conversationFor(address: String, name: String? = null): JSONObject {
        conversations[address]?.let { existing ->
            if (name != null && existing.isNull("name")) existing.put("name", name)
            return existing
        }
        val conv = JSONObject()
            .put("id", address)
            .put("address", address)
            .put("name", name ?: JSONObject.NULL)
            .put("unread", 0)
            .put("timestamp_ms", 0L)
            .put("last_message", JSONObject.NULL)
        conversations[address] = conv
        messages[address] = ArrayList()
        return conv
    }

    private fun storeMessage(
        conversation: JSONObject,
        direction: String,
        body: String,
        status: String,
        timestampMs: Long = System.currentTimeMillis(),
    ): JSONObject {
        val address = conversation.getString("address")
        val message = JSONObject()
            .put("id", newId("m"))
            .put("conversation_id", address)
            .put("address", address)
            .put("name", if (conversation.isNull("name")) JSONObject.NULL else conversation.getString("name"))
            .put("direction", direction)
            .put("body", body)
            .put("timestamp_ms", timestampMs)
            .put("status", status)
        messages.getValue(address).add(message)
        messages.getValue(address).sortBy { it.getLong("timestamp_ms") }
        conversation.put("timestamp_ms", timestampMs)
        conversation.put(
            "last_message",
            JSONObject()
                .put("id", message.getString("id"))
                .put("body", body)
                .put("direction", direction)
                .put("timestamp_ms", timestampMs)
                .put("status", status),
        )
        return message
    }

    private fun seed() {
        val now = System.currentTimeMillis()
        val ada = conversationFor("+14055550142", "Ada Lovelace")
        storeMessage(ada, "in", "Going to be late — start without me.", "received", now - 2 * 3600_000)
        storeMessage(ada, "out", "No worries. Walking over now.", "delivered", now - 100 * 60_000)
        storeMessage(ada, "in", "Perfect, see you in ten.", "received", now - 5 * 60_000)
        ada.put("unread", 1)
        val other = conversationFor("+14055550199")
        storeMessage(other, "out", "Ping", "delivered", now - 3 * 3600_000)
    }

    // -- PhoneBackend ---------------------------------------------------

    override fun device(): JSONObject = JSONObject()
        .put("name", "Dev Phone (JVM)")
        .put("model", "fakebackend")
        .put("android", "jvm")

    override fun conversations(limit: Int): List<JSONObject> = synchronized(lock) {
        conversations.values
            .sortedByDescending { it.getLong("timestamp_ms") }
            .take(limit)
            .map { JSONObject(it.toString()) }
    }

    override fun messages(conversationId: String, limit: Int): List<JSONObject> = synchronized(lock) {
        val list = messages[conversationId] ?: throw ApiException(404, "not_found", "No such conversation")
        list.takeLast(limit).map { JSONObject(it.toString()) }
    }

    override fun sendMessage(conversationId: String, body: String): JSONObject = synchronized(lock) {
        val conversation = conversations[conversationId]
            ?: throw ApiException(404, "not_found", "No such conversation")
        val message = storeMessage(conversation, "out", body, "pending")
        conversation.put("unread", 0)
        scheduleDelivery(message)
        JSONObject(message.toString())
    }

    override fun sendTo(address: String, body: String): JSONObject = synchronized(lock) {
        val conversation = conversationFor(address)
        val message = storeMessage(conversation, "out", body, "pending")
        scheduleDelivery(message)
        JSONObject().put("conversation_id", address).put("message", JSONObject(message.toString()))
    }

    override fun markRead(conversationId: String) {
        synchronized(lock) {
            val conversation = conversations[conversationId]
                ?: throw ApiException(404, "not_found", "No such conversation")
            conversation.put("unread", 0)
        }
    }

    override fun activeCall(): JSONObject? = synchronized(lock) {
        val id = activeCallId ?: return null
        calls[id]?.let { JSONObject(it.toString()) }
    }

    override fun dial(address: String): JSONObject = synchronized(lock) {
        if (activeCallId != null) throw ApiException(400, "bad_request", "A call is already active")
        val call = JSONObject()
            .put("id", newId("call"))
            .put("address", address)
            .put("name", conversations[address]?.opt("name")?.takeIf { it != JSONObject.NULL } ?: JSONObject.NULL)
            .put("direction", "out")
            .put("state", "dialing")
            .put("started_ms", System.currentTimeMillis())
        calls[call.getString("id")] = call
        activeCallId = call.getString("id")
        hub.publish("call.updated", JSONObject().put("call", call.toString().let { JSONObject(it) }))
        val id = call.getString("id")
        timers.schedule({
            synchronized(lock) {
                val c = calls[id] ?: return@synchronized
                if (c.getString("state") == "dialing") {
                    c.put("state", "active")
                    hub.publish("call.updated", JSONObject().put("call", JSONObject(c.toString())))
                }
            }
        }, 1500, TimeUnit.MILLISECONDS)
        JSONObject(call.toString())
    }

    override fun answer(callId: String): JSONObject = synchronized(lock) {
        val call = calls[callId] ?: throw ApiException(404, "not_found", "No such call")
        if (call.getString("state") != "ringing") throw ApiException(400, "bad_request", "Call is not ringing")
        call.put("state", "active")
        hub.publish("call.updated", JSONObject().put("call", JSONObject(call.toString())))
        JSONObject(call.toString())
    }

    override fun hangup(callId: String) {
        synchronized(lock) {
            val call = calls[callId] ?: throw ApiException(404, "not_found", "No such call")
            call.put("state", "ended")
            if (activeCallId == callId) activeCallId = null
            hub.publish("call.updated", JSONObject().put("call", JSONObject(call.toString())))
        }
    }

    override fun dtmf(callId: String, digit: String) {
        synchronized(lock) {
            val call = calls[callId] ?: throw ApiException(404, "not_found", "No such call")
            if (call.getString("state") != "active") throw ApiException(400, "bad_request", "No active call")
        }
    }

    // -- dev controls (used by /mock/* on the DevServer and by tests) -----

    fun incomingSms(address: String, body: String, name: String? = null): JSONObject = synchronized(lock) {
        val conversation = conversationFor(address, name)
        val message = storeMessage(conversation, "in", body, "received")
        conversation.put("unread", conversation.getInt("unread") + 1)
        hub.publish("sms.received", JSONObject().put("message", JSONObject(message.toString())))
        JSONObject(message.toString())
    }

    fun incomingCall(address: String, name: String? = null): JSONObject = synchronized(lock) {
        if (activeCallId != null) throw ApiException(400, "bad_request", "A call is already active")
        val conversation = conversationFor(address, name)
        val call = JSONObject()
            .put("id", newId("call"))
            .put("address", address)
            .put("name", if (conversation.isNull("name")) JSONObject.NULL else conversation.getString("name"))
            .put("direction", "in")
            .put("state", "ringing")
            .put("started_ms", System.currentTimeMillis())
        calls[call.getString("id")] = call
        activeCallId = call.getString("id")
        hub.publish("call.incoming", JSONObject().put("call", JSONObject(call.toString())))
        JSONObject(call.toString())
    }

    /** Fake the carrier's pending → sent → delivered sequence. */
    private fun scheduleDelivery(message: JSONObject) {
        val id = message.getString("id")
        val conversationId = message.getString("conversation_id")
        fun setStatus(status: String) {
            synchronized(lock) {
                val list = messages[conversationId] ?: return
                val stored = list.firstOrNull { it.getString("id") == id } ?: return
                stored.put("status", status)
                val conversation = conversations[conversationId]
                val last = conversation?.optJSONObject("last_message")
                if (last != null && last.getString("id") == id) last.put("status", status)
                hub.publish("sms.updated", JSONObject().put("message", JSONObject(stored.toString())))
            }
        }
        timers.schedule({ setStatus("sent") }, 400, TimeUnit.MILLISECONDS)
        timers.schedule({ setStatus("delivered") }, 1200, TimeUnit.MILLISECONDS)
    }
}
