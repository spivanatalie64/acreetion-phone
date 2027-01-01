package org.acreetionos.phone

import android.app.Application
import android.content.Context
import android.telecom.InCallService
import org.acreetionos.phone.server.EventHub
import org.acreetionos.phone.server.PhoneBackend
import org.acreetionos.phone.server.PhoneServer

/**
 * Process-wide singletons. The SMS receiver, the status receiver and the
 * service all need the same store, hub and call controller, and the
 * activity reads the server state from here.
 */
class AppGraph private constructor(app: Application) {
    val config = Config(app)
    val hub = EventHub()
    val store = LocalStore(app)
    val names = ContactNames(app)
    val sms = SmsRepository(app, store, names, hub)
    val calls = CallController(app, hub, names)
    val backend: PhoneBackend = AndroidBackend(app, sms, calls)

    @Volatile
    var server: PhoneServer? = null
        private set

    @Volatile
    var servingPort: Int = 0
        private set

    @Volatile
    var lastError: String? = null
        private set

    /** Set while the system has bound PhoneInCallService (app is the default phone app). */
    @Volatile
    var inCallService: InCallService? = null

    val isRunning: Boolean get() = server != null

    @Synchronized
    fun startServer(): Boolean {
        if (server != null) return true
        lastError = null
        val port = config.port
        return try {
            val started = PhoneServer(backend, hub, config.token, port)
            started.start()
            server = started
            servingPort = port
            true
        } catch (e: Exception) {
            lastError = "Couldn't open port $port: ${e.message ?: e.javaClass.simpleName}"
            false
        }
    }

    @Synchronized
    fun stopServer() {
        server?.stop()
        server = null
        servingPort = 0
    }

    companion object {
        @Volatile
        private var instance: AppGraph? = null

        fun get(context: Context): AppGraph {
            instance?.let { return it }
            synchronized(this) {
                instance?.let { return it }
                val app = context.applicationContext as Application
                return AppGraph(app).also { instance = it }
            }
        }
    }
}
