package org.acreetionos.phone

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.net.Uri
import android.provider.ContactsContract
import androidx.core.content.ContextCompat
import java.util.concurrent.ConcurrentHashMap

/** Phone number → contact name, best effort (READ_CONTACTS is optional). */
class ContactNames(private val context: Context) {
    private val cache = ConcurrentHashMap<String, String>()

    fun lookup(address: String): String? {
        if (address.isEmpty()) return null
        cache[address]?.let { return it.ifEmpty { null } }
        if (ContextCompat.checkSelfPermission(context, Manifest.permission.READ_CONTACTS) != PackageManager.PERMISSION_GRANTED) {
            return null
        }
        val name = try {
            val uri = Uri.withAppendedPath(ContactsContract.PhoneLookup.CONTENT_FILTER_URI, Uri.encode(address))
            context.contentResolver.query(uri, arrayOf(ContactsContract.PhoneLookup.DISPLAY_NAME), null, null, null)?.use { cursor ->
                if (cursor.moveToFirst()) cursor.getString(0) else null
            }
        } catch (e: Exception) {
            null
        }
        // Cache misses too (as "") — cleared when permissions change.
        cache[address] = name ?: ""
        return name
    }

    fun clearCache() = cache.clear()
}
