package com.ecosync.app

import android.Manifest
import android.app.DownloadManager
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.provider.OpenableColumns
import android.provider.Settings
import android.speech.RecognizerIntent
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import android.graphics.BitmapFactory
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.FileProvider
import com.ecosync.app.data.*
import com.ecosync.app.ui.*
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlin.math.roundToInt

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        EcoSyncService.start(this)

        // Handle "Share -> EcoSync" (links to PC OR photos straight to PC Ctrl+V clipboard!)
        if (intent?.action == Intent.ACTION_SEND) {
            val mime = intent.type.orEmpty()
            if (mime.startsWith("image/")) {
                @Suppress("DEPRECATION")
                val imgUri = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)
                } else {
                    intent.getParcelableExtra(Intent.EXTRA_STREAM)
                }
                if (imgUri != null) {
                    kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.Dispatchers.IO).launch {
                        delay(350)
                        EcoSyncService.client.uploadClipboardImage(contentResolver, imgUri)
                    }
                    Toast.makeText(this, "Фото отправлено в буфер ПК (Ctrl+V)", Toast.LENGTH_SHORT).show()
                }
            } else if (mime == "text/plain") {
                val sharedText = intent.getStringExtra(Intent.EXTRA_TEXT).orEmpty()
                val urlMatch = Regex("https?://\\S+").find(sharedText)?.value.orEmpty()
                if (urlMatch.isNotBlank()) {
                    val activeBt = EcoSyncService.btController?.listPairedDevices()?.firstOrNull { it.connected }
                    kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.Dispatchers.IO).launch {
                        delay(400)
                        EcoSyncService.client.requestUnifiedHandoffToPc(
                            url = urlMatch,
                            mac = activeBt?.mac.orEmpty(),
                        )
                    }
                    Toast.makeText(this, "Открываю ссылку на ПК...", Toast.LENGTH_SHORT).show()
                }
            }
        }

        setContent {
            EcoSyncTheme {
                EcoSyncScreen(
                    client = EcoSyncService.client,
                    btController = EcoSyncService.btController!!,
                    discovery = EcoSyncService.discovery,
                )
            }
        }
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) {
            // Wait 250ms after window focus so Android 15/16 unlocks ClipboardManager reliably
            android.os.Handler(android.os.Looper.getMainLooper()).postDelayed({
                val sent = EcoSyncService.pushPhoneClipboardToPc(this, force = false)
                if (sent != null) {
                    Toast.makeText(this, "Буфер отправлен на ПК", Toast.LENGTH_SHORT).show()
                }
            }, 250L)
        }
    }
}

private val PillShape = RoundedCornerShape(999.dp)
private val CompactBtnPadding = PaddingValues(horizontal = 10.dp, vertical = 8.dp)

@Composable
private fun EcoSyncScreen(
    client: EcoSyncClient,
    btController: AndroidBluetoothController,
    discovery: DiscoveryClient,
) {
    val state by client.state.collectAsState()
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val prefs = remember { context.getSharedPreferences("ecosync_prefs", Context.MODE_PRIVATE) }

    var selectedTab by remember { mutableIntStateOf(0) }
    var manualIp by remember { mutableStateOf(prefs.getString("last_ip", "192.168.1.") ?: "192.168.1.") }
    var isScanning by remember { mutableStateOf(false) }
    var clipDraft by remember { mutableStateOf("") }
    var clipImageBitmap by remember { mutableStateOf<ImageBitmap?>(null) }
    var aiDraft by remember { mutableStateOf("") }
    var aiBusy by remember { mutableStateOf(false) }
    var aiLiveDialogue by remember { mutableStateOf(false) }
    var aiTtsEnabled by remember { mutableStateOf(prefs.getBoolean("ai_tts", true)) }
    var lastSpokenAiId by remember { mutableStateOf("") }
    var speakingMsgId by remember { mutableStateOf("") }
    var speakingCharEnd by remember { mutableIntStateOf(0) }
    var phoneBtDevices by remember { mutableStateOf<List<AudioDevice>>(emptyList()) }
    var phonePlayers by remember { mutableStateOf<List<MediaPlayer>>(emptyList()) }

    val liveDialogueRef = rememberUpdatedState(aiLiveDialogue)
    var relaunchVoiceCallback by remember { mutableStateOf<(() -> Unit)?>(null) }

    val tts = remember {
        var engine: TextToSpeech? = null
        engine = TextToSpeech(context) { status ->
            if (status == TextToSpeech.SUCCESS) {
                engine?.language = java.util.Locale("ru", "RU")
                engine?.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
                    override fun onStart(utteranceId: String?) {
                        val mid = utteranceId?.removePrefix("live_msg:")?.removePrefix("msg:") ?: ""
                        android.os.Handler(android.os.Looper.getMainLooper()).post {
                            speakingMsgId = mid
                            speakingCharEnd = 0
                        }
                    }
                    override fun onRangeStart(utteranceId: String?, start: Int, end: Int, frame: Int) {
                        android.os.Handler(android.os.Looper.getMainLooper()).post {
                            speakingCharEnd = end
                        }
                    }
                    override fun onError(utteranceId: String?) {
                        android.os.Handler(android.os.Looper.getMainLooper()).post {
                            speakingMsgId = ""
                            speakingCharEnd = 0
                        }
                    }
                    override fun onDone(utteranceId: String?) {
                        android.os.Handler(android.os.Looper.getMainLooper()).post {
                            speakingMsgId = ""
                            speakingCharEnd = 0
                        }
                        if (utteranceId?.startsWith("live_msg:") == true && liveDialogueRef.value) {
                            android.os.Handler(android.os.Looper.getMainLooper()).postDelayed({
                                if (liveDialogueRef.value) relaunchVoiceCallback?.invoke()
                            }, 350L)
                        }
                    }
                })
            }
        }
        engine
    }
    DisposableEffect(Unit) {
        onDispose {
            tts?.stop()
            tts?.shutdown()
        }
    }

    LaunchedEffect(state.ai.messages, aiTtsEnabled) {
        if (!aiTtsEnabled) return@LaunchedEffect
        val last = state.ai.messages.lastOrNull() ?: return@LaunchedEffect
        if (last.role == "assistant" && last.id != lastSpokenAiId && last.text.isNotBlank() && !last.text.startsWith("Ошибка:")) {
            lastSpokenAiId = last.id
            val clean = last.text.replace(Regex("[`*_#>]"), "")
            tts?.speak(clean, TextToSpeech.QUEUE_FLUSH, null, "msg:${last.id}")
        }
    }

    val permissionLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) {
        btController.start()
        phoneBtDevices = btController.listPairedDevices()
    }

    LaunchedEffect(Unit) {
        val perms = buildList {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) add(Manifest.permission.BLUETOOTH_CONNECT)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) add(Manifest.permission.POST_NOTIFICATIONS)
        }
        if (perms.isNotEmpty()) permissionLauncher.launch(perms.toTypedArray())

        while (true) {
            phoneBtDevices = btController.listPairedDevices()
            phonePlayers = AndroidMediaListener.getActivePlayers(context)
            delay(2000)
        }
    }

    LaunchedEffect(state.clipboardText) {
        if (state.clipboardText.isNotBlank()) clipDraft = state.clipboardText
    }

    LaunchedEffect(state.clipboardKind, state.clipboardImageRev, state.isOnline) {
        if (state.clipboardKind == "image" && state.clipboardImageRev.isNotBlank() && state.isOnline) {
            val f = client.downloadClipboardImage(context)
            clipImageBitmap = if (f != null) {
                runCatching { BitmapFactory.decodeFile(f.absolutePath)?.asImageBitmap() }.getOrNull()
            } else null
        } else if (state.clipboardKind != "image") {
            clipImageBitmap = null
        }
    }

    val imagePicker = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri: Uri? ->
        if (uri != null) {
            scope.launch {
                val ok = client.uploadClipboardImage(context.contentResolver, uri)
                Toast.makeText(
                    context,
                    if (ok) "Фото отправлено в буфер ПК (Ctrl+V)" else "Ошибка отправки фото",
                    Toast.LENGTH_SHORT,
                ).show()
            }
        }
    }

    val voiceLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        val spoken = result.data
            ?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)
            ?.firstOrNull()
            ?.trim()
            .orEmpty()
        if (spoken.isNotBlank()) {
            scope.launch {
                aiBusy = true
                val reply = client.sendAiChat(spoken)
                aiBusy = false
                if (aiLiveDialogue && reply.isNotBlank() && !reply.startsWith("Ошибка:")) {
                    val clean = reply.replace(Regex("[`*_#>]"), "")
                    val mid = state.ai.messages.lastOrNull()?.id ?: "${System.currentTimeMillis()}"
                    lastSpokenAiId = mid
                    tts?.speak(clean, TextToSpeech.QUEUE_FLUSH, null, "live_msg:$mid")
                } else if (reply.isNotBlank()) {
                    Toast.makeText(context, reply.take(90), Toast.LENGTH_SHORT).show()
                }
            }
        } else if (aiLiveDialogue) {
            aiLiveDialogue = false
        }
    }

    val startVoiceInput = {
        val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, "ru-RU")
            putExtra(RecognizerIntent.EXTRA_PROMPT, if (aiLiveDialogue) "Диалог с Gemini..." else "Скажи команду для EcoSync...")
        }
        runCatching { voiceLauncher.launch(intent) }.onFailure {
            aiLiveDialogue = false
            Toast.makeText(context, "Голосовой ввод недоступен на устройстве", Toast.LENGTH_SHORT).show()
        }
        Unit
    }
    LaunchedEffect(Unit) { relaunchVoiceCallback = startVoiceInput }

    val filePicker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri: Uri? ->
        if (uri != null) {
            val name = queryFileName(context, uri)
            scope.launch {
                val ok = client.uploadFile(context.contentResolver, uri, name)
                Toast.makeText(
                    context,
                    if (ok) "Отправлено на ПК: $name" else "Ошибка отправки файла",
                    Toast.LENGTH_SHORT,
                ).show()
            }
        }
    }

    Scaffold(
        containerColor = EcoBlack,
        topBar = {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(EcoBlack)
                    .statusBarsPadding()
                    .padding(horizontal = 16.dp, vertical = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                    modifier = Modifier.weight(1f),
                ) {
                    Box(
                        modifier = Modifier
                            .size(34.dp)
                            .clip(RoundedCornerShape(11.dp))
                            .background(AuroraBrush),
                        contentAlignment = Alignment.Center,
                    ) {
                        Text("E", color = EcoDarkInk, fontWeight = FontWeight.Black, fontSize = 16.sp)
                    }
                    Column(modifier = Modifier.weight(1f)) {
                        Text("EcoSync", color = EcoWhite, fontSize = 17.sp, fontWeight = FontWeight.ExtraBold, maxLines = 1)
                        Text(
                            text = if (state.isOnline) {
                                state.connectedHost?.let { "${it.name} · ${it.ip}" } ?: "Подключено"
                            } else {
                                state.statusMessage.ifBlank { "Поиск Linux Mint..." }
                            },
                            color = if (state.isOnline) EcoMuted else EcoOrange,
                            fontSize = 11.sp,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
                Spacer(Modifier.width(8.dp))
                EcoPillBadge(
                    text = if (state.isOnline) "● Онлайн" else "● Офлайн",
                    bg = if (state.isOnline) EcoMint.copy(alpha = 0.14f) else EcoOrange.copy(alpha = 0.16f),
                    fg = if (state.isOnline) EcoMint else EcoOrange,
                )
            }
        },
        bottomBar = {
            val tabs = listOf("Плеер", "Наушники", "Файлы", "ИИ", "Сеть")
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(EcoBlack)
                    .navigationBarsPadding()
                    .padding(horizontal = 14.dp, vertical = 10.dp),
            ) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(PillShape)
                        .background(EcoSurface)
                        .padding(5.dp),
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    tabs.forEachIndexed { idx, label ->
                        val selected = selectedTab == idx
                        Box(
                            modifier = Modifier
                                .weight(1f)
                                .clip(PillShape)
                                .background(if (selected) EcoWhite else Color.Transparent)
                                .clickable { selectedTab = idx }
                                .padding(vertical = 10.dp),
                            contentAlignment = Alignment.Center,
                        ) {
                            Text(
                                text = label,
                                color = if (selected) EcoDarkInk else EcoMuted,
                                fontSize = 12.sp,
                                fontWeight = FontWeight.Bold,
                                maxLines = 1,
                                softWrap = false,
                            )
                        }
                    }
                }
            }
        },
    ) { padding ->
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .padding(horizontal = 14.dp),
        ) {
            when (selectedTab) {
                0 -> MediaTab(
                    state = state,
                    phonePlayers = phonePlayers,
                    phoneDevices = phoneBtDevices,
                    hasMediaAccess = AndroidMediaListener.isPermissionGranted(context),
                    onGrantMediaAccess = {
                        context.startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
                    },
                    onLocalMediaCommand = { action, pid, value ->
                        AndroidMediaListener.executeCommand(context, action, pid, value)
                    },
                    onTransferToPc = { mac ->
                        scope.launch {
                            val activePlayer = phonePlayers.firstOrNull { it.status == "Playing" } ?: phonePlayers.firstOrNull()
                            Toast.makeText(context, "Перевожу плеер и наушники на ПК...", Toast.LENGTH_SHORT).show()
                            AndroidMediaListener.executeCommand(context, "pause")
                            if (mac.isNotBlank()) {
                                delay(150)
                                btController.disconnect(mac)
                            }
                            val msg = client.requestUnifiedHandoffToPc(
                                playerName = activePlayer?.name.orEmpty(),
                                title = activePlayer?.title.orEmpty(),
                                artist = activePlayer?.artist.orEmpty(),
                                positionMs = activePlayer?.positionMs ?: 0L,
                                mac = mac,
                            )
                            Toast.makeText(context, msg, Toast.LENGTH_SHORT).show()
                            delay(800)
                            phoneBtDevices = btController.listPairedDevices()
                        }
                    },
                    client = client,
                )
                1 -> HeadphonesTab(
                    phoneDevices = phoneBtDevices,
                    pcDevices = state.audioDevices,
                    onTransferToPhone = { mac ->
                        scope.launch {
                            Toast.makeText(context, "Перевожу на телефон...", Toast.LENGTH_SHORT).show()
                            val ok = client.requestAudioTransfer("to_phone", mac)
                            if (!ok) btController.connect(mac)
                            delay(900)
                            phoneBtDevices = btController.listPairedDevices()
                        }
                    },
                    onDisconnectPhone = { mac ->
                        btController.disconnect(mac)
                        phoneBtDevices = btController.listPairedDevices()
                    },
                    onTransferToPc = { mac ->
                        scope.launch {
                            Toast.makeText(context, "Перевожу на ПК...", Toast.LENGTH_SHORT).show()
                            AndroidMediaListener.executeCommand(context, "pause")
                            delay(150)
                            btController.disconnect(mac)
                            delay(450)
                            client.sendAudioCommand("connect", mac)
                            delay(900)
                            phoneBtDevices = btController.listPairedDevices()
                        }
                    },
                    onDisconnectPc = { mac ->
                        client.sendAudioCommand("disconnect", mac)
                    },
                )
                2 -> FilesAndClipboardTab(
                    clipDraft = clipDraft,
                    onClipChange = { clipDraft = it },
                    clipboardKind = state.clipboardKind,
                    clipImageBitmap = clipImageBitmap,
                    files = state.files,
                    onSendClip = {
                        client.sendClipboard(clipDraft)
                        Toast.makeText(context, "Буфер отправлен на ПК", Toast.LENGTH_SHORT).show()
                    },
                    onCopyClip = {
                        val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                        cm.setPrimaryClip(ClipData.newPlainText("EcoSync", clipDraft))
                        Toast.makeText(context, "Скопировано на телефон", Toast.LENGTH_SHORT).show()
                    },
                    onPickClipImage = { imagePicker.launch("image/*") },
                    onCopyClipImage = {
                        scope.launch {
                            val file = client.downloadClipboardImage(context)
                            if (file != null) {
                                val uri = runCatching {
                                    FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", file)
                                }.getOrNull()
                                if (uri != null) {
                                    val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                                    cm.setPrimaryClip(ClipData.newUri(context.contentResolver, "EcoSync Image", uri))
                                    Toast.makeText(context, "Фото скопировано в буфер", Toast.LENGTH_SHORT).show()
                                }
                            } else {
                                Toast.makeText(context, "Не удалось загрузить фото", Toast.LENGTH_SHORT).show()
                            }
                        }
                    },
                    onSaveClipImage = {
                        scope.launch {
                            val res = client.saveClipboardImageToDownloads(context)
                            val msg = res.fold(
                                onSuccess = { "Сохранено в Загрузки: $it" },
                                onFailure = { "Ошибка: ${it.localizedMessage ?: "сбой"}" },
                            )
                            Toast.makeText(context, msg, Toast.LENGTH_SHORT).show()
                        }
                    },
                    onPickFile = { filePicker.launch(arrayOf("*/*")) },
                    onPasteFile = {
                        val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                        val item = cm.primaryClip?.takeIf { it.itemCount > 0 }?.getItemAt(0)
                        val uri = item?.uri
                        if (uri != null) {
                            val name = queryFileName(context, uri)
                            scope.launch {
                                val ok = client.uploadFile(context.contentResolver, uri, name)
                                Toast.makeText(
                                    context,
                                    if (ok) "Прикреплено из буфера: $name" else "Ошибка отправки файла",
                                    Toast.LENGTH_SHORT,
                                ).show()
                            }
                        } else {
                            Toast.makeText(context, "В буфере нет файла или фото", Toast.LENGTH_SHORT).show()
                        }
                    },
                    onCopyFile = { file ->
                        scope.launch {
                            Toast.makeText(context, "Копирую ${file.name}...", Toast.LENGTH_SHORT).show()
                            val cached = client.downloadFileToCache(context, file)
                            if (cached != null) {
                                val uri = runCatching {
                                    FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", cached)
                                }.getOrNull()
                                if (uri != null) {
                                    val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                                    cm.setPrimaryClip(ClipData.newUri(context.contentResolver, file.name, uri))
                                    Toast.makeText(context, "Файл скопирован в буфер", Toast.LENGTH_SHORT).show()
                                }
                            } else {
                                Toast.makeText(context, "Ошибка копирования файла", Toast.LENGTH_SHORT).show()
                            }
                        }
                    },
                    onDownloadFile = { file ->
                        scope.launch {
                            Toast.makeText(context, "Скачиваю ${file.name}...", Toast.LENGTH_SHORT).show()
                            val res = client.downloadFileToDownloads(context, file)
                            val msg = res.fold(
                                onSuccess = { "Сохранено в Загрузки: $it" },
                                onFailure = { "Ошибка скачивания: ${it.localizedMessage ?: "сбой"}" },
                            )
                            Toast.makeText(context, msg, Toast.LENGTH_LONG).show()
                        }
                    },
                )
                3 -> AiTab(
                    aiState = state.ai,
                    draft = aiDraft,
                    isBusy = aiBusy,
                    liveDialogue = aiLiveDialogue,
                    ttsEnabled = aiTtsEnabled,
                    speakingMsgId = speakingMsgId,
                    speakingCharEnd = speakingCharEnd,
                    onToggleLiveDialogue = {
                        if (aiLiveDialogue) {
                            aiLiveDialogue = false
                            tts?.stop()
                            speakingMsgId = ""
                            Toast.makeText(context, "Диалог завершён", Toast.LENGTH_SHORT).show()
                        } else {
                            aiLiveDialogue = true
                            startVoiceInput()
                        }
                    },
                    onToggleTts = {
                        aiTtsEnabled = !aiTtsEnabled
                        prefs.edit().putBoolean("ai_tts", aiTtsEnabled).apply()
                        if (!aiTtsEnabled) {
                            tts?.stop()
                            speakingMsgId = ""
                        }
                        Toast.makeText(
                            context,
                            if (aiTtsEnabled) "Озвучка ответов включена" else "Озвучка выключена",
                            Toast.LENGTH_SHORT,
                        ).show()
                    },
                    onSpeakText = { mid, txt ->
                        val clean = txt.replace(Regex("[`*_#>]"), "")
                        tts?.speak(clean, TextToSpeech.QUEUE_FLUSH, null, "msg:$mid")
                    },
                    onDraftChange = { aiDraft = it },
                    onSend = { prompt ->
                        val clean = prompt.trim()
                        if (clean.isNotBlank() && !aiBusy) {
                            aiDraft = ""
                            scope.launch {
                                aiBusy = true
                                client.sendAiChat(clean)
                                aiBusy = false
                            }
                        }
                    },
                    onVoiceClick = startVoiceInput,
                    onSaveKey = { key ->
                        scope.launch {
                            val ok = client.saveAiConfig(key)
                            Toast.makeText(
                                context,
                                if (ok) "Gemini API-ключ сохранён" else "Не удалось сохранить ключ",
                                Toast.LENGTH_SHORT,
                            ).show()
                        }
                    },
                    onClear = {
                        scope.launch {
                            client.clearAiChat()
                            Toast.makeText(context, "Чат очищен", Toast.LENGTH_SHORT).show()
                        }
                    },
                )
                4 -> NetworkTab(
                    hosts = state.discoveredHosts,
                    manualIp = manualIp,
                    statusMessage = state.statusMessage,
                    isScanning = isScanning,
                    onManualIpChange = { manualIp = it },
                    onScanClick = {
                        if (!isScanning) {
                            isScanning = true
                            scope.launch {
                                discovery.scanSubnet { host ->
                                    prefs.edit().putString("last_ip", host.ip).apply()
                                    client.onHostDiscovered(host)
                                }
                                isScanning = false
                            }
                        }
                    },
                    onConnect = { host ->
                        prefs.edit().putString("last_ip", host.ip).apply()
                        client.connect(host)
                    },
                )
            }
        }
    }
}

@Composable
private fun MediaTab(
    state: EcoSyncUiState,
    phonePlayers: List<MediaPlayer>,
    phoneDevices: List<AudioDevice>,
    hasMediaAccess: Boolean,
    onGrantMediaAccess: () -> Unit,
    onLocalMediaCommand: (String, String, Double?) -> Unit,
    onTransferToPc: (String) -> Unit,
    client: EcoSyncClient,
) {
    val context = LocalContext.current
    var vol by remember { mutableFloatStateOf(state.media.systemVolume.coerceIn(0, 100).toFloat()) }
    var draggingVol by remember { mutableStateOf(false) }

    LaunchedEffect(state.media.systemVolume) {
        if (!draggingVol) vol = state.media.systemVolume.coerceIn(0, 100).toFloat()
    }

    LazyColumn(
        verticalArrangement = Arrangement.spacedBy(12.dp),
        contentPadding = PaddingValues(bottom = 16.dp),
    ) {
        // 1. Volume Capsule (0-100 + -5/+5 + Mute)
        item {
            EcoCard {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("Громкость ПК", color = EcoWhite, fontWeight = FontWeight.Bold, fontSize = 14.sp)
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(
                            if (state.media.muted) "MUTE" else "${vol.roundToInt()}%",
                            color = EcoWhite,
                            fontWeight = FontWeight.ExtraBold,
                            fontSize = 18.sp,
                        )
                        Box(
                            modifier = Modifier
                                .clip(PillShape)
                                .background(if (state.media.muted) EcoDanger.copy(alpha = 0.2f) else EcoSurface3)
                                .clickable { client.sendMediaCommand("mute") }
                                .padding(horizontal = 12.dp, vertical = 6.dp),
                        ) {
                            Text(
                                if (state.media.muted) "Вкл" else "Mute",
                                color = if (state.media.muted) EcoDanger else EcoWhite,
                                fontSize = 12.sp,
                                fontWeight = FontWeight.Bold,
                            )
                        }
                    }
                }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    RoundStepButton("-5") {
                        val next = (vol - 5f).coerceIn(0f, 100f)
                        vol = next
                        client.sendMediaCommand("system_volume", "", next.toDouble())
                    }
                    Slider(
                        value = vol,
                        onValueChange = {
                            draggingVol = true
                            vol = it
                        },
                        onValueChangeFinished = {
                            draggingVol = false
                            client.sendMediaCommand("system_volume", "", vol.roundToInt().toDouble())
                        },
                        valueRange = 0f..100f,
                        modifier = Modifier.weight(1f),
                        colors = SliderDefaults.colors(
                            thumbColor = EcoWhite,
                            activeTrackColor = EcoCyan,
                            inactiveTrackColor = EcoSurface3,
                        ),
                    )
                    RoundStepButton("+5") {
                        val next = (vol + 5f).coerceIn(0f, 100f)
                        vol = next
                        client.sendMediaCommand("system_volume", "", next.toDouble())
                    }
                }
            }
        }

        // 2. Compact Gradient Handoff Pill (On phone: transfer active player & headphones TO PC!)
        item {
            val activeOnPhone = phoneDevices.firstOrNull { it.connected } ?: phoneDevices.firstOrNull()
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(PillShape)
                    .background(MintBrush)
                    .clickable {
                        onTransferToPc(activeOnPhone?.mac.orEmpty())
                    }
                    .padding(vertical = 12.dp, horizontal = 16.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    text = "Перекинуть плеер и наушники на ПК →",
                    color = EcoDarkInk,
                    fontWeight = FontWeight.ExtraBold,
                    fontSize = 13.sp,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }

        if (!hasMediaAccess) {
            item {
                EcoCard(borderColor = EcoCyan.copy(alpha = 0.4f)) {
                    Text("Названия треков с телефона", color = EcoWhite, fontWeight = FontWeight.Bold, fontSize = 14.sp)
                    Text(
                        "Разреши доступ к уведомлениям, чтобы на ПК показывались названия треков и обложки с телефона.",
                        color = EcoMuted,
                        fontSize = 12.sp,
                    )
                    Button(
                        onClick = onGrantMediaAccess,
                        shape = PillShape,
                        colors = ButtonDefaults.buttonColors(containerColor = EcoWhite),
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("Разрешить", color = EcoDarkInk, fontWeight = FontWeight.Bold) }
                }
            }
        }

        // 3. PC Players with Aurora Wave accent
        if (state.media.players.isNotEmpty()) {
            itemsIndexed(state.media.players) { idx, player ->
                PlayerBentoCard(
                    badgeText = "#${idx + 1} · ПК · ${player.name}",
                    badgeBg = EcoYellow.copy(alpha = 0.14f),
                    badgeFg = EcoYellow,
                    title = player.title,
                    subtitle = player.artist.ifBlank { player.status },
                    isPlaying = player.status == "Playing",
                    positionMs = player.positionMs,
                    lengthMs = player.lengthMs,
                    accentBrush = AuroraBrush,
                    sliderAccent = EcoOrange,
                    onPrev = { client.sendMediaCommand("previous", player.playerId) },
                    onSeekRel = { sec -> client.sendMediaCommand("seek_relative", player.playerId, sec) },
                    onSeekTo = { posMs -> client.sendMediaCommand("set_position", player.playerId, posMs.toDouble()) },
                    onPlayPause = { client.sendMediaCommand("play_pause", player.playerId) },
                    onNext = { client.sendMediaCommand("next", player.playerId) },
                )
            }
        }

        // 4. Phone Players
        if (phonePlayers.isNotEmpty()) {
            val offset = state.media.players.size
            itemsIndexed(phonePlayers) { idx, player ->
                PlayerBentoCard(
                    badgeText = "#${offset + idx + 1} · Тел · ${player.name}",
                    badgeBg = EcoCyan.copy(alpha = 0.16f),
                    badgeFg = EcoCyan,
                    title = player.title,
                    subtitle = player.artist.ifBlank { player.status },
                    isPlaying = player.status == "Playing",
                    positionMs = player.positionMs,
                    lengthMs = player.lengthMs,
                    accentBrush = MintBrush,
                    sliderAccent = EcoCyan,
                    onPrev = { onLocalMediaCommand("previous", player.playerId, null) },
                    onSeekRel = { sec -> onLocalMediaCommand("seek_relative", player.playerId, sec) },
                    onSeekTo = { posMs -> onLocalMediaCommand("set_position", player.playerId, posMs.toDouble()) },
                    onPlayPause = { onLocalMediaCommand("play_pause", player.playerId, null) },
                    onNext = { onLocalMediaCommand("next", player.playerId, null) },
                )
            }
        }

        // Aurora decorative wave footer
        item {
            WaveBanner(brush = AuroraBrush)
        }
    }
}

@Composable
private fun PlayerBentoCard(
    badgeText: String,
    badgeBg: Color,
    badgeFg: Color,
    title: String,
    subtitle: String,
    isPlaying: Boolean,
    positionMs: Long,
    lengthMs: Long,
    accentBrush: Brush,
    sliderAccent: Color,
    onPrev: () -> Unit,
    onSeekRel: (Double) -> Unit,
    onSeekTo: (Long) -> Unit,
    onPlayPause: () -> Unit,
    onNext: () -> Unit,
) {
    var dragging by remember { mutableStateOf(false) }
    var dragPosMs by remember { mutableFloatStateOf(positionMs.toFloat()) }

    LaunchedEffect(positionMs, lengthMs) {
        if (!dragging) {
            dragPosMs = positionMs.coerceIn(0L, lengthMs.coerceAtLeast(1L)).toFloat()
        }
    }

    EcoCard(borderColor = if (isPlaying) badgeFg.copy(alpha = 0.45f) else EcoBorder) {
        EcoPillBadge(text = badgeText, bg = badgeBg, fg = badgeFg)
        Text(title, color = EcoWhite, fontWeight = FontWeight.ExtraBold, fontSize = 15.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
        Text(subtitle, color = EcoMuted, fontSize = 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)

        if (lengthMs > 0) {
            val displayMs = if (dragging) dragPosMs.toLong() else positionMs.coerceIn(0L, lengthMs)
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Text(formatTimeMs(displayMs), color = EcoMuted, fontSize = 11.sp)
                Slider(
                    value = displayMs.toFloat().coerceIn(0f, lengthMs.toFloat()),
                    onValueChange = {
                        dragging = true
                        dragPosMs = it
                    },
                    onValueChangeFinished = {
                        val target = dragPosMs.toLong().coerceIn(0L, lengthMs)
                        dragging = false
                        onSeekTo(target)
                    },
                    valueRange = 0f..lengthMs.toFloat(),
                    modifier = Modifier.weight(1f),
                    colors = SliderDefaults.colors(
                        thumbColor = sliderAccent,
                        activeTrackColor = sliderAccent,
                        inactiveTrackColor = EcoSurface3,
                    ),
                )
                Text(formatTimeMs(lengthMs), color = EcoMuted, fontSize = 11.sp)
            }
        }

        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            RoundStepButton("⏮", onClick = onPrev)
            RoundStepButton("-10", onClick = { onSeekRel(-10.0) })
            Box(
                modifier = Modifier
                    .weight(1f)
                    .height(40.dp)
                    .clip(PillShape)
                    .background(if (isPlaying) accentBrush else Brush.horizontalGradient(listOf(EcoWhite, EcoWhite)))
                    .clickable(onClick = onPlayPause),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    if (isPlaying) "❚❚ Пауза" else "▶ Играть",
                    color = EcoDarkInk,
                    fontWeight = FontWeight.ExtraBold,
                    fontSize = 13.sp,
                    maxLines = 1,
                )
            }
            RoundStepButton("+10", onClick = { onSeekRel(10.0) })
            RoundStepButton("⏭", onClick = onNext)
        }
    }
}

private data class MergedGadget(
    val mac: String,
    val name: String,
    val battery: Int?,
    val onPhone: Boolean,
    val onPc: Boolean,
)

@Composable
private fun HeadphonesTab(
    phoneDevices: List<AudioDevice>,
    pcDevices: List<AudioDevice>,
    onTransferToPhone: (String) -> Unit,
    onDisconnectPhone: (String) -> Unit,
    onTransferToPc: (String) -> Unit,
    onDisconnectPc: (String) -> Unit,
) {
    // Merge PC + Phone Bluetooth gadgets into ONE clean unified list (matching PC UI!)
    val merged = remember(phoneDevices, pcDevices) {
        val map = LinkedHashMap<String, MergedGadget>()
        for (d in phoneDevices) {
            val k = d.mac.uppercase()
            map[k] = MergedGadget(d.mac, d.name, d.battery, onPhone = d.connected, onPc = false)
        }
        for (d in pcDevices) {
            val k = d.mac.uppercase()
            val cur = map[k]
            if (cur == null) {
                map[k] = MergedGadget(d.mac, d.name, d.battery, onPhone = false, onPc = d.connected)
            } else {
                map[k] = cur.copy(
                    onPc = d.connected,
                    battery = cur.battery ?: d.battery,
                )
            }
        }
        map.values.sortedBy { it.name.lowercase() }
    }

    if (merged.isEmpty()) {
        EcoCard {
            Text("Включи Bluetooth и выдай разрешение на устройства поблизости.", color = EcoMuted, fontSize = 13.sp)
        }
        return
    }

    val rows = merged.chunked(2)

    LazyColumn(
        verticalArrangement = Arrangement.spacedBy(12.dp),
        contentPadding = PaddingValues(bottom = 16.dp),
    ) {
        items(rows) { rowItems ->
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                for (item in rowItems) {
                    val connected = item.onPhone || item.onPc
                    val where = when {
                        item.onPc && item.onPhone -> "На: ПК + Тел"
                        item.onPc -> "На: ПК"
                        item.onPhone -> "На: Телефон"
                        else -> "Отключено"
                    }
                    EcoCard(
                        modifier = Modifier.weight(1f),
                        borderColor = if (connected) EcoCyan.copy(alpha = 0.42f) else EcoOrange.copy(alpha = 0.28f),
                    ) {
                        Column(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalAlignment = Alignment.CenterHorizontally,
                            verticalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            BatteryCircleRing(battery = item.battery, connected = connected)
                            Text(
                                item.name,
                                color = EcoWhite,
                                fontWeight = FontWeight.Bold,
                                fontSize = 13.sp,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                            EcoPillBadge(
                                text = where,
                                bg = if (connected) EcoCyan.copy(alpha = 0.16f) else EcoOrange.copy(alpha = 0.15f),
                                fg = if (connected) EcoCyan else EcoOrange,
                            )
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                horizontalArrangement = Arrangement.spacedBy(6.dp),
                            ) {
                                Box(
                                    modifier = Modifier
                                        .weight(1f)
                                        .clip(PillShape)
                                        .background(if (item.onPc) EcoDanger.copy(alpha = 0.18f) else EcoWhite)
                                        .clickable {
                                            if (item.onPc) onDisconnectPc(item.mac) else onTransferToPc(item.mac)
                                        }
                                        .padding(vertical = 8.dp),
                                    contentAlignment = Alignment.Center,
                                ) {
                                    Text(
                                        if (item.onPc) "Откл" else "На ПК",
                                        color = if (item.onPc) EcoDanger else EcoDarkInk,
                                        fontSize = 11.sp,
                                        fontWeight = FontWeight.Bold,
                                        maxLines = 1,
                                    )
                                }
                                Box(
                                    modifier = Modifier
                                        .weight(1f)
                                        .clip(PillShape)
                                        .background(
                                            if (item.onPhone && !item.onPc) Brush.horizontalGradient(listOf(EcoDanger.copy(alpha = 0.2f), EcoDanger.copy(alpha = 0.2f)))
                                            else MintBrush
                                        )
                                        .clickable {
                                            if (item.onPhone && !item.onPc) onDisconnectPhone(item.mac)
                                            else onTransferToPhone(item.mac)
                                        }
                                        .padding(vertical = 8.dp),
                                    contentAlignment = Alignment.Center,
                                ) {
                                    Text(
                                        if (item.onPhone && !item.onPc) "Откл" else "На тел",
                                        color = if (item.onPhone && !item.onPc) EcoDanger else EcoDarkInk,
                                        fontSize = 11.sp,
                                        fontWeight = FontWeight.Bold,
                                        maxLines = 1,
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
        item {
            WaveBanner(brush = MintBrush)
        }
    }
}

@Composable
private fun BatteryCircleRing(battery: Int?, connected: Boolean) {
    val pct = (battery ?: 100).coerceIn(0, 100)
    val sweep = if (connected) (pct / 100f) * 360f else 360f
    val label = if (connected) (battery?.let { "$it%" } ?: "ON") else "OFF"
    val ringBrush = if (connected) {
        Brush.sweepGradient(listOf(EcoMint, EcoCyan, EcoBlue, EcoMint))
    } else {
        Brush.sweepGradient(listOf(EcoYellow, EcoOrange, EcoPink, EcoYellow))
    }
    val trackColor = if (connected) EcoCyan.copy(alpha = 0.16f) else EcoOrange.copy(alpha = 0.16f)

    Box(modifier = Modifier.size(72.dp), contentAlignment = Alignment.Center) {
        Canvas(modifier = Modifier.fillMaxSize()) {
            val stroke = Stroke(width = 6.dp.toPx(), cap = StrokeCap.Round)
            drawArc(color = trackColor, startAngle = -90f, sweepAngle = 360f, useCenter = false, style = stroke)
            drawArc(brush = ringBrush, startAngle = -90f, sweepAngle = sweep, useCenter = false, style = stroke)
        }
        Text(
            text = label,
            color = if (connected) EcoWhite else EcoOrange,
            fontWeight = FontWeight.ExtraBold,
            fontSize = 14.sp,
        )
    }
}

@Composable
private fun WaveBanner(brush: Brush) {
    Canvas(
        modifier = Modifier
            .fillMaxWidth()
            .height(64.dp)
            .clip(RoundedCornerShape(20.dp)),
    ) {
        val w = size.width
        val h = size.height
        val path = Path().apply {
            moveTo(0f, h * 0.55f)
            cubicTo(w * 0.25f, h * 0.05f, w * 0.55f, h * 0.95f, w, h * 0.30f)
            lineTo(w, h)
            lineTo(0f, h)
            close()
        }
        drawPath(path = path, brush = brush, alpha = 0.7f)
    }
}

@Composable
private fun FilesAndClipboardTab(
    clipDraft: String,
    onClipChange: (String) -> Unit,
    clipboardKind: String,
    clipImageBitmap: ImageBitmap?,
    files: List<FileItem>,
    onSendClip: () -> Unit,
    onCopyClip: () -> Unit,
    onPickClipImage: () -> Unit,
    onCopyClipImage: () -> Unit,
    onSaveClipImage: () -> Unit,
    onPickFile: () -> Unit,
    onPasteFile: () -> Unit,
    onCopyFile: (FileItem) -> Unit,
    onDownloadFile: (FileItem) -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(12.dp), modifier = Modifier.fillMaxSize()) {
        EcoCard {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("Общий буфер обмена", color = EcoWhite, fontWeight = FontWeight.Bold, fontSize = 14.sp)
                Box(
                    modifier = Modifier
                        .clip(PillShape)
                        .background(EcoSurface3)
                        .clickable(onClick = onPickClipImage)
                        .padding(horizontal = 10.dp, vertical = 5.dp),
                ) {
                    Text("+ Фото", color = EcoCyan, fontWeight = FontWeight.Bold, fontSize = 11.sp)
                }
            }

            if (clipboardKind == "image" && clipImageBitmap != null) {
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .heightIn(min = 120.dp, max = 220.dp)
                        .clip(RoundedCornerShape(14.dp))
                        .background(EcoBlack),
                    contentAlignment = Alignment.Center,
                ) {
                    Image(
                        bitmap = clipImageBitmap,
                        contentDescription = "Изображение из буфера",
                        contentScale = ContentScale.Fit,
                        modifier = Modifier.fillMaxWidth().heightIn(max = 220.dp),
                    )
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Box(
                        modifier = Modifier
                            .weight(1f)
                            .clip(PillShape)
                            .background(MintBrush)
                            .clickable(onClick = onCopyClipImage)
                            .padding(vertical = 10.dp),
                        contentAlignment = Alignment.Center,
                    ) { Text("Копировать фото", color = EcoDarkInk, fontWeight = FontWeight.Bold, fontSize = 12.sp) }

                    Box(
                        modifier = Modifier
                            .weight(1f)
                            .clip(PillShape)
                            .background(EcoWhite)
                            .clickable(onClick = onSaveClipImage)
                            .padding(vertical = 10.dp),
                        contentAlignment = Alignment.Center,
                    ) { Text("Скачать фото", color = EcoDarkInk, fontWeight = FontWeight.Bold, fontSize = 12.sp) }
                }
            } else {
                OutlinedTextField(
                    value = clipDraft,
                    onValueChange = onClipChange,
                    modifier = Modifier.fillMaxWidth(),
                    minLines = 2,
                    maxLines = 4,
                    shape = RoundedCornerShape(14.dp),
                    placeholder = { Text("Текст или ссылка...", color = EcoMuted) },
                )
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Box(
                        modifier = Modifier
                            .weight(1f)
                            .clip(PillShape)
                            .background(MintBrush)
                            .clickable(onClick = onSendClip)
                            .padding(vertical = 10.dp),
                        contentAlignment = Alignment.Center,
                    ) { Text("На ПК", color = EcoDarkInk, fontWeight = FontWeight.Bold, fontSize = 13.sp) }

                    Box(
                        modifier = Modifier
                            .weight(1f)
                            .clip(PillShape)
                            .background(EcoWhite)
                            .clickable(onClick = onCopyClip)
                            .padding(vertical = 10.dp),
                        contentAlignment = Alignment.Center,
                    ) { Text("Скопировать", color = EcoDarkInk, fontWeight = FontWeight.Bold, fontSize = 13.sp) }
                }
            }
        }

        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
            Box(
                modifier = Modifier
                    .weight(1f)
                    .clip(PillShape)
                    .background(AuroraBrush)
                    .clickable(onClick = onPickFile)
                    .padding(vertical = 12.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text("Отправить файл на ПК", color = EcoDarkInk, fontWeight = FontWeight.ExtraBold, fontSize = 13.sp)
            }
            Box(
                modifier = Modifier
                    .clip(PillShape)
                    .background(EcoSurface3)
                    .clickable(onClick = onPasteFile)
                    .padding(vertical = 12.dp, horizontal = 14.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text("Вставить", color = EcoWhite, fontWeight = FontWeight.Bold, fontSize = 13.sp)
            }
        }

        LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.weight(1f)) {
            items(files) { file ->
                EcoCard {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text(file.name, color = EcoWhite, fontWeight = FontWeight.Bold, fontSize = 14.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            val ts = formatEpochSeconds(file.createdAt)
                            Text(
                                "От: ${file.sender} · ${file.size / 1024} КБ${if (ts.isNotBlank()) " · $ts" else ""}",
                                color = EcoMuted,
                                fontSize = 12.sp,
                            )
                        }
                        Spacer(Modifier.width(6.dp))
                        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            Button(
                                onClick = { onCopyFile(file) },
                                shape = PillShape,
                                contentPadding = CompactBtnPadding,
                                colors = ButtonDefaults.buttonColors(containerColor = EcoSurface3),
                            ) { Text("Копир.", color = EcoWhite, fontSize = 11.sp, fontWeight = FontWeight.Bold) }
                            Button(
                                onClick = { onDownloadFile(file) },
                                shape = PillShape,
                                contentPadding = CompactBtnPadding,
                                colors = ButtonDefaults.buttonColors(containerColor = EcoWhite),
                            ) { Text("Скачать", color = EcoDarkInk, fontSize = 11.sp, fontWeight = FontWeight.Bold) }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun AiTab(
    aiState: AiState,
    draft: String,
    isBusy: Boolean,
    liveDialogue: Boolean,
    ttsEnabled: Boolean,
    speakingMsgId: String,
    speakingCharEnd: Int,
    onToggleLiveDialogue: () -> Unit,
    onToggleTts: () -> Unit,
    onSpeakText: (String, String) -> Unit,
    onDraftChange: (String) -> Unit,
    onSend: (String) -> Unit,
    onVoiceClick: () -> Unit,
    onSaveKey: (String) -> Unit,
    onClear: () -> Unit,
) {
    var apiKeyDraft by remember { mutableStateOf("") }
    var showKeyInput by remember { mutableStateOf(!aiState.configured) }

    LaunchedEffect(aiState.configured) {
        if (aiState.configured) showKeyInput = false
    }

    Column(verticalArrangement = Arrangement.spacedBy(10.dp), modifier = Modifier.fillMaxSize()) {
        EcoCard(borderColor = EcoCyan.copy(alpha = 0.35f)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(modifier = Modifier.weight(1f)) {
                    Text("Gemini · EcoSync ИИ", color = EcoWhite, fontWeight = FontWeight.ExtraBold, fontSize = 14.sp)
                    Text(
                        if (aiState.configured) "${aiState.model} · общий чат ПК ↔ Тел" else "Нужен Gemini API-ключ",
                        color = if (aiState.configured) EcoMint else EcoOrange,
                        fontSize = 11.sp,
                    )
                }
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Box(
                        modifier = Modifier
                            .clip(PillShape)
                            .background(if (ttsEnabled) EcoMint.copy(alpha = 0.2f) else EcoSurface3)
                            .clickable(onClick = onToggleTts)
                            .padding(horizontal = 9.dp, vertical = 6.dp),
                    ) { Text(if (ttsEnabled) "🔊" else "🔇", color = if (ttsEnabled) EcoMint else EcoMuted, fontSize = 11.sp, fontWeight = FontWeight.Bold) }
                    Box(
                        modifier = Modifier
                            .clip(PillShape)
                            .background(EcoSurface3)
                            .clickable { showKeyInput = !showKeyInput }
                            .padding(horizontal = 10.dp, vertical = 6.dp),
                    ) { Text("Ключ", color = EcoWhite, fontSize = 11.sp, fontWeight = FontWeight.Bold) }
                    Box(
                        modifier = Modifier
                            .clip(PillShape)
                            .background(EcoSurface3)
                            .clickable(onClick = onClear)
                            .padding(horizontal = 10.dp, vertical = 6.dp),
                    ) { Text("Очистить", color = EcoMuted, fontSize = 11.sp, fontWeight = FontWeight.Bold) }
                }
            }

            if (showKeyInput) {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                    OutlinedTextField(
                        value = apiKeyDraft,
                        onValueChange = { apiKeyDraft = it },
                        singleLine = true,
                        shape = PillShape,
                        modifier = Modifier.weight(1f),
                        placeholder = { Text("Gemini API Key (AIza...)", color = EcoMuted, fontSize = 12.sp) },
                    )
                    Button(
                        onClick = {
                            if (apiKeyDraft.isNotBlank()) {
                                onSaveKey(apiKeyDraft.trim())
                                apiKeyDraft = ""
                            }
                        },
                        shape = PillShape,
                        colors = ButtonDefaults.buttonColors(containerColor = EcoWhite),
                    ) { Text("ОК", color = EcoDarkInk, fontWeight = FontWeight.Bold) }
                }
            }
        }

        // Voice Command + Live Dialogue Pills
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
            Box(
                modifier = Modifier
                    .weight(1f)
                    .clip(PillShape)
                    .background(
                        if (liveDialogue) Brush.horizontalGradient(listOf(EcoDanger, EcoDanger))
                        else MintBrush
                    )
                    .clickable(onClick = onToggleLiveDialogue)
                    .padding(vertical = 12.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    if (liveDialogue) "⏹ Стоп диалог" else "💬 Диалог",
                    color = EcoDarkInk,
                    fontWeight = FontWeight.ExtraBold,
                    fontSize = 13.sp,
                )
            }
            Box(
                modifier = Modifier
                    .weight(1f)
                    .clip(PillShape)
                    .background(if (isBusy) Brush.horizontalGradient(listOf(EcoSurface3, EcoSurface3)) else AuroraBrush)
                    .clickable(enabled = !isBusy, onClick = onVoiceClick)
                    .padding(vertical = 12.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    "🎙️ Команда",
                    color = if (isBusy) EcoMuted else EcoDarkInk,
                    fontWeight = FontWeight.ExtraBold,
                    fontSize = 13.sp,
                )
            }
        }

        // Quick action chips
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp), modifier = Modifier.fillMaxWidth()) {
            listOf(
                "Наушники → Тел" to "Перекинь наушники на телефон",
                "Наушники → ПК" to "Перекинь наушники на ПК",
                "Пауза" to "Поставь паузу",
            ).forEach { (label, prompt) ->
                Box(
                    modifier = Modifier
                        .weight(1f)
                        .clip(PillShape)
                        .background(EcoSurface2)
                        .clickable(enabled = !isBusy) { onSend(prompt) }
                        .padding(vertical = 8.dp, horizontal = 6.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(label, color = EcoWhite, fontSize = 11.sp, fontWeight = FontWeight.Bold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
            }
        }

        // Synced chat history
        LazyColumn(
            verticalArrangement = Arrangement.spacedBy(8.dp),
            modifier = Modifier.weight(1f).fillMaxWidth(),
        ) {
            if (aiState.messages.isEmpty() && !isBusy) {
                item {
                    EcoCard {
                        Text(
                            "Скажи или напиши команду — например: «перекинь наушники на ПК», «громкость 40%» или «прикрепи файл из буфера». История чата синхронизируется с ПК.",
                            color = EcoMuted,
                            fontSize = 12.sp,
                        )
                    }
                }
            } else {
                items(aiState.messages) { msg ->
                    val isUser = msg.role == "user"
                    val ctx = LocalContext.current
                    Column(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalAlignment = if (isUser) Alignment.End else Alignment.Start,
                        verticalArrangement = Arrangement.spacedBy(2.dp),
                    ) {
                        Surface(
                            shape = RoundedCornerShape(16.dp),
                            color = if (isUser) EcoCyan.copy(alpha = 0.14f) else EcoSurface,
                            border = BorderStroke(1.dp, if (isUser) EcoCyan.copy(alpha = 0.35f) else EcoBorder),
                            modifier = Modifier.widthIn(max = 310.dp),
                        ) {
                            Column(
                                modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                                verticalArrangement = Arrangement.spacedBy(4.dp),
                            ) {
                                val ts = formatEpochSeconds(msg.timestamp)
                                Text(
                                    "${msg.source.ifBlank { if (isUser) "Вы" else "Gemini" }}${if (ts.isNotBlank()) " · $ts" else ""}",
                                    color = if (isUser) EcoCyan else EcoOrange,
                                    fontSize = 10.sp,
                                    fontWeight = FontWeight.Bold,
                                )
                                if (!isUser && speakingMsgId == msg.id) {
                                    val splitAt = speakingCharEnd.coerceIn(0, msg.text.length)
                                    Text(
                                        text = buildAnnotatedString {
                                            withStyle(SpanStyle(color = EcoWhite)) {
                                                append(msg.text.substring(0, splitAt))
                                            }
                                            withStyle(SpanStyle(color = EcoWhite.copy(alpha = 0.34f))) {
                                                append(msg.text.substring(splitAt))
                                            }
                                        },
                                        fontSize = 13.sp,
                                    )
                                } else {
                                    Text(msg.text, color = EcoWhite, fontSize = 13.sp)
                                }
                                if (msg.actions.isNotEmpty()) {
                                    Column(verticalArrangement = Arrangement.spacedBy(3.dp)) {
                                        msg.actions.forEach { act ->
                                            EcoPillBadge(
                                                text = "✓ $act",
                                                bg = EcoMint.copy(alpha = 0.14f),
                                                fg = EcoMint,
                                            )
                                        }
                                    }
                                }
                            }
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(4.dp), verticalAlignment = Alignment.CenterVertically) {
                            Box(
                                modifier = Modifier
                                    .clip(RoundedCornerShape(8.dp))
                                    .clickable {
                                        val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                                        cm.setPrimaryClip(ClipData.newPlainText("EcoSync AI", msg.text))
                                        Toast.makeText(ctx, "Скопировано", Toast.LENGTH_SHORT).show()
                                    }
                                    .padding(4.dp),
                            ) {
                                Canvas(modifier = Modifier.size(16.dp)) {
                                    val sw = 1.6.dp.toPx()
                                    val cr = androidx.compose.ui.geometry.CornerRadius(2.dp.toPx())
                                    drawRoundRect(
                                        color = EcoMuted,
                                        topLeft = androidx.compose.ui.geometry.Offset(size.width * 0.36f, size.height * 0.12f),
                                        size = androidx.compose.ui.geometry.Size(size.width * 0.52f, size.height * 0.64f),
                                        cornerRadius = cr,
                                        style = Stroke(width = sw),
                                    )
                                    val backPath = Path().apply {
                                        moveTo(size.width * 0.18f, size.height * 0.34f)
                                        lineTo(size.width * 0.18f, size.height * 0.86f)
                                        lineTo(size.width * 0.66f, size.height * 0.86f)
                                    }
                                    drawPath(path = backPath, color = EcoMuted, style = Stroke(width = sw, cap = StrokeCap.Round))
                                }
                            }
                            if (!isUser) {
                                Box(
                                    modifier = Modifier
                                        .clip(RoundedCornerShape(8.dp))
                                        .clickable { onSpeakText(msg.id, msg.text) }
                                        .padding(horizontal = 5.dp, vertical = 2.dp),
                                ) {
                                    Text("🔊", fontSize = 13.sp)
                                }
                            }
                        }
                    }
                }
                if (isBusy) {
                    item {
                        Surface(
                            shape = RoundedCornerShape(16.dp),
                            color = EcoSurface,
                            border = BorderStroke(1.dp, EcoBorder),
                        ) {
                            Column(
                                modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp),
                                verticalArrangement = Arrangement.spacedBy(2.dp),
                            ) {
                                Text("Gemini", color = EcoOrange, fontSize = 10.sp, fontWeight = FontWeight.Bold)
                                Text("Думает...", color = EcoMuted, fontSize = 13.sp)
                            }
                        }
                    }
                }
            }
        }

        // Text input bar
        Row(
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
            modifier = Modifier.fillMaxWidth().padding(bottom = 4.dp),
        ) {
            OutlinedTextField(
                value = draft,
                onValueChange = onDraftChange,
                singleLine = true,
                shape = PillShape,
                modifier = Modifier.weight(1f),
                placeholder = { Text("Напиши команду Gemini...", color = EcoMuted, fontSize = 13.sp) },
            )
            Button(
                onClick = { onSend(draft) },
                enabled = !isBusy && draft.isNotBlank(),
                shape = PillShape,
                colors = ButtonDefaults.buttonColors(containerColor = EcoWhite),
            ) { Text("→", color = EcoDarkInk, fontWeight = FontWeight.Black, fontSize = 16.sp) }
        }
    }
}

@Composable
private fun NetworkTab(
    hosts: List<DiscoveredHost>,
    manualIp: String,
    statusMessage: String,
    isScanning: Boolean,
    onManualIpChange: (String) -> Unit,
    onScanClick: () -> Unit,
    onConnect: (DiscoveredHost) -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(12.dp), modifier = Modifier.fillMaxSize()) {
        if (statusMessage.isNotBlank()) {
            EcoCard(borderColor = EcoCyan.copy(alpha = 0.45f)) {
                Text(statusMessage, color = EcoWhite, fontSize = 13.sp)
            }
        }

        EcoCard {
            Text("Подключиться по IP", color = EcoWhite, fontWeight = FontWeight.Bold, fontSize = 14.sp)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                OutlinedTextField(
                    value = manualIp,
                    onValueChange = onManualIpChange,
                    singleLine = true,
                    shape = PillShape,
                    modifier = Modifier.weight(1f),
                    placeholder = { Text("192.168.1.50", color = EcoMuted) },
                )
                Button(
                    onClick = {
                        val ip = manualIp.trim()
                        if (ip.isNotBlank()) onConnect(DiscoveredHost("manual", ip, "linux", ip, 8765))
                    },
                    shape = PillShape,
                    colors = ButtonDefaults.buttonColors(containerColor = EcoWhite),
                ) { Text("ОК", color = EcoDarkInk, fontWeight = FontWeight.Bold) }
            }
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(PillShape)
                    .background(MintBrush)
                    .clickable(enabled = !isScanning, onClick = onScanClick)
                    .padding(vertical = 11.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    if (isScanning) "Сканирую Wi-Fi..." else "Найти ПК в Wi-Fi",
                    color = EcoDarkInk,
                    fontWeight = FontWeight.ExtraBold,
                    fontSize = 13.sp,
                )
            }
        }

        Text("Устройства в сети (${hosts.size})", color = EcoMuted, fontSize = 12.sp, fontWeight = FontWeight.Bold)
        LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.weight(1f)) {
            items(hosts) { host ->
                EcoCard {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text(host.name, color = EcoWhite, fontWeight = FontWeight.Bold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            Text("${host.ip}:${host.httpPort}", color = EcoMuted, fontSize = 12.sp)
                        }
                        Spacer(Modifier.width(8.dp))
                        Button(
                            onClick = { onConnect(host) },
                            shape = PillShape,
                            contentPadding = CompactBtnPadding,
                            colors = ButtonDefaults.buttonColors(containerColor = EcoWhite),
                        ) { Text("Выбрать", color = EcoDarkInk, fontSize = 12.sp, fontWeight = FontWeight.Bold) }
                    }
                }
            }
        }
    }
}

@Composable
private fun RoundStepButton(text: String, onClick: () -> Unit) {
    Box(
        modifier = Modifier
            .size(38.dp)
            .clip(CircleShape)
            .background(EcoSurface3)
            .clickable(onClick = onClick),
        contentAlignment = Alignment.Center,
    ) {
        Text(text, color = EcoWhite, fontSize = 11.sp, fontWeight = FontWeight.Bold, maxLines = 1)
    }
}

@Composable
private fun EcoPillBadge(text: String, bg: Color, fg: Color) {
    Box(
        modifier = Modifier
            .clip(PillShape)
            .background(bg)
            .padding(horizontal = 10.dp, vertical = 4.dp),
    ) {
        Text(text, color = fg, fontSize = 11.sp, fontWeight = FontWeight.Bold, maxLines = 1, softWrap = false)
    }
}

@Composable
private fun EcoCard(
    modifier: Modifier = Modifier,
    borderColor: Color = EcoBorder,
    content: @Composable ColumnScope.() -> Unit,
) {
    Surface(
        shape = RoundedCornerShape(22.dp),
        color = EcoSurface,
        border = BorderStroke(1.dp, borderColor),
        modifier = modifier.fillMaxWidth(),
    ) {
        Column(
            modifier = Modifier.padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
            content = content,
        )
    }
}

private fun formatEpochSeconds(sec: Double): String {
    if (sec <= 0.0) return ""
    val fmt = java.text.SimpleDateFormat("HH:mm:ss", java.util.Locale.getDefault())
    return fmt.format(java.util.Date((sec * 1000.0).toLong()))
}

private fun formatTimeMs(ms: Long): String {
    val total = (ms / 1000L).coerceAtLeast(0L)
    val m = total / 60
    val s = total % 60
    return "%d:%02d".format(m, s)
}

private fun queryFileName(context: Context, uri: Uri): String {
    context.contentResolver.query(uri, null, null, null, null)?.use { cursor ->
        val idx = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
        if (idx >= 0 && cursor.moveToFirst()) {
            return cursor.getString(idx)
        }
    }
    return "android_upload.bin"
}
