package org.acreetionos.phone

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.telecom.Call as TelecomCall
import android.telecom.TelecomManager
import android.telecom.VideoProfile
import android.telephony.PhoneStateListener
import android.telephony.TelephonyManager
import android.util.Log
import androidx.core.content.ContextCompat
import org.acreetionos.phone.server.ApiException
import org.acreetionos.phone.server.EventHub
import org.json.JSONObject
import java.util.UUID
import java.util.concurrent.CopyOnWriteArrayList

/**
 * Calls, in two modes:
 *
 * - **Default phone app** (this app holds ROLE_DIALER): every call arrives as a
 *   telecom `Call` from [PhoneInCallService] — real number, direction, state —
 *   and answer / DTMF / hang up go through that Call. Dial uses
 *   `TelecomManager.placeCall`.
 * - **Not the default phone app** (v1 behaviour): `PhoneStateListener` tracks
 *   the call state, `placeCall` still places outgoing calls, hang up/decline
 *   uses `TelecomManager.endCall()`, answering from the desktop is refused
 *   with an honest 400 and DTMF is a logged no-op (PROTOCOL.md).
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
    private val mainHandler = Handler(Looper.getMainLooper())
    private val uiListeners = CopyOnWriteArrayList<() -> Unit>()

    // Default-dialer mode: the telecom Call bound by PhoneInCallService.
    private var inCallServiceBound = false
    private var telecomCall: TelecomCall? = null
    private val telecomCallbacks = HashMap<TelecomCall, TelecomCall.Callback>()

    private fun has(permission: String) =
        ContextCompat.checkSelfPermission(context, permission) == PackageManager.PERMISSION_GRANTED

    private fun newId() = "call-" + UUID.randomUUID().toString().substring(0, 8)

    private fun isDefaultDialer(): Boolean = try {
        context.getSystemService(TelecomManager::class.java)?.defaultDialerPackage == context.packageName
    } catch (e: Exception) {
        false
    }

    // -- UI listeners (the in-call screen re-renders on state changes) ----

    fun addListener(l: () -> Unit) { uiListeners.add(l) }

    fun removeListener(l: () -> Unit) { uiListeners.remove(l) }

    /** Always delivered on the main thread — callers may touch views. */
    internal fun notifyUi() {
        mainHandler.post { for (l in uiListeners) l() }
    }

    // -- default-dialer mode: hooks called by PhoneInCallService ----------

    fun onInCallServiceCreated() {
        synchronized(lock) { inCallServiceBound = true }
        notifyUi()
    }

    fun onInCallServiceDestroyed() {
        var ended: JSONObject? = null
        synchronized(lock) {
            inCallServiceBound = false
            for ((call, callback) in telecomCallbacks) runCatching { call.unregisterCallback(callback) }
            telecomCallbacks.clear()
            telecomCall = null
            val current = active
            if (current != null && current.state != "ended") {
                current.state = "ended"
                ended = current.json()
            }
            active = null
        }
        ended?.let { hub.publish("call.updated", JSONObject().put("call", it)) }
        notifyUi()
    }

    fun onInCallAdded(call: TelecomCall) {
        if (synchronized(lock) { telecomCallbacks.containsKey(call) }) return
        val details = call.details
        val address = details.handle?.schemeSpecificPart ?: ""
        val direction = when {
            Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q &&
                details.callDirection == TelecomCall.Details.DIRECTION_INCOMING -> "in"
            details.state == TelecomCall.STATE_RINGING || details.state == TelecomCall.STATE_SIMULATED_RINGING -> "in"
            else -> "out"
        }
        val state = mapTelecomState(details.state)
        val callback = object : TelecomCall.Callback() {
            override fun onStateChanged(call: TelecomCall, state: Int) = onInCallState(call, state)
            override fun onDetailsChanged(call: TelecomCall, details: TelecomCall.Details) = onInCallState(call, details.state)
        }
        call.registerCallback(callback, mainHandler)

        var eventName: String? = null
        var eventData: JSONObject? = null
        synchronized(lock) {
            telecomCallbacks[call] = callback
            val current = active
            if (current != null && current.state != "ended" && telecomCall == null &&
                current.direction == "out" && direction == "out" &&
                (current.address == address || address.isEmpty())
            ) {
                // Our own dial() produced this call through placeCall(): adopt it
                // instead of announcing the same call twice.
                telecomCall = call
                if (state != current.state && state != "dialing") {
                    current.state = state
                    eventName = "call.updated"
                    eventData = JSONObject().put("call", current.json())
                }
            } else {
                // Incoming call, or one placed on the phone itself.
                val proto = Call(newId(), address, names.lookup(address), direction, state, System.currentTimeMillis())
                active = proto
                telecomCall = call
                eventName = if (direction == "in" && state == "ringing") "call.incoming" else "call.updated"
                eventData = JSONObject().put("call", proto.json())
            }
        }
        if (eventName != null && eventData != null) hub.publish(eventName!!, eventData!!)
        notifyUi()
    }

    fun onInCallState(call: TelecomCall, telecomState: Int) {
        val mapped = mapTelecomState(telecomState)
        var ended: JSONObject? = null
        var changed: JSONObject? = null
        synchronized(lock) {
            if (telecomCall !== call) return
            val current = active ?: return
            if (current.state == "ended" || current.state == mapped) return
            current.state = mapped
            if (mapped == "ended") {
                ended = current.json()
                active = null
                telecomCall = null
            } else {
                changed = current.json()
            }
        }
        ended?.let { hub.publish("call.updated", JSONObject().put("call", it)) }
        changed?.let { hub.publish("call.updated", JSONObject().put("call", it)) }
        notifyUi()
    }

    fun onInCallRemoved(call: TelecomCall) {
        var ended: JSONObject? = null
        synchronized(lock) {
            telecomCallbacks.remove(call)?.let { callback -> runCatching { call.unregisterCallback(callback) } }
            if (telecomCall === call) {
                val current = active
                if (current != null && current.state != "ended") {
                    current.state = "ended"
                    ended = current.json()
                }
                active = null
                telecomCall = null
            }
        }
        ended?.let { hub.publish("call.updated", JSONObject().put("call", it)) }
        notifyUi()
    }

    private fun mapTelecomState(state: Int): String = when (state) {
        TelecomCall.STATE_RINGING, TelecomCall.STATE_SIMULATED_RINGING -> "ringing"
        TelecomCall.STATE_ACTIVE, TelecomCall.STATE_AUDIO_PROCESSING -> "active"
        TelecomCall.STATE_HOLDING -> "held"
        TelecomCall.STATE_DISCONNECTED, TelecomCall.STATE_DISCONNECTING -> "ended"
        else -> "dialing" // DIALING, NEW, CONNECTING, SELECT_PHONE_ACCOUNT
    }

    // -- fallback mode: telephony listener (not the default phone app) -----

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
        // The InCallService owns call tracking when we're the default phone
        // app; don't double-announce calls from the telephony listener.
        if (synchronized(lock) { inCallServiceBound } || isDefaultDialer()) return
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
        notifyUi()
    }

    // -- protocol operations ----------------------------------------------

    fun activeJson(): JSONObject? = synchronized(lock) {
        active?.takeIf { it.state != "ended" }?.json()
    }

    fun activeId(): String? = synchronized(lock) { active?.takeIf { it.state != "ended" }?.id }

    fun dial(address: String): JSONObject {
        val call = Call(newId(), address, names.lookup(address), "out", "dialing", System.currentTimeMillis())
        synchronized(lock) {
            if (active != null) throw ApiException(400, "bad_request", "A call is already active")
            if (!has(Manifest.permission.CALL_PHONE)) {
                throw ApiException(502, "upstream_failed", "CALL_PHONE permission not granted on the phone")
            }
            active = call
        }
        hub.publish("call.updated", JSONObject().put("call", call.json()))
        try {
            // TelecomManager.placeCall works with and without the default
            // dialer role, and needs no ACTION_CALL activity of ours (which we
            // wouldn't have once we are the dialer). The call, audio included,
            // stays on this phone.
            val telecom = context.getSystemService(TelecomManager::class.java)
                ?: throw IllegalStateException("Telecom service unavailable")
            telecom.placeCall(Uri.fromParts("tel", address, null), Bundle())
        } catch (e: Exception) {
            var ended: JSONObject? = null
            synchronized(lock) {
                if (active === call) {
                    call.state = "ended"
                    ended = call.json()
                    active = null
                }
            }
            ended?.let { hub.publish("call.updated", JSONObject().put("call", it)) }
            notifyUi()
            throw ApiException(502, "upstream_failed", "Couldn't place the call: ${e.message ?: e.javaClass.simpleName}")
        }
        notifyUi()
        return call.json()
    }

    fun answer(callId: String): JSONObject {
        var bound: TelecomCall? = null
        synchronized(lock) {
            val call = active ?: throw ApiException(404, "not_found", "No such call")
            if (call.id != callId) throw ApiException(404, "not_found", "No such call")
            if (call.state != "ringing") throw ApiException(400, "bad_request", "Call is not ringing")
            bound = telecomCall
            if (bound == null) {
                // Not the default phone app: Android only lets the default
                // dialer pick up a call. Say so instead of pretending.
                throw ApiException(
                    400, "bad_request",
                    "Answer on the phone — answering from the desktop needs this app to be the default phone app",
                )
            }
        }
        try {
            bound!!.answer(VideoProfile.STATE_AUDIO_ONLY)
        } catch (e: Exception) {
            throw ApiException(502, "upstream_failed", "Couldn't answer the call: ${e.message ?: e.javaClass.simpleName}")
        }
        var response: JSONObject? = null
        var changed = false
        synchronized(lock) {
            val current = active
            if (current != null && current.id == callId) {
                when (current.state) {
                    "ringing" -> {
                        current.state = "active"
                        response = current.json()
                        changed = true
                    }
                    "active" -> response = current.json() // the state callback beat us to it
                }
            }
        }
        val out = response
            ?: throw ApiException(502, "upstream_failed", "The call ended before it could be answered")
        if (changed) hub.publish("call.updated", JSONObject().put("call", out))
        notifyUi()
        return out
    }

    fun hangup(callId: String) {
        var bound: TelecomCall? = null
        synchronized(lock) {
            val call = active ?: throw ApiException(404, "not_found", "No such call")
            if (call.id != callId) throw ApiException(404, "not_found", "No such call")
            bound = telecomCall
        }
        bound?.let { call ->
            // Works on an active call and rejects a ringing incoming call.
            call.disconnect()
            return
        }
        // Fallback when not the default phone app.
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
        var ended: JSONObject? = null
        synchronized(lock) {
            if (listener == null) {
                val current = active
                if (current != null && current.id == callId) {
                    current.state = "ended"
                    ended = current.json()
                    active = null
                }
            }
        }
        ended?.let { hub.publish("call.updated", JSONObject().put("call", it)) }
        notifyUi()
    }

    fun dtmf(callId: String, digit: String) {
        var bound: TelecomCall? = null
        synchronized(lock) {
            val call = active ?: throw ApiException(404, "not_found", "No such call")
            if (call.id != callId) throw ApiException(404, "not_found", "No such call")
            if (call.state != "active") throw ApiException(400, "bad_request", "No active call")
            bound = telecomCall
        }
        val call = bound
        if (call == null) {
            // No in-call connection unless we are the default phone app;
            // PROTOCOL.md says a no-op when not available.
            Log.d("acreetion-phone", "dtmf '$digit' ignored on $callId (not the default phone app)")
            return
        }
        val tone = digit[0]
        try {
            call.playDtmfTone(tone)
            mainHandler.postDelayed({ runCatching { call.stopDtmfTone() } }, 160)
            Log.d("acreetion-phone", "dtmf '$digit' played on $callId")
        } catch (e: Exception) {
            throw ApiException(502, "upstream_failed", "Couldn't play DTMF: ${e.message ?: e.javaClass.simpleName}")
        }
    }
}
