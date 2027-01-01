package org.acreetionos.phone

import android.app.Activity
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/** Sent/delivered PendingIntents from SmsManager → status updates + `sms.updated`. */
class SmsStatusReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val id = intent.getStringExtra(EXTRA_ID) ?: return
        val graph = AppGraph.get(context)
        when (intent.action) {
            ACTION_SMS_SENT -> {
                val ok = resultCode == Activity.RESULT_OK
                val changed = if (ok) graph.store.applySent(id) else graph.store.applyFailed(id)
                if (changed != null) graph.sms.publishStatus(id)
            }
            ACTION_SMS_DELIVERED -> {
                if (resultCode == Activity.RESULT_OK) {
                    val changed = graph.store.applyDelivered(id)
                    if (changed != null) graph.sms.publishStatus(id)
                }
            }
        }
    }

    companion object {
        const val ACTION_SMS_SENT = "org.acreetionos.phone.SMS_SENT"
        const val ACTION_SMS_DELIVERED = "org.acreetionos.phone.SMS_DELIVERED"
        const val EXTRA_ID = "id"
    }
}
