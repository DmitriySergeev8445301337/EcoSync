package com.ecosync.app.data

data class DiscoveredHost(
    val deviceId: String,
    val name: String,
    val os: String,
    val ip: String,
    val httpPort: Int,
) {
    val baseUrl: String get() = "http://$ip:$httpPort"
}

data class MediaPlayer(
    val playerId: String,
    val name: String,
    val status: String,
    val title: String,
    val artist: String,
    val lengthMs: Long,
    val positionMs: Long,
    val isBrowser: Boolean,
    val artUrl: String = "",
)

data class MediaState(
    val players: List<MediaPlayer> = emptyList(),
    val systemVolume: Int = 50,
    val muted: Boolean = false,
)

data class AudioDevice(
    val mac: String,
    val name: String,
    val connected: Boolean,
    val battery: Int?,
    val kind: String,
)

data class FileItem(
    val id: String,
    val name: String,
    val size: Long,
    val sender: String,
    val createdAt: Double = 0.0,
)

data class AiMessage(
    val id: String,
    val role: String,
    val text: String,
    val source: String = "",
    val actions: List<String> = emptyList(),
    val timestamp: Double = 0.0,
)

data class AiState(
    val configured: Boolean = false,
    val model: String = "gemini-3.5-flash-lite",
    val messages: List<AiMessage> = emptyList(),
)

data class EcoSyncUiState(
    val connectedHost: DiscoveredHost? = null,
    val isOnline: Boolean = false,
    val discoveredHosts: List<DiscoveredHost> = emptyList(),
    val media: MediaState = MediaState(),
    val audioDevices: List<AudioDevice> = emptyList(),
    val clipboardKind: String = "text",
    val clipboardText: String = "",
    val clipboardImageRev: String = "",
    val clipboardSource: String = "",
    val files: List<FileItem> = emptyList(),
    val ai: AiState = AiState(),
    val statusMessage: String = "",
)
