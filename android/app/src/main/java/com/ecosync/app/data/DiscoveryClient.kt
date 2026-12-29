package com.ecosync.app.data

import android.content.Context
import android.net.wifi.WifiManager
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.isActive
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.HttpURLConnection
import java.net.Inet4Address
import java.net.InetSocketAddress
import java.net.NetworkInterface
import java.net.URL

class DiscoveryClient(
    private val port: Int = 8766,
) {
    suspend fun listen(
        context: Context,
        onDiscovered: (DiscoveredHost) -> Unit,
    ) = withContext(Dispatchers.IO) {
        val wifi = context.applicationContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager
        val lock = runCatching {
            wifi?.createMulticastLock("EcoSyncDiscovery")?.apply {
                setReferenceCounted(false)
                acquire()
            }
        }.getOrNull()

        var socket: DatagramSocket? = null
        try {
            socket = DatagramSocket(null).apply {
                reuseAddress = true
                broadcast = true
                soTimeout = 1500
                bind(InetSocketAddress(port))
            }
            val buffer = ByteArray(2048)
            while (currentCoroutineContext().isActive) {
                val packet = DatagramPacket(buffer, buffer.size)
                try {
                    socket.receive(packet)
                    val raw = String(packet.data, 0, packet.length, Charsets.UTF_8)
                    val json = JSONObject(raw)
                    if (json.optString("magic") == "ecosync_v1") {
                        val host = DiscoveredHost(
                            deviceId = json.optString("device_id"),
                            name = json.optString("name", packet.address.hostAddress ?: "Linux"),
                            os = json.optString("os", "linux"),
                            ip = packet.address.hostAddress ?: continue,
                            httpPort = json.optInt("http_port", 8765),
                        )
                        onDiscovered(host)
                    }
                } catch (_: Exception) {
                    // Timeout or malformed packet
                }
            }
        } catch (_: Exception) {
            // Bind failed
        } finally {
            socket?.close()
            runCatching { if (lock?.isHeld == true) lock.release() }
        }
    }

    /** Fast parallel HTTP /api/info scan across the phone's Wi-Fi / Hotspot /24 subnets. */
    suspend fun scanSubnet(
        httpPort: Int = 8765,
        onDiscovered: (DiscoveredHost) -> Unit,
    ) = withContext(Dispatchers.IO) {
        val localIps = getLocalLanIpv4s()
        if (localIps.isEmpty()) return@withContext
        val sem = Semaphore(32)

        for (localIp in localIps) {
            val prefix = localIp.substringBeforeLast(".")
            coroutineScope {
                (1..254).map { lastOctet ->
                    async {
                        val candidate = "$prefix.$lastOctet"
                        if (candidate == localIp) return@async
                        sem.withPermit {
                            val host = probeHost(candidate, httpPort)
                            if (host != null) onDiscovered(host)
                        }
                    }
                }.awaitAll()
            }
        }
    }

    private fun probeHost(ip: String, httpPort: Int): DiscoveredHost? {
        return runCatching {
            val conn = (URL("http://$ip:$httpPort/api/info").openConnection() as HttpURLConnection).apply {
                connectTimeout = 350
                readTimeout = 450
                requestMethod = "GET"
            }
            try {
                if (conn.responseCode == 200) {
                    val text = conn.inputStream.bufferedReader().readText()
                    val json = JSONObject(text)
                    val id = json.optString("device_id")
                    if (id.isNotBlank()) {
                        DiscoveredHost(
                            deviceId = id,
                            name = json.optString("name", ip),
                            os = json.optString("os", "linux"),
                            ip = ip,
                            httpPort = json.optInt("http_port", httpPort),
                        )
                    } else null
                } else null
            } finally {
                conn.disconnect()
            }
        }.getOrNull()
    }

    private fun getLocalLanIpv4s(): List<String> {
        return runCatching {
            val ifaces = NetworkInterface.getNetworkInterfaces().toList()
                .filter { it.isUp && !it.isLoopback }
            val preferred = mutableListOf<String>()
            val others = mutableListOf<String>()
            for (iface in ifaces) {
                val name = iface.name.lowercase()
                val isHotspotOrWifi = name.startsWith("wlan") || name.startsWith("ap") ||
                    name.startsWith("swlan") || name.startsWith("rndis") || name.startsWith("usb")
                val isCellular = name.startsWith("rmnet") || name.startsWith("ccmni") || name.startsWith("tun")
                for (addr in iface.inetAddresses.toList().filterIsInstance<Inet4Address>()) {
                    if (addr.isLoopbackAddress) continue
                    val ip = addr.hostAddress ?: continue
                    if (isHotspotOrWifi) preferred.add(ip)
                    else if (!isCellular && addr.isSiteLocalAddress) others.add(ip)
                }
            }
            (preferred + others).distinct()
        }.getOrDefault(emptyList())
    }
}
