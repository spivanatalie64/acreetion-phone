package org.acreetionos.phone

import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.util.Log
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.GridLayout
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import android.telecom.CallAudioState

/**
 * This app's own in-call screen — the UI a default phone app has to provide:
 * full-screen incoming call (Answer / Decline), in-call screen (Hang up,
 * speaker toggle, DTMF pad). Not exported: only the call notification, the
 * full-screen intent and this app can open it.
 */
class InCallActivity : AppCompatActivity() {
    private lateinit var graph: AppGraph
    private lateinit var callerText: TextView
    private lateinit var stateText: TextView
    private lateinit var keypad: GridLayout
    private lateinit var keypadToggle: Button
    private lateinit var speakerButton: Button
    private lateinit var answerButton: Button
    private lateinit var declineButton: Button
    private lateinit var hangupButton: Button
    private val listener: () -> Unit = { refresh() }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        graph = AppGraph.get(this)
        showOverLockScreen()
        setContentView(R.layout.activity_incall)

        callerText = findViewById(R.id.callerText)
        stateText = findViewById(R.id.stateText)
        keypad = findViewById(R.id.keypad)
        keypadToggle = findViewById(R.id.keypadToggle)
        speakerButton = findViewById(R.id.speakerButton)
        answerButton = findViewById(R.id.answerButton)
        declineButton = findViewById(R.id.declineButton)
        hangupButton = findViewById(R.id.hangupButton)

        Keypad.wire(keypad) { digit -> activeId()?.let { id -> runCatching { graph.calls.dtmf(id, digit) } } }
        keypadToggle.setOnClickListener {
            keypad.visibility = if (keypad.visibility == View.VISIBLE) View.GONE else View.VISIBLE
        }
        speakerButton.setOnClickListener { toggleSpeaker() }
        answerButton.setOnClickListener { act(ACTION_ANSWER) }
        declineButton.setOnClickListener { act(ACTION_DECLINE) }
        hangupButton.setOnClickListener { act(ACTION_HANGUP) }

        handleIntentAction(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        handleIntentAction(intent)
    }

    override fun onResume() {
        super.onResume()
        graph.calls.addListener(listener)
        refresh()
    }

    override fun onPause() {
        graph.calls.removeListener(listener)
        super.onPause()
    }

    private fun activeId(): String? = graph.calls.activeId()

    /** Notification actions arrive as intents with ACTION_ANSWER / DECLINE / HANGUP. */
    private fun handleIntentAction(intent: Intent?) {
        val action = intent?.action ?: return
        if (action != ACTION_ANSWER && action != ACTION_DECLINE && action != ACTION_HANGUP) return
        act(action)
    }

    private fun act(action: String) {
        val id = activeId() ?: return
        runCatching {
            if (action == ACTION_ANSWER) graph.calls.answer(id) else graph.calls.hangup(id)
        }
    }

    private fun refresh() {
        val call = graph.calls.activeJson()
        if (call == null) {
            finish()
            return
        }
        val state = call.optString("state")
        val name = if (call.isNull("name")) "" else call.optString("name")
        val address = call.optString("address")
        callerText.text = name.ifEmpty { address }.ifEmpty { "Unknown caller" }
        stateText.text = when (state) {
            "ringing" -> "Incoming call"
            "dialing" -> "Dialing…"
            "active" -> "In call"
            "held" -> "On hold"
            else -> ""
        }

        val ringing = state == "ringing"
        val inCall = state == "active" || state == "held"
        answerButton.visibility = if (ringing) View.VISIBLE else View.GONE
        declineButton.visibility = if (ringing) View.VISIBLE else View.GONE
        hangupButton.visibility = if (ringing) View.GONE else View.VISIBLE
        keypadToggle.visibility = if (inCall) View.VISIBLE else View.GONE
        speakerButton.visibility = if (inCall) View.VISIBLE else View.GONE
        if (!inCall) keypad.visibility = View.GONE

        val route = graph.inCallService?.callAudioState?.route
        speakerButton.text = if (route == CallAudioState.ROUTE_SPEAKER) "Speaker on" else "Speaker"
    }

    private fun toggleSpeaker() {
        val service = graph.inCallService ?: return
        val current = service.callAudioState?.route ?: CallAudioState.ROUTE_EARPIECE
        val next = if (current == CallAudioState.ROUTE_SPEAKER) CallAudioState.ROUTE_EARPIECE else CallAudioState.ROUTE_SPEAKER
        try {
            service.setAudioRoute(next)
        } catch (e: Exception) {
            Log.w("acreetion-phone", "setAudioRoute($next) failed: ${e.message}")
        }
        refresh()
    }

    private fun showOverLockScreen() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
            setShowWhenLocked(true)
            setTurnScreenOn(true)
        } else {
            @Suppress("DEPRECATION")
            window.addFlags(WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED or WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON)
        }
    }

    companion object {
        const val ACTION_ANSWER = "org.acreetionos.phone.action.ANSWER_CALL"
        const val ACTION_DECLINE = "org.acreetionos.phone.action.DECLINE_CALL"
        const val ACTION_HANGUP = "org.acreetionos.phone.action.HANGUP_CALL"

        fun intent(context: Context, action: String? = null): Intent =
            Intent(context, InCallActivity::class.java).apply {
                if (action != null) setAction(action)
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP)
            }
    }
}
