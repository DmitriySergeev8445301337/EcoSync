package com.ecosync.app.data

import android.content.ComponentName
import android.content.Context
import android.graphics.Bitmap
import android.media.AudioManager
import android.media.MediaMetadata
import android.media.session.MediaController
import android.media.session.MediaSessionManager
import android.media.session.PlaybackState
import android.os.SystemClock
import android.provider.Settings
import android.service.notification.NotificationListenerService
import android.util.Base64
import android.view.KeyEvent
import java.io.ByteArrayOutputStream
import kotlin.math.max

class AndroidMediaListener : NotificationListenerService() {
    override fun onListenerConnected() {
        super.onListenerConnected()
        instance = this
    }

    override fun onListenerDisconnected() {
        super.onListenerDisconnected()
        if (instance === this) instance = null
    }

    companion object {
        @Volatile
        private var instance: AndroidMediaListener? = null

        private val artCache = HashMap<String, String>()

        fun isPermissionGranted(context: Context): Boolean {
            val enabled = Settings.Secure.getString(
                context.contentResolver,
                "enabled_notification_listeners",
            ) ?: return false
            return enabled.contains(context.packageName)
        }

        private fun getControllers(context: Context): List<MediaController> {
            if (!isPermissionGranted(context)) return emptyList()
            val mgr = context.getSystemService(Context.MEDIA_SESSION_SERVICE) as? MediaSessionManager
                ?: return emptyList()
            val comp = ComponentName(context, AndroidMediaListener::class.java)
            return runCatching { mgr.getActiveSessions(comp) }.getOrDefault(emptyList())
        }

        private fun formatAppName(pkg: String): String {
            val low = pkg.lowercase()
            return when {
                "yandex.music" in low || "yandex.auto" in low -> "Яндекс Музыка"
                "youtube.music" in low -> "YouTube Music"
                "youtube" in low -> "YouTube"
                "spotify" in low -> "Spotify"
                "vkontakte" in low || "vk.vkvideo" in low -> "VK Музыка"
                "telegram" in low -> "Telegram"
                "chrome" in low || "firefox" in low || "browser" in low -> "Браузер"
                else -> pkg.substringAfterLast('.').replaceFirstChar { it.uppercase() }
            }
        }

        private fun computeLivePosition(pb: PlaybackState?): Long {
            if (pb == null) return 0L
            val base = pb.position
            if (base < 0) return 0L
            if (pb.state == PlaybackState.STATE_PLAYING && pb.lastPositionUpdateTime > 0) {
                val delta = SystemClock.elapsedRealtime() - pb.lastPositionUpdateTime
                val speed = if (pb.playbackSpeed > 0f) pb.playbackSpeed else 1f
                return max(0L, base + (delta * speed).toLong())
            }
            return base
        }

        private fun extractArt(pkg: String, title: String, artist: String, lengthMs: Long, meta: MediaMetadata?): String {
            if (meta == null) return ""
            // 1. Prefer direct https:// URI if provided by the player
            val uriKeys = arrayOf(
                MediaMetadata.METADATA_KEY_ALBUM_ART_URI,
                MediaMetadata.METADATA_KEY_ART_URI,
                MediaMetadata.METADATA_KEY_DISPLAY_ICON_URI,
            )
            for (key in uriKeys) {
                val u = meta.getString(key)?.trim().orEmpty()
                if (u.startsWith("http://") || u.startsWith("https://")) {
                    return u
                }
            }

            // 2. Otherwise encode in-memory Bitmap as a tiny cached JPEG data URI (~5 KB)
            val cacheKey = "$pkg|$title|$artist|$lengthMs"
            artCache[cacheKey]?.let { return it }

            val bmp = meta.getBitmap(MediaMetadata.METADATA_KEY_ALBUM_ART)
                ?: meta.getBitmap(MediaMetadata.METADATA_KEY_ART)
                ?: meta.getBitmap(MediaMetadata.METADATA_KEY_DISPLAY_ICON)
                ?: return ""

            return runCatching {
                val scaled = Bitmap.createScaledBitmap(bmp, 128, 128, true)
                val out = ByteArrayOutputStream()
                scaled.compress(Bitmap.CompressFormat.JPEG, 75, out)
                val b64 = Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP)
                val dataUri = "data:image/jpeg;base64,$b64"
                if (artCache.size > 20) artCache.clear()
                artCache[cacheKey] = dataUri
                dataUri
            }.getOrDefault("")
        }

        fun getActivePlayers(context: Context): List<MediaPlayer> {
            val controllers = getControllers(context)
            val parsed = controllers.map { ctrl ->
                val meta = ctrl.metadata
                val title = meta?.getString(MediaMetadata.METADATA_KEY_TITLE)
                    ?: meta?.getString(MediaMetadata.METADATA_KEY_DISPLAY_TITLE)
                    ?: meta?.getString(MediaMetadata.METADATA_KEY_DISPLAY_SUBTITLE)
                    ?: "Активный плеер"
                val artist = meta?.getString(MediaMetadata.METADATA_KEY_ARTIST)
                    ?: meta?.getString(MediaMetadata.METADATA_KEY_ALBUM_ARTIST)
                    ?: meta?.getString(MediaMetadata.METADATA_KEY_DISPLAY_DESCRIPTION)
                    ?: ""
                val lengthMs = max(0L, meta?.getLong(MediaMetadata.METADATA_KEY_DURATION) ?: 0L)
                val pb = ctrl.playbackState
                val status = when (pb?.state) {
                    PlaybackState.STATE_PLAYING, PlaybackState.STATE_BUFFERING -> "Playing"
                    PlaybackState.STATE_PAUSED -> "Paused"
                    else -> "Stopped"
                }
                val pkg = ctrl.packageName ?: "android"
                val livePos = computeLivePosition(pb)
                MediaPlayer(
                    playerId = pkg,
                    name = formatAppName(pkg),
                    status = status,
                    title = title,
                    artist = artist,
                    lengthMs = lengthMs,
                    positionMs = if (lengthMs > 0) livePos.coerceAtMost(lengthMs) else livePos,
                    isBrowser = "youtube" in pkg.lowercase() || "browser" in pkg.lowercase() || "chrome" in pkg.lowercase(),
                    artUrl = extractArt(pkg, title, artist, lengthMs, meta),
                )
            }

            if (parsed.isNotEmpty()) {
                return parsed.sortedBy { it.playerId }
            }

            val audioMgr = context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager
            val playing = audioMgr?.isMusicActive == true
            val hint = if (isPermissionGranted(context)) {
                "Запусти Яндекс Музыку или YouTube"
            } else {
                "Управление кнопками (выдай доступ к уведомлениям для названий треков)"
            }
            return listOf(
                MediaPlayer(
                    playerId = "android-system-media",
                    name = "Телефон",
                    status = if (playing) "Playing" else "Paused",
                    title = if (playing) "Воспроизведение на телефоне" else "Плеер телефона",
                    artist = hint,
                    lengthMs = 0L,
                    positionMs = 0L,
                    isBrowser = false,
                )
            )
        }

        fun executeCommand(
            context: Context,
            action: String,
            playerId: String = "",
            value: Double? = null,
        ): Boolean {
            val controllers = getControllers(context)
            val ctrl = if (playerId.isNotBlank()) {
                controllers.firstOrNull { it.packageName == playerId } ?: controllers.firstOrNull()
            } else {
                controllers.firstOrNull()
            }

            if (ctrl != null) {
                val controls = ctrl.transportControls
                val handled = when (action) {
                    "play_pause" -> {
                        if (ctrl.playbackState?.state == PlaybackState.STATE_PLAYING) controls.pause()
                        else controls.play()
                        true
                    }
                    "play" -> {
                        controls.play()
                        true
                    }
                    "pause" -> {
                        controls.pause()
                        true
                    }
                    "next" -> {
                        controls.skipToNext()
                        true
                    }
                    "previous" -> {
                        controls.skipToPrevious()
                        true
                    }
                    "set_position" -> {
                        if (value != null) {
                            controls.seekTo(max(0L, value.toLong()))
                            true
                        } else false
                    }
                    "seek_relative" -> {
                        if (value != null) {
                            val cur = computeLivePosition(ctrl.playbackState)
                            controls.seekTo(max(0L, cur + (value * 1000.0).toLong()))
                            true
                        } else false
                    }
                    else -> false
                }
                if (handled) return true
            }

            val audioMgr = context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager ?: return false
            val keyCode = when (action) {
                "play_pause" -> KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE
                "play" -> KeyEvent.KEYCODE_MEDIA_PLAY
                "pause" -> KeyEvent.KEYCODE_MEDIA_PAUSE
                "next" -> KeyEvent.KEYCODE_MEDIA_NEXT
                "previous" -> KeyEvent.KEYCODE_MEDIA_PREVIOUS
                else -> return false
            }
            val now = SystemClock.uptimeMillis()
            audioMgr.dispatchMediaKeyEvent(KeyEvent(now, now, KeyEvent.ACTION_DOWN, keyCode, 0))
            audioMgr.dispatchMediaKeyEvent(KeyEvent(now, now, KeyEvent.ACTION_UP, keyCode, 0))
            return true
        }
    }
}
