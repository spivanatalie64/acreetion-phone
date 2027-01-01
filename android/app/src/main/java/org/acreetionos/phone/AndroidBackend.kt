package org.acreetionos.phone

import android.content.Context
import android.os.Build
import org.acreetionos.phone.server.PhoneBackend
import org.json.JSONObject

/** PhoneBackend over the Android SMS store and call stack. */
class AndroidBackend(
    private val context: Context,
    private val sms: SmsRepository,
    private val calls: CallController,
) : PhoneBackend {

    override fun device(): JSONObject = JSONObject()
        .put("name", "${Build.MANUFACTURER} ${Build.MODEL}".trim())
        .put("model", Build.MODEL)
        .put("android", Build.VERSION.RELEASE ?: "?")

    override fun conversations(limit: Int): List<JSONObject> = sms.conversations(limit)

    override fun messages(conversationId: String, limit: Int): List<JSONObject> = sms.messages(conversationId, limit)

    override fun sendMessage(conversationId: String, body: String): JSONObject = sms.send(conversationId, body)

    override fun sendTo(address: String, body: String): JSONObject =
        JSONObject().put("conversation_id", address).put("message", sms.send(address, body))

    override fun markRead(conversationId: String) = sms.markRead(conversationId)

    override fun activeCall(): JSONObject? = calls.activeJson()

    override fun dial(address: String): JSONObject = calls.dial(address)

    override fun answer(callId: String): JSONObject = calls.answer(callId)

    override fun hangup(callId: String) = calls.hangup(callId)

    override fun dtmf(callId: String, digit: String) = calls.dtmf(callId, digit)
}
