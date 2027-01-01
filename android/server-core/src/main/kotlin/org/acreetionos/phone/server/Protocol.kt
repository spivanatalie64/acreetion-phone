package org.acreetionos.phone.server

import org.json.JSONObject

const val PROTOCOL_VERSION = 1
const val APP_NAME = "acreetion-phone"
const val APP_VERSION = "0.1.0"

/**
 * An error that maps straight onto an HTTP error response from PROTOCOL.md.
 * Backends throw it for protocol-level failures: 404 not_found, 400
 * bad_request, 502 upstream_failed when the phone's own stack refuses or a
 * permission is missing.
 */
class ApiException(val status: Int, val code: String, override val message: String) : Exception(message)

/** `{"error": {"code": ..., "message": ...}}` — the error shape in PROTOCOL.md. */
fun apiError(code: String, message: String): JSONObject =
    JSONObject().put("error", JSONObject().put("code", code).put("message", message))

/** String member, or null when missing or JSON null (org.json's optString returns "null" for that). */
fun JSONObject.str(key: String): String? {
    if (!has(key) || isNull(key)) return null
    return opt(key)?.toString()
}

fun JSONObject.orNull(key: String, value: JSONObject?): JSONObject =
    put(key, value ?: JSONObject.NULL)
