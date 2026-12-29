package com.ecosync.app.data

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import androidx.core.app.NotificationCompat
import androidx.core.content.FileProvider
import com.ecosync.app.ClipboardSyncActivity
import com.ecosync.app.MainActivity
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

class EcoSyncService : Service() {
    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    override fun onCreate() {
        super.onCreate()
        ensureInitialized(applicationContext)
        startForegroundNotification("EcoSync активен в фоне")

        serviceScope.launch {
            val prefs = getSharedPreferences("ecosync_prefs", Context.MODE_PRIVATE)
            val savedIp = prefs.getString("last_ip", "") ?: ""
            if (savedIp.isNotBlank() && !client.state.value.isOnline) {
                client.connect(DiscoveredHost("saved", savedIp, "linux", savedIp, 8765))
            }

            launch {
                discovery.listen(applicationContext) { host ->
                    prefs.edit().putString("last_ip", host.ip).apply()
                    client.onHostDiscovered(host)
                }
            }

            launch {
                discovery.scanSubnet { host ->
                    prefs.edit().putString("last_ip", host.ip).apply()
                    client.onHostDiscovered(host)
                }
            }

            // Keep WebSocket alive & sync phone player/Bluetooth state even when user switches apps
            launch {
                var lastOnline = false
                delay(2000)
                while (isActive) {
                    val cur = client.state.value
                    if (cur.isOnline) {
                        if (!lastOnline) {
                            lastOnline = true
                            updateNotification("Подключено к ${cur.connectedHost?.name ?: "ПК"}")
                        }
                        syncLocalStateToPc(applicationContext)
                        delay(1500)
                    } else {
                        if (lastOnline) {
                            lastOnline = false
                            updateNotification("Переподключение к ПК...")
                        }
                        if (!client.isConnecting && cur.connectedHost != null) {
                            client.connect(cur.connectedHost)
                        }
                        delay(4000)
                    }
                }
            }
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        return START_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        super.onDestroy()
        serviceScope.cancel()
        client.disconnect()
        btController?.stop()
    }

    private fun startForegroundNotification(text: String) {
        val channelId = CHANNEL_ID
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val mgr = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            val ch = NotificationChannel(channelId, "EcoSync Sync", NotificationManager.IMPORTANCE_LOW).apply {
                setShowBadge(false)
            }
            mgr.createNotificationChannel(ch)
        }
        val notif = buildNotification(text)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NOTIF_ID, notif, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        } else {
            startForeground(NOTIF_ID, notif)
        }
    }

    private fun updateNotification(text: String) {
        val mgr = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        mgr.notify(NOTIF_ID, buildNotification(text))
    }

    private fun buildNotification(text: String): Notification {
        val openIntent = Intent(this, MainActivity::class.java)
        val pending = PendingIntent.getActivity(
            this,
            0,
            openIntent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val sendClipIntent = Intent(this, ClipboardSyncActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_NO_ANIMATION)
        val sendClipPending = PendingIntent.getActivity(
            this,
            1,
            sendClipIntent,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("EcoSync")
            .setContentText(text)
            .setSmallIcon(android.R.drawable.stat_sys_data_bluetooth)
            .setOngoing(true)
            .setSilent(true)
            .setContentIntent(pending)
            .addAction(0, "Отправить буфер на ПК", sendClipPending)
            .build()
    }

    companion object {
        private const val CHANNEL_ID = "ecosync_bg_channel"
        private const val HANDOFF_CHANNEL_ID = "ecosync_handoff_channel"
        private const val NOTIF_ID = 1042
        private const val HANDOFF_NOTIF_ID = 1043

        private fun openUrlOrNotify(appContext: Context, url: String) {
            val viewIntent = if (url.startsWith("ecosync://launch/")) {
                val pkg = url.removePrefix("ecosync://launch/").trim()
                appContext.packageManager.getLaunchIntentForPackage(pkg)
                    ?.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    ?: Intent(Intent.ACTION_VIEW, Uri.parse("https://music.yandex.ru/home"))
                        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            } else {
                Intent(Intent.ACTION_VIEW, Uri.parse(url))
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }

            // 1. Try direct launch (works when EcoSync is foreground or background-window permission granted)
            runCatching { appContext.startActivity(viewIntent) }

            // 2. Always show a high-priority heads-up notification so Android 15/16 NEVER silently drops it!
            val mgr = appContext.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                val ch = NotificationChannel(
                    HANDOFF_CHANNEL_ID,
                    "EcoSync Перевод плеера",
                    NotificationManager.IMPORTANCE_HIGH,
                )
                mgr.createNotificationChannel(ch)
            }

            val pending = PendingIntent.getActivity(
                appContext,
                (System.currentTimeMillis() and 0xFFFF).toInt(),
                viewIntent,
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
            )

            val label = when {
                "ru.yandex.music" in url.lowercase() || "music.yandex" in url.lowercase() -> "Открыть Яндекс Музыку"
                "youtube" in url.lowercase() || "youtu.be" in url.lowercase() -> "Открыть видео в YouTube"
                "spotify" in url.lowercase() -> "Открыть трек в Spotify"
                else -> "Открыть ссылку с ПК"
            }

            val notif = NotificationCompat.Builder(appContext, HANDOFF_CHANNEL_ID)
                .setContentTitle("EcoSync · Перевод с ПК")
                .setContentText(label)
                .setSmallIcon(android.R.drawable.ic_media_play)
                .setPriority(NotificationCompat.PRIORITY_HIGH)
                .setCategory(NotificationCompat.CATEGORY_MESSAGE)
                .setAutoCancel(true)
                .setContentIntent(pending)
                .build()

            mgr.notify(HANDOFF_NOTIF_ID, notif)
        }

        val discovery = DiscoveryClient()

        @Volatile
        var btController: AndroidBluetoothController? = null
            private set

        @Volatile
        lateinit var client: EcoSyncClient
            private set

        @Volatile
        private var initialized = false

        @Volatile
        var lastSyncedClipText: String = ""

        @Volatile
        var lastSyncedImageRev: String = ""

        private val mainHandler = Handler(Looper.getMainLooper())

        fun writeToPhoneClipboard(appContext: Context, text: String) {
            if (text.isBlank() || text == lastSyncedClipText) return
            lastSyncedClipText = text
            mainHandler.post {
                runCatching {
                    val cm = appContext.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
                    cm?.setPrimaryClip(ClipData.newPlainText("EcoSync", text))
                }
            }
        }

        fun writeImageToPhoneClipboard(appContext: Context, imageRev: String) {
            if (imageRev.isBlank() || imageRev == lastSyncedImageRev) return
            lastSyncedImageRev = imageRev
            CoroutineScope(Dispatchers.IO).launch {
                val file = client.downloadClipboardImage(appContext) ?: return@launch
                val uri = runCatching {
                    FileProvider.getUriForFile(appContext, "${appContext.packageName}.fileprovider", file)
                }.getOrNull() ?: return@launch
                mainHandler.post {
                    runCatching {
                        val cm = appContext.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
                        cm?.setPrimaryClip(ClipData.newUri(appContext.contentResolver, "EcoSync Image", uri))
                    }
                }
            }
        }

        fun pushPhoneClipboardToPc(context: Context, force: Boolean = false): String? {
            if (!initialized) return null
            val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager ?: return null
            val clip = runCatching { cm.primaryClip }.getOrNull() ?: return null
            if (clip.itemCount == 0) return null

            val item = clip.getItemAt(0)
            val uri = item.uri
            if (uri != null) {
                val mime = runCatching { context.contentResolver.getType(uri) }.getOrNull().orEmpty()
                if (mime.startsWith("image/")) {
                    val uriKey = "uri:$uri"
                    if (!force && uriKey == lastSyncedImageRev) return null
                    lastSyncedImageRev = uriKey
                    CoroutineScope(Dispatchers.IO).launch {
                        client.uploadClipboardImage(context.contentResolver, uri)
                    }
                    return "[Фото]"
                }
            }

            val text = runCatching {
                item.coerceToText(context)?.toString()
            }.getOrNull()?.trim().orEmpty()
            if (text.isBlank()) return null
            if (!force && text == lastSyncedClipText) return null
            lastSyncedClipText = text
            client.sendClipboard(text)
            return text
        }

        fun ensureInitialized(appContext: Context) {
            if (initialized) return
            synchronized(this) {
                if (initialized) return
                val bt = AndroidBluetoothController(appContext)
                bt.start()
                btController = bt

                val bgScope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
                client = EcoSyncClient(
                    onRemoteCommand = { kind, action, mac, value ->
                        bgScope.launch {
                            when (kind) {
                                "media" -> AndroidMediaListener.executeCommand(appContext, action, mac, value)
                                "open_url" -> {
                                    if (mac.startsWith("http://") || mac.startsWith("https://") || mac.startsWith("ecosync://")) {
                                        openUrlOrNotify(appContext, mac)
                                    }
                                }
                                "audio" -> {
                                    when (action) {
                                        "connect" -> bt.connect(mac)
                                        "disconnect" -> bt.disconnect(mac)
                                        "release_to_pc" -> {
                                            AndroidMediaListener.executeCommand(appContext, "pause")
                                            delay(150)
                                            bt.disconnect(mac)
                                        }
                                    }
                                }
                            }
                            delay(400)
                            syncLocalStateToPc(appContext)
                        }
                    },
                    onClipboardFromPc = { text, _ ->
                        writeToPhoneClipboard(appContext, text)
                    },
                    onClipboardImageFromPc = { imageRev, _ ->
                        writeImageToPhoneClipboard(appContext, imageRev)
                    },
                )

                // Listen for clipboard changes while app has clipboard access
                mainHandler.post {
                    runCatching {
                        val cm = appContext.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
                        cm?.addPrimaryClipChangedListener {
                            pushPhoneClipboardToPc(appContext, force = false)
                        }
                    }
                }
                initialized = true
            }
        }

        fun syncLocalStateToPc(appContext: Context) {
            if (!initialized) return
            val players = AndroidMediaListener.getActivePlayers(appContext)
            val devices = btController?.listPairedDevices().orEmpty()
            client.publishPhoneState(Build.MODEL ?: "Android", players, devices)
        }

        fun start(context: Context) {
            ensureInitialized(context.applicationContext)
            val intent = Intent(context, EcoSyncService::class.java)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(intent)
            } else {
                context.startService(intent)
            }
        }
    }
}
