package org.acreetionos.phone

import android.content.Context
import java.security.SecureRandom

/** Token + port, in private SharedPreferences (allowBackup=false in the manifest). */
class Config(context: Context) {
    private val prefs = context.applicationContext.getSharedPreferences("config", Context.MODE_PRIVATE)

    /** Generated on first use so there is never a window with an empty token. */
    val token: String
        get() = prefs.getString(KEY_TOKEN, null) ?: regenerateToken()

    var port: Int
        get() = prefs.getInt(KEY_PORT, DEFAULT_PORT)
        set(value) = prefs.edit().putInt(KEY_PORT, value.coerceIn(1, 65535)).apply()

    fun regenerateToken(): String {
        val bytes = ByteArray(16)
        SecureRandom().nextBytes(bytes)
        val fresh = bytes.joinToString("") { "%02x".format(it) }
        prefs.edit().putString(KEY_TOKEN, fresh).apply()
        return fresh
    }

    companion object {
        const val DEFAULT_PORT = 8790
        private const val KEY_TOKEN = "token"
        private const val KEY_PORT = "port"
    }
}
