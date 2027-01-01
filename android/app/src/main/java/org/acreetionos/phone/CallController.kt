package org.acreetionos.phone

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.telecom.TelecomManager
import android.telephony.PhoneStateListener
import android.telephony.TelephonyManager
import android.util.Log
import androidx.core.content.ContextCompat
import org.acreetionos.phone.server.ApiException
import org.acreetionos.phone.server.EventHub
import org.json.JSONObject
import java.util.UUID

/**
 * Calls: dial via the system dialer (ACTION_CALL), track call state through
 * PhoneStateListener, hang up / decline via TelecomManager.endCall().
 *
 * v1 is not the default phone app, so:
 * - answering from the desktop is refused with an honest error (Android
 *   only lets the default dialer, an InCallService, pick up calls), and
 * - DTMF is a logged no-op (no in-call Connection to inject tones into).
 *   PROTOCOL.md documents both for clients.
 */
class CallController(private val context: Context, private val hub: EventHub, private val names: ContactNames) {
    data class Call(
        val id: String,
        val address: String,
        val name: String?,
        val direction: String,
        var state: String,
        val startedMs: Long,
    ) {
        fun json(): JSONObject = JSONObject()
            .put("id", id)
            .put("address", address)
            .put("name", name ?: JSONObject.NULL)
            .put("direction", direction)
            .put("state", state)
            .put("started_ms", startedMs)
    }

    private val lock = Any()
    private var active: Call? = null
    private var listener: PhoneStateListener? = null

    private fun has(permission: String) =
        ContextCompat.checkSelfPermission(context, permission) == PackageManager.PERMISSION_GRANTED

    private fun newId() = "call-" + UUID.randomUUID().toString().substring(0, 8)

    // -- telephony listener -----------------------------------------------

    @Suppress("DEPRECATION")
    private fun makeListener(): PhoneStateListener {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            return object : PhoneStateListener(context.mainExecutor) {
                override fun onCallStateChanged(state: Int, phoneNumber: String?) {
                    handleState(state, phoneNumber)
                }
            }
        }
        // Android 8–11: no Executor constructor in the SDK. The no-arg one
        // binds to the creating thread's Looper, so startListening() must be
        // called from the main thread (it is: service onStartCommand and
        // onRequestPermissionsResult).
        return object : PhoneStateListener() {
            override fun onCallStateChanged(state: Int, phoneNumber: String?) {
                handleState(state, phoneNumber)
            }
        }
    }

    @Suppress("DEPRECATION")
    fun startListening() {
        synchronized(lock) {
            if (listener != null) return
            if (!has(Manifest.permission.READ_PHONE_STATE)) return
            val tm = context.getSystemService(TelephonyManager::class.java) ?: return
            val l = makeListener()
            try {
                tm.listen(l, PhoneStateListener.LISTEN_CALL_STATE)
                listener = l
            } catch (e: SecurityException) {
                // READ_PHONE_STATE missing — no call tracking without it.
            }
        }
    }

    @Suppress("DEPRECATION")
    fun stopListening() {
        synchronized(lock) {
            val l = listener ?: return
            listener = null
            context.getSystemService(TelephonyManager::class.java)?.listen(l, PhoneStateListener.LISTEN_NONE)
        }
    }

    private fun handleState(state: Int, number: String?) {
        synchronized(lock) {
            when (state) {
                TelephonyManager.CALL_STATE_RINGING -> {
                    val address = number ?: ""
                    val current = active
                    // The listener repeats RINGING while the call rings; one event is enough.
                    if (current != null && current.state == "ringing" && current.address == address) return
                    val call = Call(newId(), address, names.lookup(address), "in", "ringing", System.currentTimeMillis())
                    active = call
                    hub.publish("call.incoming", JSONObject().put("call", call.json()))
                }
                TelephonyManager.CALL_STATE_OFFHOOK -> {
                    val current = active
                    if (current == null) {
                        // A call started from the phone's own dialer while the server runs.
                        val call = Call(newId(), number ?: "", null, "out", "active", System.currentTimeMillis())
                        active = call
                        hub.publish("call.updated", JSONObject().put("call", call.json()))
                    } else if (current.state != "active") {
                        current.state = "active"
                        hub.publish("call.updated", JSONObject().put("call", current.json()))
                    }
                }
                TelephonyManager.CALL_STATE_IDLE -> {
                    val current = active
                    if (current != null) {
                        current.state = "ended"
                        hub.publish("call.updated", JSONObject().put("call", current.json()))
                        active = null
                    }
                }
            }
        }
    }

    // -- protocol operations ----------------------------------------------

    fun activeJson(): JSONObject? = synchronized(lock) {
        active?.takeIf { it.state != "ended" }?.json()
    }

    fun dial(address: String): JSONObject {
        synchronized(lock) {
            if (active != null) throw ApiException(400, "bad_request", "A call is already active")
            if (!has(Manifest.permission.CALL_PHONE)) {
                throw ApiException(502, "upstream_failed", "CALL_PHONE permission not granted on the phone")
            }
            val call = Call(newId(), address, names.lookup(address), "out", "dialing", System.currentTimeMillis())
            active = call
            hub.publish("call.updated", JSONObject().put("call", call.json()))
            try {
                // The system dialer places the call on this phone; the desktop
                // is a remote control, audio stays here.
                val intent = Intent(Intent.ACTION_CALL, Uri.fromParts("tel", address, null))
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                context.startActivity(intent)
            } catch (e: Exception) {
                active = null
                throw ApiException(502, "upstream_failed", "Couldn't place the call: ${e.message ?: e.javaClass.simpleName}")
            }
            return call.json()
        }
    }

    fun answer(callId: String): JSONObject {
        synchronized(lock) {
            val call = active ?: throw ApiException(404, "not_found", "No such call")
            if (call.id != callId) throw ApiException(404, "not_found", "No such call")
            if (call.state != "ringing") throw ApiException(400, "bad_request", "Call is not ringing")
            // Answering remotely needs the InCallService role (default phone
            // app). Say so instead of pretending.
            throw ApiException(
                400, "bad_request",
                "Answer on the phone — answering from the desktop needs this app to be the default phone app",
            )
        }
    }

    fun hangup(callId: String) {
        synchronized(lock) {
            val call = active ?: throw ApiException(404, "not_found", "No such call")
            if (call.id != callId) throw ApiException(404, "not_found", "No such call")
        }
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.P) {
            throw ApiException(502, "upstream_failed", "Hang up from the desktop needs Android 9 or newer")
        }
        if (!has(Manifest.permission.ANSWER_PHONE_CALLS)) {
            throw ApiException(502, "upstream_failed", "ANSWER_PHONE_CALLS permission not granted on the phone")
        }
        val telecom = context.getSystemService(TelecomManager::class.java)
            ?: throw ApiException(502, "upstream_failed", "Telecom service unavailable")
        try {
            // Ends an ongoing call, and rejects a ringing incoming call.
            telecom.endCall()
        } catch (e: SecurityException) {
            throw ApiException(502, "upstream_failed", "ANSWER_PHONE_CALLS permission not granted on the phone")
        }
        // Normally the telephony listener reports IDLE and finishes the call
        // object. Without READ_PHONE_STATE there is no listener, so end it here.
        synchronized(lock) {
            if (listener == null) {
                val current = active
                if (current != null && current.id == callId) {
                    current.state = "ended"
                    hub.publish("call.updated", JSONObject().put("call", current.json()))
                    active = null
                }
            }
        }
    }

    fun dtmf(callId: String, digit: String) {
        synchronized(lock) {
            val call = active ?: throw ApiException(404, "not_found", "No such call")
            if (call.id != callId) throw ApiException(404, "not_found", "No such call")
            if (call.state != "active") throw ApiException(400, "bad_request", "No active call")
            // No in-call Connection unless we are the default phone app; the
            // system dialer's on-screen keypad is where DTMF goes. PROTOCOL.md:
            // a no-op when not available.
            Log.d("acreetion-phone", "dtmf '$digit' ignored on $callId (not the default phone app)")
        }
    }
}
