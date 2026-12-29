package com.ecosync.app.data

import android.content.ContentResolver
import android.content.ContentValues
import android.content.Context
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.BufferedSink
import org.json.JSONArray
import org.json.JSONObject
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

class EcoSyncClient(
    private val onRemoteCommand: (kind: String, action: String, mac: String, value: Double?) -> Unit = { _, _, _, _ -> },
    private val onClipboardFromPc: (text: String, source: String) -> Unit = { _, _ -> },
    private val onClipboardImageFromPc: (imageRev: String, source: String) -> Unit = { _, _ -> },
) {
    private val http = OkHttpClient.Builder()
        .pingInterval(15, TimeUnit.SECONDS)
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()

    private val _state = MutableStateFlow(EcoSyncUiState())
    val state: StateFlow<EcoSyncUiState> = _state.asStateFlow()

    private var webSocket: WebSocket? = null
    private var token: String = ""
    private var lastConnectAttemptMs: Long = 0L

    @Volatile
    var isConnecting: Boolean = false
        private set

    fun onHostDiscovered(host: DiscoveredHost) {
        _state.update { current ->
            val updated = (current.discoveredHosts.filterNot { it.ip == host.ip } + host)
                .sortedBy { it.name.lowercase() }
            current.copy(discoveredHosts = updated)
        }
        // Auto-connect if we are offline and not already connecting
        val now = System.currentTimeMillis()
        if (!_state.value.isOnline && !isConnecting && (now - lastConnectAttemptMs) > 3000L) {
            connect(host)
        }
    }

    fun connect(host: DiscoveredHost, authToken: String = "") {
        lastConnectAttemptMs = System.currentTimeMillis()
        isConnecting = true
        val oldWs = webSocket
        webSocket = null
        oldWs?.cancel()
        token = authToken
        _state.update { it.copy(connectedHost = host, isOnline = false, statusMessage = "Подключение к ${host.ip}...") }

        val query = if (token.isNotBlank()) "?token=${URLEncoder.encode(token, "UTF-8")}" else ""
        val request = Request.Builder()
            .url("ws://${host.ip}:${host.httpPort}/ws$query")
            .build()

        val newWs = http.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(ws: WebSocket, response: Response) {
                if (ws !== webSocket) return
                isConnecting = false
                _state.update { it.copy(isOnline = true, statusMessage = "Подключено к ${host.name}") }
            }

            override fun onMessage(ws: WebSocket, text: String) {
                if (ws !== webSocket) return
                handleWsMessage(text)
            }

            override fun onClosing(ws: WebSocket, code: Int, reason: String) {
                if (ws !== webSocket) return
                isConnecting = false
                _state.update { it.copy(isOnline = false) }
            }

            override fun onClosed(ws: WebSocket, code: Int, reason: String) {
                if (ws !== webSocket) return
                isConnecting = false
                _state.update { it.copy(isOnline = false) }
            }

            override fun onFailure(ws: WebSocket, t: Throwable, response: Response?) {
                if (ws !== webSocket) return
                isConnecting = false
                _state.update {
                    it.copy(isOnline = false, statusMessage = "Нет связи с ${host.ip}: ${t.localizedMessage ?: "ошибка"}")
                }
            }
        })
        webSocket = newWs
    }

    fun disconnect() {
        webSocket?.close(1000, "Client closed")
        webSocket = null
        _state.update { it.copy(isOnline = false) }
    }

    private fun handleWsMessage(raw: String) {
        val msg = runCatching { JSONObject(raw) }.getOrNull() ?: return
        val type = msg.optString("type")
        val payload = msg.optJSONObject("payload") ?: JSONObject()

        when (type) {
            "hello" -> {
                val clip = payload.optJSONObject("clipboard")
                val clipKind = clip?.optString("kind", "text").orEmpty()
                val clipText = clip?.optString("text", "").orEmpty()
                val clipSource = clip?.optString("source_name", "").orEmpty()
                val clipImgRev = clip?.optString("image_rev", "").orEmpty()
                _state.update { cur ->
                    cur.copy(
                        media = parseMedia(payload.optJSONObject("media")),
                        audioDevices = parseAudio(payload.optJSONObject("audio")),
                        files = parseFiles(payload.optJSONArray("files")),
                        clipboardKind = clipKind.ifBlank { cur.clipboardKind },
                        clipboardText = if (clipKind == "image") cur.clipboardText else clipText.ifBlank { cur.clipboardText },
                        clipboardImageRev = if (clipKind == "image") clipImgRev else "",
                        clipboardSource = clipSource.ifBlank { cur.clipboardSource },
                        ai = parseAi(payload.optJSONObject("ai")),
                    )
                }
                if (!clipSource.equals("Android", ignoreCase = true)) {
                    if (clipKind == "image" && clipImgRev.isNotBlank()) {
                        onClipboardImageFromPc(clipImgRev, clipSource)
                    } else if (clipText.isNotBlank()) {
                        onClipboardFromPc(clipText, clipSource)
                    }
                }
            }
            "media.state" -> _state.update { it.copy(media = parseMedia(payload)) }
            "audio.state" -> _state.update { it.copy(audioDevices = parseAudio(payload)) }
            "ai.state" -> _state.update { it.copy(ai = parseAi(payload)) }
            "clipboard.update" -> {
                val kind = payload.optString("kind", "text")
                val text = payload.optString("text", "")
                val source = payload.optString("source_name", "")
                val imgRev = payload.optString("image_rev", "")
                _state.update { cur ->
                    cur.copy(
                        clipboardKind = kind,
                        clipboardText = if (kind == "image") cur.clipboardText else text,
                        clipboardImageRev = if (kind == "image") imgRev else "",
                        clipboardSource = source,
                    )
                }
                if (!source.equals("Android", ignoreCase = true)) {
                    if (kind == "image" && imgRev.isNotBlank()) {
                        onClipboardImageFromPc(imgRev, source)
                    } else if (text.isNotBlank()) {
                        onClipboardFromPc(text, source)
                    }
                }
            }
            "file.added" -> {
                val item = parseFileItem(payload)
                _state.update { cur ->
                    cur.copy(files = listOf(item) + cur.files.filterNot { it.id == item.id })
                }
            }
            "file.deleted" -> {
                val id = payload.optString("id")
                _state.update { cur -> cur.copy(files = cur.files.filterNot { it.id == id }) }
            }
            "remote.command" -> {
                val kind = payload.optString("kind")
                val action = payload.optString("action")
                val mac = payload.optString("mac")
                val value = if (payload.has("value") && !payload.isNull("value")) payload.optDouble("value") else null
                onRemoteCommand(kind, action, mac, value)
            }
        }
    }

    fun publishPhoneState(
        phoneName: String,
        players: List<MediaPlayer>,
        audioDevices: List<AudioDevice>,
    ) {
        if (!_state.value.isOnline) return
        val playersArr = JSONArray().apply {
            players.forEach { p ->
                put(
                    JSONObject().apply {
                        put("player_id", p.playerId)
                        put("name", p.name)
                        put("status", p.status)
                        put("title", p.title)
                        put("artist", p.artist)
                        put("length_ms", p.lengthMs)
                        put("position_ms", p.positionMs)
                        if (p.artUrl.isNotBlank()) put("art_url", p.artUrl)
                    }
                )
            }
        }
        val audioArr = JSONArray().apply {
            audioDevices.forEach { d ->
                put(
                    JSONObject().apply {
                        put("mac", d.mac)
                        put("name", d.name)
                        put("connected", d.connected)
                        if (d.battery != null) put("battery", d.battery)
                        put("kind", d.kind)
                    }
                )
            }
        }
        val payload = JSONObject().apply {
            put("device_id", "android-$phoneName")
            put("name", phoneName)
            put("players", playersArr)
            put("audio_devices", audioArr)
        }
        sendWs("remote.register", payload)
    }

    fun getFileDownloadUrl(fileId: String): String? {
        val host = _state.value.connectedHost ?: return null
        val q = if (token.isNotBlank()) "?token=${URLEncoder.encode(token, "UTF-8")}" else ""
        return "${host.baseUrl}/api/files/$fileId/download$q"
    }

    /** Direct OkHttp streaming download into Android's public Downloads folder (works reliably over HTTP LAN on Android 10-16). */
    suspend fun downloadFileToDownloads(context: Context, file: FileItem): Result<String> = withContext(Dispatchers.IO) {
        val url = getFileDownloadUrl(file.id) ?: return@withContext Result.failure(Exception("ПК не подключён"))
        val reqBuilder = Request.Builder().url(url).get()
        if (token.isNotBlank()) reqBuilder.header("X-EcoSync-Token", token)

        runCatching {
            http.newCall(reqBuilder.build()).execute().use { resp ->
                if (!resp.isSuccessful) error("HTTP ${resp.code}")
                val input = resp.body?.byteStream() ?: error("Пустой ответ")

                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    val values = ContentValues().apply {
                        put(MediaStore.Downloads.DISPLAY_NAME, file.name)
                        put(MediaStore.Downloads.MIME_TYPE, "application/octet-stream")
                        put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS)
                        put(MediaStore.Downloads.IS_PENDING, 1)
                    }
                    val resolver = context.contentResolver
                    val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                        ?: error("Не удалось создать файл в Загрузках")
                    try {
                        resolver.openOutputStream(uri)?.use { out ->
                            input.copyTo(out, bufferSize = 64 * 1024)
                        } ?: error("Не удалось открыть поток записи")
                        values.clear()
                        values.put(MediaStore.Downloads.IS_PENDING, 0)
                        resolver.update(uri, values, null, null)
                    } catch (e: Exception) {
                        resolver.delete(uri, null, null)
                        throw e
                    }
                } else {
                    val dir = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS)
                    dir.mkdirs()
                    java.io.File(dir, file.name).outputStream().use { out ->
                        input.copyTo(out, bufferSize = 64 * 1024)
                    }
                }
                file.name
            }
        }
    }

    suspend fun requestUnifiedHandoffToPc(
        playerName: String = "",
        title: String = "",
        artist: String = "",
        positionMs: Long = 0L,
        mac: String = "",
        url: String = "",
    ): String = withContext(Dispatchers.IO) {
        val host = _state.value.connectedHost ?: return@withContext "ПК не подключён"
        val json = JSONObject().apply {
            put("target", "pc")
            if (playerName.isNotBlank()) put("player_name", playerName)
            if (title.isNotBlank()) put("title", title)
            if (artist.isNotBlank()) put("artist", artist)
            if (positionMs > 0L) put("position_ms", positionMs)
            if (mac.isNotBlank()) put("mac", mac)
            if (url.isNotBlank()) put("url", url)
        }
        val reqBuilder = Request.Builder()
            .url("${host.baseUrl}/api/handoff")
            .post(json.toString().toRequestBody("application/json".toMediaType()))
        if (token.isNotBlank()) reqBuilder.header("X-EcoSync-Token", token)
        runCatching {
            http.newCall(reqBuilder.build()).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                runCatching { JSONObject(text).optString("message") }.getOrNull()
                    ?.takeIf { it.isNotBlank() }
                    ?: if (resp.isSuccessful) "Переведено на ПК" else "Ошибка перевода"
            }
        }.getOrDefault("Нет связи с ПК")
    }

    suspend fun requestUnifiedHandoffToPhone(): String = withContext(Dispatchers.IO) {
        val host = _state.value.connectedHost ?: return@withContext "ПК не подключён"
        val json = JSONObject().apply { put("target", "phone") }
        val reqBuilder = Request.Builder()
            .url("${host.baseUrl}/api/handoff")
            .post(json.toString().toRequestBody("application/json".toMediaType()))
        if (token.isNotBlank()) reqBuilder.header("X-EcoSync-Token", token)
        runCatching {
            http.newCall(reqBuilder.build()).execute().use { resp ->
                val text = resp.body?.string().orEmpty()
                runCatching { JSONObject(text).optString("message") }.getOrNull()
                    ?.takeIf { it.isNotBlank() }
                    ?: if (resp.isSuccessful) "Переведено на телефон" else "Ошибка перевода"
            }
        }.getOrDefault("Нет связи с ПК")
    }

    suspend fun requestAudioTransfer(direction: String, mac: String): Boolean = withContext(Dispatchers.IO) {
        val host = _state.value.connectedHost ?: return@withContext false
        val json = JSONObject().apply {
            put("direction", direction)
            put("mac", mac)
        }
        val reqBuilder = Request.Builder()
            .url("${host.baseUrl}/api/audio/transfer")
            .post(json.toString().toRequestBody("application/json".toMediaType()))
        if (token.isNotBlank()) reqBuilder.header("X-EcoSync-Token", token)
        runCatching {
            http.newCall(reqBuilder.build()).execute().use { it.isSuccessful }
        }.getOrDefault(false)
    }

    fun sendMediaCommand(action: String, playerId: String = "", value: Double? = null) {
        val payload = JSONObject().apply {
            put("action", action)
            put("player_id", playerId)
            if (value != null) put("value", value)
        }
        sendWs("media.command", payload)
    }

    fun sendAudioCommand(action: String, mac: String) {
        val payload = JSONObject().apply {
            put("action", action)
            put("mac", mac)
        }
        sendWs("audio.command", payload)
    }

    fun sendClipboard(text: String) {
        val payload = JSONObject().apply {
            put("text", text)
            put("source_name", "Android")
        }
        val sent = webSocket?.send(
            JSONObject().apply {
                put("type", "clipboard.update")
                put("payload", payload)
            }.toString()
        ) ?: false
        if (!sent) {
            // Fallback to HTTP POST if WebSocket is momentarily reconnecting
            kotlinx.coroutines.CoroutineScope(Dispatchers.IO).launch {
                postClipboardHttp(text)
            }
        }
    }

    private fun sendWs(type: String, payload: JSONObject) {
        val envelope = JSONObject().apply {
            put("type", type)
            put("payload", payload)
        }
        webSocket?.send(envelope.toString())
    }

    suspend fun uploadFile(
        resolver: ContentResolver,
        uri: Uri,
        fileName: String,
    ): Boolean = withContext(Dispatchers.IO) {
        val host = _state.value.connectedHost ?: return@withContext false
        val encodedName = URLEncoder.encode(fileName, "UTF-8")
        val url = "${host.baseUrl}/api/files/upload?filename=$encodedName&sender=Android"

        val body = object : RequestBody() {
            override fun contentType() = "application/octet-stream".toMediaType()
            override fun writeTo(sink: BufferedSink) {
                resolver.openInputStream(uri)?.use { input ->
                    val buffer = ByteArray(64 * 1024)
                    while (true) {
                        val read = input.read(buffer)
                        if (read == -1) break
                        sink.write(buffer, 0, read)
                    }
                }
            }
        }

        val reqBuilder = Request.Builder().url(url).post(body)
        if (token.isNotBlank()) reqBuilder.header("X-EcoSync-Token", token)

        runCatching {
            http.newCall(reqBuilder.build()).execute().use { resp ->
                resp.isSuccessful
            }
        }.getOrDefault(false)
    }

    suspend fun downloadFileToCache(context: Context, file: FileItem): java.io.File? = withContext(Dispatchers.IO) {
        val url = getFileDownloadUrl(file.id) ?: return@withContext null
        val reqBuilder = Request.Builder().url(url).get()
        if (token.isNotBlank()) reqBuilder.header("X-EcoSync-Token", token)
        runCatching {
            http.newCall(reqBuilder.build()).execute().use { resp ->
                if (!resp.isSuccessful) return@use null
                val input = resp.body?.byteStream() ?: return@use null
                val dir = java.io.File(context.cacheDir, "clipboard").apply { mkdirs() }
                val safeName = file.name.replace(Regex("[^a-zA-Z0-9._\\-а-яА-ЯёЁ ]"), "_").ifBlank { "ecosync_file" }
                val outFile = java.io.File(dir, safeName)
                outFile.outputStream().use { out -> input.copyTo(out, bufferSize = 64 * 1024) }
                outFile
            }
        }.getOrNull()
    }

    suspend fun saveClipboardImageToDownloads(context: Context): Result<String> = withContext(Dispatchers.IO) {
        val cached = downloadClipboardImage(context) ?: return@withContext Result.failure(Exception("Нет изображения в буфере"))
        val fileName = "EcoSync_${System.currentTimeMillis() / 1000}.png"
        runCatching {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                val values = ContentValues().apply {
                    put(MediaStore.Downloads.DISPLAY_NAME, fileName)
                    put(MediaStore.Downloads.MIME_TYPE, "image/png")
                    put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS)
                    put(MediaStore.Downloads.IS_PENDING, 1)
                }
                val resolver = context.contentResolver
                val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
                    ?: error("Не удалось создать файл")
                try {
                    resolver.openOutputStream(uri)?.use { out -> cached.inputStream().use { it.copyTo(out) } }
                        ?: error("Не удалось записать файл")
                    values.clear()
                    values.put(MediaStore.Downloads.IS_PENDING, 0)
                    resolver.update(uri, values, null, null)
                } catch (e: Exception) {
                    resolver.delete(uri, null, null)
                    throw e
                }
            } else {
                val dir = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS)
                dir.mkdirs()
                cached.copyTo(java.io.File(dir, fileName), overwrite = true)
            }
            fileName
        }
    }

    suspend fun downloadClipboardImage(context: Context): java.io.File? = withContext(Dispatchers.IO) {
        val host = _state.value.connectedHost ?: return@withContext null
        val reqBuilder = Request.Builder().url("${host.baseUrl}/api/clipboard/image").get()
        if (token.isNotBlank()) reqBuilder.header("X-EcoSync-Token", token)
        runCatching {
            http.newCall(reqBuilder.build()).execute().use { resp ->
                if (!resp.isSuccessful) return@use null
                val bytes = resp.body?.bytes() ?: return@use null
                val dir = java.io.File(context.cacheDir, "clipboard").apply { mkdirs() }
                val outFile = java.io.File(dir, "ecosync_clip.png")
                outFile.writeBytes(bytes)
                outFile
            }
        }.getOrNull()
    }

    suspend fun uploadClipboardImage(
        resolver: ContentResolver,
        uri: Uri,
    ): Boolean = withContext(Dispatchers.IO) {
        val host = _state.value.connectedHost ?: return@withContext false
        val mime = resolver.getType(uri) ?: "image/png"
        val body = object : RequestBody() {
            override fun contentType() = mime.toMediaType()
            override fun writeTo(sink: BufferedSink) {
                resolver.openInputStream(uri)?.use { input ->
                    val buffer = ByteArray(64 * 1024)
                    while (true) {
                        val read = input.read(buffer)
                        if (read == -1) break
                        sink.write(buffer, 0, read)
                    }
                }
            }
        }
        val reqBuilder = Request.Builder()
            .url("${host.baseUrl}/api/clipboard/image?sender=Android")
            .post(body)
        if (token.isNotBlank()) reqBuilder.header("X-EcoSync-Token", token)
        runCatching {
            http.newCall(reqBuilder.build()).execute().use { it.isSuccessful }
        }.getOrDefault(false)
    }

    suspend fun sendAiChat(text: String): String = withContext(Dispatchers.IO) {
        val host = _state.value.connectedHost ?: return@withContext "ПК не подключён"
        val json = JSONObject().apply {
            put("text", text)
            put("source", "Android")
        }
        val reqBuilder = Request.Builder()
            .url("${host.baseUrl}/api/ai/chat")
            .post(json.toString().toRequestBody("application/json".toMediaType()))
        if (token.isNotBlank()) reqBuilder.header("X-EcoSync-Token", token)
        runCatching {
            http.newCall(reqBuilder.build()).execute().use { resp ->
                val raw = resp.body?.string().orEmpty()
                val obj = runCatching { JSONObject(raw) }.getOrNull()
                if (obj != null) {
                    obj.optJSONObject("state")?.let { st -> _state.update { it.copy(ai = parseAi(st)) } }
                    obj.optString("reply").ifBlank { if (resp.isSuccessful) "Готово" else "Ошибка ИИ" }
                } else {
                    if (resp.isSuccessful) "Готово" else "Ошибка HTTP ${resp.code}"
                }
            }
        }.getOrDefault("Нет связи с ПК")
    }

    suspend fun saveAiConfig(apiKey: String, model: String = "gemini-3.5-flash-lite"): Boolean = withContext(Dispatchers.IO) {
        val host = _state.value.connectedHost ?: return@withContext false
        val json = JSONObject().apply {
            put("api_key", apiKey)
            put("model", model)
        }
        val reqBuilder = Request.Builder()
            .url("${host.baseUrl}/api/ai/config")
            .post(json.toString().toRequestBody("application/json".toMediaType()))
        if (token.isNotBlank()) reqBuilder.header("X-EcoSync-Token", token)
        runCatching {
            http.newCall(reqBuilder.build()).execute().use { resp ->
                if (!resp.isSuccessful) return@use false
                val raw = resp.body?.string().orEmpty()
                runCatching { JSONObject(raw) }.getOrNull()?.let { st ->
                    _state.update { it.copy(ai = parseAi(st)) }
                }
                true
            }
        }.getOrDefault(false)
    }

    suspend fun clearAiChat(): Boolean = withContext(Dispatchers.IO) {
        val host = _state.value.connectedHost ?: return@withContext false
        val reqBuilder = Request.Builder()
            .url("${host.baseUrl}/api/ai/clear")
            .post("{}".toRequestBody("application/json".toMediaType()))
        if (token.isNotBlank()) reqBuilder.header("X-EcoSync-Token", token)
        runCatching {
            http.newCall(reqBuilder.build()).execute().use { resp ->
                if (!resp.isSuccessful) return@use false
                val raw = resp.body?.string().orEmpty()
                runCatching { JSONObject(raw) }.getOrNull()?.let { st ->
                    _state.update { it.copy(ai = parseAi(st)) }
                }
                true
            }
        }.getOrDefault(false)
    }

    suspend fun postClipboardHttp(text: String): Boolean = withContext(Dispatchers.IO) {
        val host = _state.value.connectedHost ?: return@withContext false
        val json = JSONObject().apply {
            put("text", text)
            put("source_name", "Android")
        }
        val reqBuilder = Request.Builder()
            .url("${host.baseUrl}/api/clipboard")
            .post(json.toString().toRequestBody("application/json".toMediaType()))
        if (token.isNotBlank()) reqBuilder.header("X-EcoSync-Token", token)
        runCatching {
            http.newCall(reqBuilder.build()).execute().use { it.isSuccessful }
        }.getOrDefault(false)
    }

    private fun parseMedia(obj: JSONObject?): MediaState {
        if (obj == null) return MediaState()
        val arr = obj.optJSONArray("players") ?: JSONArray()
        val list = buildList {
            for (i in 0 until arr.length()) {
                val p = arr.getJSONObject(i)
                add(
                    MediaPlayer(
                        playerId = p.optString("player_id"),
                        name = p.optString("name", "Player"),
                        status = p.optString("status", "Stopped"),
                        title = p.optString("title", "Без названия"),
                        artist = p.optString("artist", ""),
                        lengthMs = p.optLong("length_ms", 0L),
                        positionMs = p.optLong("position_ms", 0L),
                        isBrowser = p.optBoolean("is_browser", false),
                    )
                )
            }
        }
        return MediaState(
            players = list,
            systemVolume = obj.optInt("system_volume", 50),
            muted = obj.optBoolean("muted", false),
        )
    }

    private fun parseAudio(obj: JSONObject?): List<AudioDevice> {
        if (obj == null) return emptyList()
        val arr = obj.optJSONArray("devices") ?: JSONArray()
        return buildList {
            for (i in 0 until arr.length()) {
                val d = arr.getJSONObject(i)
                add(
                    AudioDevice(
                        mac = d.optString("mac"),
                        name = d.optString("name"),
                        connected = d.optBoolean("connected", false),
                        battery = if (d.isNull("battery")) null else d.optInt("battery"),
                        kind = d.optString("kind", "generic"),
                    )
                )
            }
        }
    }

    private fun parseFiles(arr: JSONArray?): List<FileItem> {
        if (arr == null) return emptyList()
        return buildList {
            for (i in 0 until arr.length()) {
                add(parseFileItem(arr.getJSONObject(i)))
            }
        }
    }

    private fun parseAi(obj: JSONObject?): AiState {
        if (obj == null) return AiState()
        val arr = obj.optJSONArray("messages") ?: JSONArray()
        val msgs = buildList {
            for (i in 0 until arr.length()) {
                val m = arr.getJSONObject(i)
                val actArr = m.optJSONArray("actions") ?: JSONArray()
                val acts = buildList {
                    for (j in 0 until actArr.length()) {
                        add(actArr.optString(j))
                    }
                }
                add(
                    AiMessage(
                        id = m.optString("id"),
                        role = m.optString("role", "assistant"),
                        text = m.optString("text", ""),
                        source = m.optString("source", ""),
                        actions = acts,
                        timestamp = m.optDouble("timestamp", 0.0),
                    )
                )
            }
        }
        return AiState(
            configured = obj.optBoolean("configured", false),
            model = obj.optString("model", "gemini-3.5-flash-lite"),
            messages = msgs,
        )
    }

    private fun parseFileItem(obj: JSONObject) = FileItem(
        id = obj.optString("id"),
        name = obj.optString("name"),
        size = obj.optLong("size", 0L),
        sender = obj.optString("sender", ""),
        createdAt = obj.optDouble("created_at", 0.0),
    )
}
