package org.acreetionos.phone

import java.net.Inet4Address
import java.net.NetworkInterface

/** LAN address of this phone, for display + the notification. */
object Lan {
    fun address(): String? {
        try {
            for (iface in NetworkInterface.getNetworkInterfaces()) {
                if (!iface.isUp || iface.isLoopback) continue
                for (addr in iface.inetAddresses) {
                    if (addr is Inet4Address && !addr.isLoopbackAddress) return addr.hostAddress
                }
            }
        } catch (e: Exception) {
            // fall through to localhost
        }
        return null
    }

    fun url(port: Int): String = "http://${address() ?: "127.0.0.1"}:$port"
}
