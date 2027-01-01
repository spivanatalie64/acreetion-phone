package org.acreetionos.phone

import android.content.Intent
import android.os.Bundle
import android.widget.Button
import android.widget.EditText
import android.widget.GridLayout
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import org.acreetionos.phone.server.ApiException

/**
 * ACTION_DIAL target: number pad → Call. Goes through the same
 * [CallController.dial] as the desktop, so the call shows up on the desktop
 * too. Also the intent-filter the system's ROLE_DIALER qualification looks for.
 */
class DialerActivity : AppCompatActivity() {
    private lateinit var graph: AppGraph
    private lateinit var numberInput: EditText

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        graph = AppGraph.get(this)
        setContentView(R.layout.activity_dialer)

        numberInput = findViewById(R.id.numberInput)
        Keypad.wire(findViewById<GridLayout>(R.id.keypad)) { digit -> numberInput.append(digit) }
        findViewById<Button>(R.id.backspaceButton).setOnClickListener {
            val text = numberInput.text.toString()
            if (text.isNotEmpty()) numberInput.setText(text.dropLast(1))
        }
        findViewById<Button>(R.id.callButton).setOnClickListener { placeCall() }

        if (intent?.action == Intent.ACTION_DIAL) {
            val fromUri = intent.data?.schemeSpecificPart
            if (!fromUri.isNullOrEmpty()) numberInput.setText(fromUri)
        }
    }

    private fun placeCall() {
        val number = numberInput.text.toString().trim()
        if (number.isEmpty()) return
        try {
            graph.calls.dial(number)
            finish()
        } catch (e: ApiException) {
            Toast.makeText(this, e.message, Toast.LENGTH_LONG).show()
        }
    }
}
