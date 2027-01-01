package org.acreetionos.phone

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper

data class LocalMessage(
    val id: String,
    val address: String,
    val body: String,
    val dateMs: Long,
    val status: String,
)

/**
 * Small phone-side store for the pieces the Telephony provider can't hold
 * when this app is not the default SMS app:
 *
 * - messages sent from the desktop (SmsManager sends them, but only the
 *   default SMS app may write rows into the system SMS provider), and
 * - read markers so "mark read" from the desktop sticks for our own unread
 *   count even without write access to the provider.
 */
class LocalStore(context: Context) : SQLiteOpenHelper(context.applicationContext, "phone.db", null, 1) {

    override fun onCreate(db: SQLiteDatabase) {
        db.execSQL(
            """CREATE TABLE local_messages (
                 id TEXT PRIMARY KEY,
                 address TEXT NOT NULL,
                 body TEXT NOT NULL,
                 date_ms INTEGER NOT NULL,
                 status TEXT NOT NULL,
                 parts INTEGER NOT NULL,
                 sent_parts INTEGER NOT NULL DEFAULT 0,
                 delivered_parts INTEGER NOT NULL DEFAULT 0
               )"""
        )
        db.execSQL("CREATE TABLE read_marks (address TEXT PRIMARY KEY, timestamp_ms INTEGER NOT NULL)")
    }

    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) = Unit

    // -- local (desktop-sent) messages -----------------------------------

    fun insertLocal(id: String, address: String, body: String, dateMs: Long, parts: Int) {
        val values = ContentValues().apply {
            put("id", id)
            put("address", address)
            put("body", body)
            put("date_ms", dateMs)
            put("status", "pending")
            put("parts", parts)
        }
        writableDatabase.insertOrThrow("local_messages", null, values)
    }

    fun get(id: String): LocalMessage? =
        readableDatabase.rawQuery(
            "SELECT id, address, body, date_ms, status FROM local_messages WHERE id = ?",
            arrayOf(id),
        ).use { cursor ->
            if (!cursor.moveToFirst()) return@use null
            LocalMessage(cursor.getString(0), cursor.getString(1), cursor.getString(2), cursor.getLong(3), cursor.getString(4))
        }

    fun messagesFor(address: String): List<LocalMessage> =
        queryList("SELECT id, address, body, date_ms, status FROM local_messages WHERE address = ? ORDER BY date_ms ASC", arrayOf(address))

    fun allMessages(): List<LocalMessage> =
        queryList("SELECT id, address, body, date_ms, status FROM local_messages ORDER BY date_ms ASC", null)

    private fun queryList(sql: String, args: Array<String>?): List<LocalMessage> =
        readableDatabase.rawQuery(sql, args).use { cursor ->
            val out = ArrayList<LocalMessage>()
            while (cursor.moveToNext()) {
                out.add(LocalMessage(cursor.getString(0), cursor.getString(1), cursor.getString(2), cursor.getLong(3), cursor.getString(4)))
            }
            out
        }

    // -- delivery status (called from SmsStatusReceiver broadcasts) -------

    /** Counts one sent part. Returns the new status when it changed, else null. */
    @Synchronized
    fun applySent(id: String): String? {
        val state = partState(id, "sent_parts") ?: return null
        val parts = state.first
        val sentParts = state.second
        val status = state.third
        val newStatus = if (status == "pending" && sentParts + 1 >= parts) "sent" else status
        writableDatabase.execSQL(
            "UPDATE local_messages SET sent_parts = ?, status = ? WHERE id = ?",
            arrayOf<Any>(sentParts + 1, newStatus, id),
        )
        return if (newStatus != status) newStatus else null
    }

    /** Counts one delivered part. Returns the new status when it changed, else null. */
    @Synchronized
    fun applyDelivered(id: String): String? {
        val state = partState(id, "delivered_parts") ?: return null
        val parts = state.first
        val deliveredParts = state.second
        val status = state.third
        val newStatus = when {
            status == "failed" -> status
            deliveredParts + 1 >= parts -> "delivered"
            else -> status
        }
        writableDatabase.execSQL(
            "UPDATE local_messages SET delivered_parts = ?, status = ? WHERE id = ?",
            arrayOf<Any>(deliveredParts + 1, newStatus, id),
        )
        return if (newStatus != status) newStatus else null
    }

    @Synchronized
    fun applyFailed(id: String): String? {
        val current = get(id)?.status ?: return null
        if (current == "failed") return null
        writableDatabase.execSQL("UPDATE local_messages SET status = 'failed' WHERE id = ?", arrayOf(id))
        return "failed"
    }

    /** Returns (parts, counter, status) for a local message, or null if unknown. */
    private fun partState(id: String, counterColumn: String): Triple<Int, Int, String>? =
        readableDatabase.rawQuery(
            "SELECT parts, $counterColumn, status FROM local_messages WHERE id = ?",
            arrayOf(id),
        ).use { cursor ->
            if (!cursor.moveToFirst()) return@use null
            Triple(cursor.getInt(0), cursor.getInt(1), cursor.getString(2))
        }

    // -- read markers ------------------------------------------------------

    fun setReadMark(address: String, timestampMs: Long) {
        val values = ContentValues().apply {
            put("address", address)
            put("timestamp_ms", timestampMs)
        }
        writableDatabase.insertWithOnConflict("read_marks", null, values, SQLiteDatabase.CONFLICT_REPLACE)
    }

    fun readMarks(): Map<String, Long> =
        readableDatabase.rawQuery("SELECT address, timestamp_ms FROM read_marks", null).use { cursor ->
            val out = HashMap<String, Long>()
            while (cursor.moveToNext()) out[cursor.getString(0)] = cursor.getLong(1)
            out
        }
}
