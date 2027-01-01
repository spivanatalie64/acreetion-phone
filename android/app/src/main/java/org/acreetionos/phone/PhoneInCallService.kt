package org.acreetionos.phone

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.media.Ringtone
import android.media.RingtoneManager
import android.telecom.Call
import android.telecom.CallAudioState
import android.telecom.InCallService
import androidx.core.app.NotificationCompat

/**
 * Default phone app role. Bound by the system while this app holds
 * ROLE_DIALER: every call comes in here as a telecom Call (number, direction,
 * state) and [CallController] answers / sends DTMF / disconnects through it.
 *
 * A dialer that declares IN_CALL_SERVICE_UI owes the system two things:
 * a call notification (full-screen for ringing, ongoing while in call) and
 * the ringtone.
 */
class PhoneInCallService : InCallService() {
    private lateinit var graph: AppGraph
    private lateinit var notificationManager: NotificationManager
    private var ringtone: Ringtone? = null
    private val uiListener: () -> Unit = { refreshUi() }

    override fun onCreate() {
        super.onCreate()
        graph = AppGraph.get(this)
        notificationManager = getSystemService(NotificationManager::class.java)
        notificationManager.createNotificationChannel(
            NotificationChannel(CHANNEL_ID, "Calls", NotificationManager.IMPORTANCE_HIGH).apply {
                description = "Incoming and ongoing calls"
                setSound(null, null) // the ringtone is played in updateRingtone()
                enableVibration(false)
            }
        )
        graph.inCallService = this
        graph.calls.onInCallServiceCreated()
        graph.calls.addListener(uiListener)
        // Calls that already existed when the system bound us.
        for (call in calls) graph.calls.onInCallAdded(call)
    }

    override fun onDestroy() {
        graph.calls.removeListener(uiListener)
        graph.calls.onInCallServiceDestroyed()
        graph.inCallService = null
        stopRingtone()
        notificationManager.cancel(NOTIFICATION_ID)
        super.onDestroy()
    }

    override fun onCallAdded(call: Call) {
        graph.calls.onInCallAdded(call)
    }

    override fun onCallRemoved(call: Call) {
        graph.calls.onInCallRemoved(call)
    }

    override fun onCallAudioStateChanged(state: CallAudioState?) {
        graph.calls.notifyUi() // the speaker toggle re-reads the route
    }

    private fun refreshUi() {
        val call = graph.calls.activeJson()
        if (call == null) {
            notificationManager.cancel(NOTIFICATION_ID)
            stopRingtone()
            return
        }
        val state = call.optString("state")
        val name = if (call.isNull("name")) "" else call.optString("name")
        val address = call.optString("address")
        val title = name.ifEmpty { address }.ifEmpty { "Unknown caller" }

        updateRingtone(state == "ringing")

        val builder = NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(title)
            .setContentIntent(
                PendingIntent.getActivity(
                    this, 0, InCallActivity.intent(this),
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                )
            )
            .setOngoing(true)
            .setCategory(NotificationCompat.CATEGORY_CALL)
            .setVisibility(NotificationCompat.VISIBILITY_PUBLIC)
            .setPriority(NotificationCompat.PRIORITY_MAX)

        if (state == "ringing") {
            builder.setContentText("Incoming call")
            // Full screen on the lock screen; heads-up otherwise.
            builder.setFullScreenIntent(
                PendingIntent.getActivity(
                    this, 1, InCallActivity.intent(this),
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                ),
                true,
            )
            builder.addAction(0, "Decline", actionIntent(2, InCallActivity.ACTION_DECLINE))
            builder.addAction(0, "Answer", actionIntent(3, InCallActivity.ACTION_ANSWER))
        } else {
            builder.setContentText(
                when (state) {
                    "active" -> "In call"
                    "held" -> "On hold"
                    else -> "Dialing…"
                }
            )
            builder.addAction(0, "Hang up", actionIntent(4, InCallActivity.ACTION_HANGUP))
        }
        notificationManager.notify(NOTIFICATION_ID, builder.build())
    }

    private fun actionIntent(requestCode: Int, action: String): PendingIntent =
        PendingIntent.getActivity(
            this, requestCode, InCallActivity.intent(this, action),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )

    private fun updateRingtone(ringing: Boolean) {
        if (!ringing) {
            stopRingtone()
            return
        }
        try {
            if (ringtone == null) {
                val uri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE)
                ringtone = RingtoneManager.getRingtone(applicationContext, uri)
            }
            if (ringtone?.isPlaying != true) ringtone?.play()
        } catch (e: Exception) {
            // No ringtone / audio focus refused — the notification still shows.
        }
    }

    private fun stopRingtone() {
        try {
            ringtone?.stop()
        } catch (e: Exception) {
        }
    }

    companion object {
        const val CHANNEL_ID = "calls"
        const val NOTIFICATION_ID = 2
    }
}
