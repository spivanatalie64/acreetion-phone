package org.acreetionos.phone

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat

/**
 * Foreground service that keeps the phone's protocol server and the
 * telephony listener alive while the desktop is connected. Stopping the
 * service stops the server.
 */
class PhoneService : Service() {
    private lateinit var graph: AppGraph

    override fun onCreate() {
        super.onCreate()
        graph = AppGraph.get(this)
        val channel = NotificationChannel(CHANNEL_ID, "Phone server", NotificationManager.IMPORTANCE_LOW)
        channel.description = "Keeps the acreetion-phone server running"
        getSystemService(NotificationManager::class.java).createNotificationChannel(channel)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP) {
            stopSelf()
            return START_NOT_STICKY
        }
        // Must call startForeground within 5 s of startForegroundService().
        ServiceCompat.startForeground(
            this,
            NOTIFICATION_ID,
            buildNotification("Starting…"),
            ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC,
        )
        val started = graph.startServer()
        graph.calls.startListening()
        val text = if (started) "Serving on ${Lan.url(graph.servingPort)}" else (graph.lastError ?: "Couldn't start the server")
        getSystemService(NotificationManager::class.java).notify(NOTIFICATION_ID, buildNotification(text))
        return START_STICKY
    }

    override fun onDestroy() {
        graph.calls.stopListening()
        graph.stopServer()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun buildNotification(text: String): Notification =
        NotificationCompat.Builder(this, CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(getString(R.string.app_name))
            .setContentText(text)
            .setContentIntent(
                PendingIntent.getActivity(
                    this, 0,
                    Intent(this, MainActivity::class.java),
                    PendingIntent.FLAG_IMMUTABLE,
                )
            )
            .addAction(
                0,
                "Stop",
                PendingIntent.getService(
                    this, 1,
                    Intent(this, PhoneService::class.java).setAction(ACTION_STOP),
                    PendingIntent.FLAG_IMMUTABLE,
                ),
            )
            .setOngoing(true)
            .build()

    companion object {
        const val ACTION_STOP = "org.acreetionos.phone.STOP"
        private const val CHANNEL_ID = "server"
        private const val NOTIFICATION_ID = 1
    }
}
