package com.ecosync.app.data

import android.Manifest
import android.annotation.SuppressLint
import android.bluetooth.BluetoothA2dp
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothManager
import android.bluetooth.BluetoothProfile
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.provider.Settings
import androidx.core.content.ContextCompat

class AndroidBluetoothController(private val context: Context) {
    private val manager = context.getSystemService(Context.BLUETOOTH_SERVICE) as? BluetoothManager
    private val adapter: BluetoothAdapter? = manager?.adapter
    private var a2dpProxy: BluetoothA2dp? = null

    private val profileListener = object : BluetoothProfile.ServiceListener {
        override fun onServiceConnected(profile: Int, proxy: BluetoothProfile?) {
            if (profile == BluetoothProfile.A2DP && proxy is BluetoothA2dp) {
                a2dpProxy = proxy
            }
        }

        override fun onServiceDisconnected(profile: Int) {
            if (profile == BluetoothProfile.A2DP) {
                a2dpProxy = null
            }
        }
    }

    fun start() {
        if (!hasPermission()) return
        runCatching {
            adapter?.getProfileProxy(context, profileListener, BluetoothProfile.A2DP)
        }
    }

    fun stop() {
        val proxy = a2dpProxy ?: return
        runCatching {
            adapter?.closeProfileProxy(BluetoothProfile.A2DP, proxy)
        }
        a2dpProxy = null
    }

    fun hasPermission(): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            ContextCompat.checkSelfPermission(context, Manifest.permission.BLUETOOTH_CONNECT) ==
                PackageManager.PERMISSION_GRANTED
        } else {
            true
        }
    }

    @SuppressLint("MissingPermission")
    fun listPairedDevices(): List<AudioDevice> {
        if (!hasPermission() || adapter == null || !adapter.isEnabled) return emptyList()
        val connectedMacs = runCatching {
            a2dpProxy?.connectedDevices?.map { it.address }?.toSet() ?: emptySet()
        }.getOrDefault(emptySet())

        return adapter.bondedDevices.orEmpty().map { dev ->
            val name = dev.name ?: dev.address
            val isConnected = dev.address in connectedMacs || isDeviceConnectedReflection(dev)
            AudioDevice(
                mac = dev.address,
                name = name,
                connected = isConnected,
                battery = readBatteryLevel(dev),
                kind = classifyHeadphones(name),
            )
        }.sortedWith(
            compareBy<AudioDevice> { it.kind == "generic" }
                .thenBy { it.name.lowercase() }
                .thenBy { it.mac }
        )
    }

    @SuppressLint("MissingPermission")
    fun connect(mac: String): Boolean {
        if (!hasPermission() || adapter == null) return false
        val device = adapter.bondedDevices.orEmpty().firstOrNull { it.address.equals(mac, ignoreCase = true) }
            ?: return false
        val proxy = a2dpProxy
        if (proxy != null) {
            val invoked = runCatching {
                val m = proxy.javaClass.getMethod("connect", BluetoothDevice::class.java)
                m.invoke(proxy, device) as? Boolean ?: false
            }.getOrDefault(false)
            if (invoked) return true
        }
        // Fallback: open system Bluetooth settings so the user can tap once if OEM blocks hidden A2DP API
        val intent = Intent(Settings.ACTION_BLUETOOTH_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        runCatching { context.startActivity(intent) }
        return false
    }

    @SuppressLint("MissingPermission")
    fun disconnect(mac: String): Boolean {
        if (!hasPermission() || adapter == null) return false
        val device = adapter.bondedDevices.orEmpty().firstOrNull { it.address.equals(mac, ignoreCase = true) }
            ?: return false
        val proxy = a2dpProxy ?: return false
        return runCatching {
            val m = proxy.javaClass.getMethod("disconnect", BluetoothDevice::class.java)
            m.invoke(proxy, device) as? Boolean ?: false
        }.getOrDefault(false)
    }

    private fun isDeviceConnectedReflection(device: BluetoothDevice): Boolean {
        return runCatching {
            val m = device.javaClass.getMethod("isConnected")
            m.invoke(device) as? Boolean ?: false
        }.getOrDefault(false)
    }

    private fun readBatteryLevel(device: BluetoothDevice): Int? {
        val level = runCatching {
            val m = device.javaClass.getMethod("getBatteryLevel")
            m.invoke(device) as? Int
        }.getOrNull()
        return if (level != null && level in 0..100) level else null
    }

    private fun classifyHeadphones(name: String): String {
        val low = name.lowercase()
        return when {
            "buds2" in low || "buds 2" in low -> "galaxy_buds2"
            "770nc" in low || ("jbl" in low && "tune" in low) -> "jbl_770nc"
            listOf("buds", "jbl", "airpods", "wh-", "wf-", "headphone").any { it in low } -> "headphones"
            else -> "generic"
        }
    }
}
