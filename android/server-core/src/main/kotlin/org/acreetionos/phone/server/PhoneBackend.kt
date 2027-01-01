package org.acreetionos.phone.server

import org.json.JSONObject

/**
 * Everything the protocol routes need from "the phone".
 *
 * The Android app implements this against the Telephony provider and the
 * call stack. FakeBackend implements it with in-memory data for JVM tests
 * and the dev server. Methods throw [ApiException] for protocol errors
 * (404 not_found, 400 bad_request, 502 upstream_failed for a missing
 * permission or a refusal from the phone's own stack).
 */
interface PhoneBackend {
    /** `{"name": ..., "model": ..., "android": ...}` */
    fun device(): JSONObject

    /** Conversation objects (PROTOCOL.md), newest first. */
    fun conversations(limit: Int): List<JSONObject>

    /** Message objects, oldest first. Throws ApiException(404) when the conversation is unknown. */
    fun messages(conversationId: String, limit: Int): List<JSONObject>

    /** Sends an SMS and returns the outgoing Message object (status pending or sent). */
    fun sendMessage(conversationId: String, body: String): JSONObject

    /** Sends an SMS to any address. Returns `{"conversation_id": ..., "message": {...}}`. */
    fun sendTo(address: String, body: String): JSONObject

    fun markRead(conversationId: String)

    /** Active call as a Call object, or null. */
    fun activeCall(): JSONObject?

    fun dial(address: String): JSONObject

    /** Answers a ringing call; throws ApiException(400) if the phone won't let us answer. */
    fun answer(callId: String): JSONObject

    fun hangup(callId: String)

    fun dtmf(callId: String, digit: String)
}
