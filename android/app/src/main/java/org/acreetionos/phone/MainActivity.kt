package org.acreetionos.phone

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.widget.Button
import android.widget.EditText
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat

class MainActivity : AppCompatActivity() {
    private lateinit var graph: AppGraph

    private lateinit var statusText: TextView
    private lateinit var urlText: TextView
    private lateinit var toggleButton: Button
    private lateinit var tokenText: TextView
    private lateinit var regenButton: Button
    private lateinit var portInput: EditText
    private lateinit var permsText: TextView
    private lateinit var grantButton: Button

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        graph = AppGraph.get(this)
        setContentView(R.layout.activity_main)

        statusText = findViewById(R.id.statusText)
        urlText = findViewById(R.id.urlText)
        toggleButton = findViewById(R.id.toggleButton)
        tokenText = findViewById(R.id.tokenText)
        regenButton = findViewById(R.id.regenButton)
        portInput = findViewById(R.id.portInput)
        permsText = findViewById(R.id.permsText)
        grantButton = findViewById(R.id.grantButton)

        toggleButton.setOnClickListener { toggleServer() }
        regenButton.setOnClickListener {
            graph.config.regenerateToken()
            refresh()
        }
        grantButton.setOnClickListener { requestMissingPermissions() }
    }

    override fun onResume() {
        super.onResume()
        refresh()
    }

    private fun refresh() {
        val running = graph.isRunning
        statusText.text = getString(if (running) R.string.status_running else R.string.status_stopped)
        urlText.text = if (running) Lan.url(graph.servingPort) else (graph.lastError ?: getString(R.string.url_stopped))
        toggleButton.text = getString(if (running) R.string.stop_server else R.string.start_server)
        tokenText.text = graph.config.token
        if (!running) portInput.setText(graph.config.port.toString())
        portInput.isEnabled = !running
        regenButton.isEnabled = !running
        permsText.text = permissionSummary()
        grantButton.isEnabled = missingPermissions().isNotEmpty()
    }

    private fun toggleServer() {
        if (graph.isRunning) {
            stopService(Intent(this, PhoneService::class.java))
            window.decorView.postDelayed({ refresh() }, 300)
            return
        }
        val port = portInput.text.toString().toIntOrNull()
        if (port == null || port !in 1..65535) {
            Toast.makeText(this, getString(R.string.bad_port), Toast.LENGTH_SHORT).show()
            return
        }
        graph.config.port = port
        ContextCompat.startForegroundService(this, Intent(this, PhoneService::class.java))
        // The service starts on the main thread right after this returns;
        // refresh once it has had the chance to.
        window.decorView.postDelayed({ refresh() }, 400)
    }

    private fun allPermissions(): List<String> = buildList {
        add(Manifest.permission.RECEIVE_SMS)
        add(Manifest.permission.READ_SMS)
        add(Manifest.permission.SEND_SMS)
        add(Manifest.permission.READ_PHONE_STATE)
        add(Manifest.permission.CALL_PHONE)
        add(Manifest.permission.ANSWER_PHONE_CALLS)
        add(Manifest.permission.READ_CALL_LOG)
        add(Manifest.permission.READ_CONTACTS)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) add(Manifest.permission.POST_NOTIFICATIONS)
    }

    private fun missingPermissions(): List<String> =
        allPermissions().filter { ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED }

    private fun permissionSummary(): String {
        fun granted(vararg permissions: String) =
            permissions.all { ContextCompat.checkSelfPermission(this, it) == PackageManager.PERMISSION_GRANTED }

        val parts = ArrayList<String>()
        parts.add("SMS " + if (granted(Manifest.permission.RECEIVE_SMS, Manifest.permission.READ_SMS, Manifest.permission.SEND_SMS)) "✓" else "✗")
        parts.add(
            "Phone " + if (granted(
                    Manifest.permission.READ_PHONE_STATE,
                    Manifest.permission.CALL_PHONE,
                    Manifest.permission.ANSWER_PHONE_CALLS,
                    Manifest.permission.READ_CALL_LOG,
                )
            ) "✓" else "✗"
        )
        parts.add("Contacts " + if (granted(Manifest.permission.READ_CONTACTS)) "✓" else "✗")
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            parts.add("Notifications " + if (granted(Manifest.permission.POST_NOTIFICATIONS)) "✓" else "✗")
        }
        return parts.joinToString("    ")
    }

    private fun requestMissingPermissions() {
        val missing = missingPermissions()
        if (missing.isEmpty()) return
        requestPermissions(missing.toTypedArray(), REQUEST_PERMISSIONS)
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        graph.names.clearCache()
        // READ_PHONE_STATE may have just arrived; the call listener needs it.
        if (graph.isRunning) graph.calls.startListening()
        refresh()
    }

    companion object {
        private const val REQUEST_PERMISSIONS = 1
    }
}
