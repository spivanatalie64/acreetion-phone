package org.acreetionos.phone

import android.Manifest
import android.app.PendingIntent
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.provider.Telephony
import android.telephony.SmsManager
import android.telephony.SmsMessage
import androidx.core.content.ContextCompat
import org.acreetionos.phone.server.ApiException
import org.acreetionos.phone.server.EventHub
import org.json.JSONObject
import java.util.UUID

/**
 * SMS side of the phone backend.
 *
 * Reads the system SMS store (READ_SMS), sends via SmsManager (SEND_SMS)
 * with sent/delivered PendingIntents, and turns SMS_RECEIVED broadcasts into
 * `sms.received` events. Messages the desktop sent live in [LocalStore]
 * because a non-default SMS app can't write into the system provider.
 *
 * Conversation id is the address itself — stable per PROTOCOL.md's "opaque,
 * stable for an address" rule, and the same id our provider rows and local
 * rows can both be grouped under.
 */
class SmsRepository(
    private val context: Context,
    private val store: LocalStore,
    private val names: ContactNames,
    private val hub: EventHub,
) {
    data class ProviderSms(
        val id: Long,
        val address: String,
        val body: String,
        val dateMs: Long,
        val type: Int,
        val read: Boolean,
    )

    private fun has(permission: String) =
        ContextCompat.checkSelfPermission(context, permission) == PackageManager.PERMISSION_GRANTED

    // -- reading ---------------------------------------------------------

    private fun providerMessages(address: String? = null, limit: Int = 2000): List<ProviderSms> {
        if (!has(Manifest.permission.READ_SMS)) {
            throw ApiException(502, "upstream_failed", "READ_SMS permission not granted on the phone")
        }
        val selection = if (address != null) "address = ?" else null
        val args = if (address != null) arrayOf(address) else null
        val out = ArrayList<ProviderSms>()
        try {
            context.contentResolver.query(
                Telephony.Sms.CONTENT_URI,
                arrayOf("_id", "address", "body", "date", "type", "read"),
                selection,
                args,
                "date DESC LIMIT $limit",
            )?.use { cursor ->
                while (cursor.moveToNext()) {
                    val type = cursor.getInt(4)
                    if (type == Telephony.Sms.MESSAGE_TYPE_DRAFT) continue
                    out.add(
                        ProviderSms(
                            cursor.getLong(0),
                            cursor.getString(1) ?: "",
                            cursor.getString(2) ?: "",
                            cursor.getLong(3),
                            type,
                            cursor.getInt(5) != 0,
                        )
                    )
                }
            }
        } catch (e: SecurityException) {
            throw ApiException(502, "upstream_failed", "READ_SMS permission not granted on the phone")
        }
        out.reverse() // DESC LIMIT, reversed back to oldest first
        return out
    }

    private fun providerStatus(type: Int): String = when (type) {
        Telephony.Sms.MESSAGE_TYPE_INBOX -> "received"
        Telephony.Sms.MESSAGE_TYPE_SENT -> "sent"
        Telephony.Sms.MESSAGE_TYPE_FAILED -> "failed"
        else -> "pending" // OUTBOX, QUEUED
    }

    private fun providerDirection(type: Int): String =
        if (type == Telephony.Sms.MESSAGE_TYPE_INBOX) "in" else "out"

    private fun providerMessageJson(sms: ProviderSms): JSONObject = JSONObject()
        .put("id", "sms-${sms.id}")
        .put("conversation_id", sms.address)
        .put("address", sms.address)
        .put("name", names.lookup(sms.address) ?: JSONObject.NULL)
        .put("direction", providerDirection(sms.type))
        .put("body", sms.body)
        .put("timestamp_ms", sms.dateMs)
        .put("status", providerStatus(sms.type))

    private fun localMessageJson(msg: LocalMessage): JSONObject = JSONObject()
        .put("id", msg.id)
        .put("conversation_id", msg.address)
        .put("address", msg.address)
        .put("name", names.lookup(msg.address) ?: JSONObject.NULL)
        .put("direction", "out")
        .put("body", msg.body)
        .put("timestamp_ms", msg.dateMs)
        .put("status", msg.status)

    fun conversations(limit: Int): List<JSONObject> {
        val provider = providerMessages(limit = 5000)
        val local = store.allMessages()
        val marks = store.readMarks()

        class Agg {
            var lastTs: Long = 0
            var lastJson: JSONObject? = null
            var unread: Int = 0
        }

        val byAddress = HashMap<String, Agg>()
        fun agg(address: String): Agg = byAddress.getOrPut(address) { Agg() }

        for (sms in provider) {
            val entry = agg(sms.address)
            if (sms.dateMs >= entry.lastTs) {
                entry.lastTs = sms.dateMs
                entry.lastJson = providerMessageJson(sms)
            }
            // Unread = provider rows still flagged unread AND newer than the
            // last desktop "mark read" for this address.
            if (sms.type == Telephony.Sms.MESSAGE_TYPE_INBOX && !sms.read && sms.dateMs > (marks[sms.address] ?: 0L)) {
                entry.unread++
            }
        }
        for (msg in local) {
            val entry = agg(msg.address)
            if (msg.dateMs >= entry.lastTs) {
                entry.lastTs = msg.dateMs
                entry.lastJson = localMessageJson(msg)
            }
        }

        return byAddress.entries
            .filter { it.value.lastJson != null }
            .sortedByDescending { it.value.lastTs }
            .take(limit)
            .map { (address, entry) ->
                val last = entry.lastJson!!
                JSONObject()
                    .put("id", address)
                    .put("address", address)
                    .put("name", names.lookup(address) ?: JSONObject.NULL)
                    .put("unread", entry.unread)
                    .put("timestamp_ms", entry.lastTs)
                    .put(
                        "last_message",
                        JSONObject()
                            .put("id", last.optString("id"))
                            .put("body", last.optString("body"))
                            .put("direction", last.optString("direction"))
                            .put("timestamp_ms", last.optLong("timestamp_ms"))
                            .put("status", last.optString("status")),
                    )
            }
    }

    fun messages(address: String, limit: Int): List<JSONObject> {
        // Every address is a valid (if possibly empty) conversation — the id
        // IS the address, so there is no separate "unknown conversation".
        val provider = providerMessages(address = address, limit = 1000).map { providerMessageJson(it) }
        val local = store.messagesFor(address).map { localMessageJson(it) }
        return (provider + local).sortedBy { it.optLong("timestamp_ms") }.takeLast(limit)
    }

    // -- sending ----------------------------------------------------------

    fun send(address: String, body: String): JSONObject {
        if (!has(Manifest.permission.SEND_SMS)) {
            throw ApiException(502, "upstream_failed", "SEND_SMS permission not granted on the phone")
        }
        val smsManager = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            context.getSystemService(SmsManager::class.java)
        } else {
            @Suppress("DEPRECATION")
            SmsManager.getDefault()
        }
        val parts = smsManager.divideMessage(body)
        val id = "local-" + UUID.randomUUID().toString().substring(0, 8)
        val dateMs = System.currentTimeMillis()
        store.insertLocal(id, address, body, dateMs, parts.size)

        // FLAG_MUTABLE: the telephony service fills resultCode/pdu extras in.
        val flags = PendingIntent.FLAG_UPDATE_CURRENT or
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) PendingIntent.FLAG_MUTABLE else 0

        fun statusIntent(action: String, requestCode: Int): PendingIntent =
            PendingIntent.getBroadcast(
                context,
                requestCode,
                Intent(action).setPackage(context.packageName).putExtra(SmsStatusReceiver.EXTRA_ID, id),
                flags,
            )

        if (parts.size == 1) {
            smsManager.sendTextMessage(
                address,
                null,
                parts[0],
                statusIntent(SmsStatusReceiver.ACTION_SMS_SENT, id.hashCode()),
                statusIntent(SmsStatusReceiver.ACTION_SMS_DELIVERED, id.hashCode() + 1),
            )
        } else {
            val sentIntents = ArrayList<PendingIntent>(parts.size)
            val deliveredIntents = ArrayList<PendingIntent>(parts.size)
            for (index in parts.indices) {
                sentIntents.add(statusIntent(SmsStatusReceiver.ACTION_SMS_SENT, id.hashCode() + index * 2))
                deliveredIntents.add(statusIntent(SmsStatusReceiver.ACTION_SMS_DELIVERED, id.hashCode() + index * 2 + 1))
            }
            smsManager.sendMultipartTextMessage(address, null, parts, sentIntents, deliveredIntents)
        }
        return localMessageJson(LocalMessage(id, address, body, dateMs, "pending"))
    }

    /** Publishes `sms.updated` for a local message after a status change. */
    fun publishStatus(id: String) {
        val message = store.get(id) ?: return
        hub.publish("sms.updated", JSONObject().put("message", localMessageJson(message)))
    }

    // -- incoming ---------------------------------------------------------

    /** Called from SmsReceiver with the SmsMessages of one SMS_RECEIVED broadcast. */
    fun onIncoming(messages: Array<SmsMessage>) {
        // A multipart SMS arrives as several SmsMessage entries in one broadcast;
        // group them by sender + timestamp so the body is whole.
        class Part(val address: String, val timestamp: Long, val body: StringBuilder = StringBuilder())

        val grouped = LinkedHashMap<String, Part>()
        for (message in messages) {
            val address = message.displayOriginatingAddress ?: message.originatingAddress ?: ""
            if (address.isEmpty()) continue
            val key = "$address|${message.timestampMillis}"
            grouped.getOrPut(key) { Part(address, message.timestampMillis) }.body.append(message.messageBody ?: "")
        }
        for (part in grouped.values) {
            val json = JSONObject()
                .put("id", "pdu-" + Integer.toHexString("${part.address}:${part.timestamp}".hashCode()))
                .put("conversation_id", part.address)
                .put("address", part.address)
                .put("name", names.lookup(part.address) ?: JSONObject.NULL)
                .put("direction", "in")
                .put("body", part.body.toString())
                .put("timestamp_ms", part.timestamp)
                .put("status", "received")
            hub.publish("sms.received", JSONObject().put("message", json))
        }
    }

    // -- read state -------------------------------------------------------

    fun markRead(address: String) {
        store.setReadMark(address, System.currentTimeMillis())
        // Clear the provider's unread flag too when we're allowed to write it
        // (default SMS app only); the marker above is what our count uses.
        try {
            val values = ContentValues().apply { put("read", 1) }
            context.contentResolver.update(Telephony.Sms.CONTENT_URI, values, "address = ? AND read = 0", arrayOf(address))
        } catch (e: Exception) {
            // No write access — expected unless this app is the default SMS app.
        }
    }
}
