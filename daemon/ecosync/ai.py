from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import os
import re
import shutil
import time
import urllib.error
import urllib.request
import uuid
import wave
from collections import deque
from pathlib import Path
from typing import Any, Awaitable, Callable

logger = logging.getLogger("ecosync.ai")

DEFAULT_MODEL = "gemini-3.5-flash-lite"
DEFAULT_VOICE = "ru-RU-SvetlanaNeural"
MALE_VOICES = {"Puck", "Charon", "Fenrir", "Orus", "ru-RU-DmitryNeural"}
EDGE_VOICE_PRESETS: dict[str, tuple[str, str, str]] = {
    "ru-RU-SvetlanaNeural": ("ru-RU-SvetlanaNeural", "+0%", "+0Hz"),
    "ru-RU-SvetlanaNeural:fast": ("ru-RU-SvetlanaNeural", "+12%", "+2Hz"),
    "ru-RU-SvetlanaNeural:calm": ("ru-RU-SvetlanaNeural", "-6%", "-4Hz"),
    "ru-RU-DmitryNeural": ("ru-RU-DmitryNeural", "+0%", "+0Hz"),
    "ru-RU-DmitryNeural:fast": ("ru-RU-DmitryNeural", "+12%", "+2Hz"),
    "ru-RU-DmitryNeural:deep": ("ru-RU-DmitryNeural", "-5%", "-12Hz"),
}
FALLBACK_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-3-flash-preview",
    "gemini-2.5-flash",
]
MAX_HISTORY = 40
MAX_AUDIO_BYTES = 10 * 1024 * 1024  # 10 MB

GEMINI_TOOLS = [
    {
        "functionDeclarations": [
            {
                "name": "media_control",
                "description": "Полное управление плеерами ПК (YouTube, Яндекс Музыка, Spotify, VLC) и телефона: пауза, играть, следующий/предыдущий трек, перемотка вперёд/назад, переход на конкретную секунду (set_position), установка громкости ПК (system_volume), изменение громкости относительно текущей (volume_delta), выключение звука (mute).",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "action": {
                            "type": "STRING",
                            "description": "Действие: play_pause, play, pause, next, previous, seek_relative, set_position, system_volume, volume_delta, mute",
                        },
                        "target": {
                            "type": "STRING",
                            "description": "Устройство: pc (по умолчанию) или phone",
                        },
                        "player_name": {
                            "type": "STRING",
                            "description": "Необязательное имя плеера (например YouTube, Яндекс Музыка, Firefox, Spotify)",
                        },
                        "player_number": {
                            "type": "INTEGER",
                            "description": "Номер плеера из списка (1, 2, 3...). Используй, если пользователь назвал плеер по номеру (например «первый», «2-й», «третий»).",
                        },
                        "value": {
                            "type": "NUMBER",
                            "description": "Число: для system_volume — 0..100%; для volume_delta — например +10 или -15; для seek_relative — секунды (+10 / -10); для set_position — секунда трека (например 90 для 1:30, 0 для начала)",
                        },
                    },
                    "required": ["action"],
                },
            },
            {
                "name": "transfer_headphones",
                "description": "Перекинуть, подключить или отключить Bluetooth-наушники (JBL Tune 770NC, Galaxy Buds 2 и др.) между ПК и телефоном.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "direction": {
                            "type": "STRING",
                            "description": "to_pc (на ПК), to_phone (на телефон), connect (подключить к ПК), disconnect (отключить от ПК)",
                        },
                        "device_name": {
                            "type": "STRING",
                            "description": "Часть названия наушников (например JBL или Buds). Если не указано, берутся активные или первые.",
                        },
                    },
                    "required": ["direction"],
                },
            },
            {
                "name": "handoff_media",
                "description": "Перекинуть одновременно и активный плеер (видео/музыку), и наушники между ПК и телефоном.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "target": {
                            "type": "STRING",
                            "description": "Куда перекинуть: phone (с ПК на телефон) или pc (с телефона на ПК)",
                        },
                        "player_number": {
                            "type": "INTEGER",
                            "description": "Необязательный номер плеера из списка (1, 2, 3...), который нужно перекинуть.",
                        },
                    },
                    "required": ["target"],
                },
            },
            {
                "name": "open_url",
                "description": "Открыть http/https ссылку (YouTube, Яндекс Музыка, сайт) на ПК или на телефоне.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "url": {"type": "STRING", "description": "Полная ссылка https://..."},
                        "target": {"type": "STRING", "description": "pc или phone"},
                    },
                    "required": ["url"],
                },
            },
            {
                "name": "send_clipboard",
                "description": "Отправить текст в общий синхронизированный буфер обмена ПК и телефона.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "text": {"type": "STRING", "description": "Текст для копирования в общий буфер"},
                    },
                    "required": ["text"],
                },
            },
            {
                "name": "attach_file",
                "description": "Прикрепить файл в раздел передачи файлов EcoSync: либо из системного буфера обмена ПК (source='clipboard'), либо по пути/имени в ~/Downloads или ~/Desktop (path).",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "source": {
                            "type": "STRING",
                            "description": "clipboard (из буфера обмена ПК) или path (по пути/имени файла на ПК)",
                        },
                        "path": {
                            "type": "STRING",
                            "description": "Путь к файлу или имя файла (например ~/Downloads/doc.pdf или report.pdf)",
                        },
                    },
                },
            },
            {
                "name": "copy_attached_file",
                "description": "Скопировать уже прикреплённый файл из EcoSync в системный буфер обмена ПК (для Ctrl+V).",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "file_name": {
                            "type": "STRING",
                            "description": "Имя или часть имени файла (если пусто — берётся последний прикреплённый файл)",
                        },
                    },
                },
            },
            {
                "name": "delete_attached_file",
                "description": "Удалить файл(ы) из поля передачи файлов EcoSync (один конкретный файл, последний прикреплённый или очистить все сразу).",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "file_name": {
                            "type": "STRING",
                            "description": "Имя или часть имени файла для удаления. Если пусто и delete_all=false — удаляется последний прикреплённый файл.",
                        },
                        "delete_all": {
                            "type": "BOOLEAN",
                            "description": "true — удалить вообще все прикреплённые файлы из поля передачи файлов.",
                        },
                    },
                },
            },
        ]
    }
]


class EcoAiAssistant:
    """Gemini-powered synchronized AI assistant with EcoSync tool execution."""

    def __init__(
        self,
        config_path: Path,
        context_provider: Callable[[], Awaitable[str]],
        tool_executor: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]],
    ) -> None:
        self._config_path = config_path
        self._context_provider = context_provider
        self._tool_executor = tool_executor
        self._api_key: str = ""
        self._model: str = DEFAULT_MODEL
        self._voice: str = DEFAULT_VOICE
        self._fish_api_key: str = ""
        self._fish_voice_id: str = ""
        self._messages: deque[dict[str, Any]] = deque(maxlen=MAX_HISTORY)
        self._lock = asyncio.Lock()
        self._load_config()

    def _load_config(self) -> None:
        env_key = os.environ.get("ECOSYNC_GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY") or ""
        if env_key:
            self._api_key = env_key.strip()
        env_fish = os.environ.get("ECOSYNC_FISH_API_KEY") or os.environ.get("FISH_API_KEY") or ""
        if env_fish:
            self._fish_api_key = env_fish.strip()
        if self._config_path.exists():
            try:
                raw = json.loads(self._config_path.read_text(encoding="utf-8"))
                if raw.get("api_key"):
                    self._api_key = str(raw["api_key"]).strip()
                if raw.get("model"):
                    loaded_model = str(raw["model"]).strip().removeprefix("models/")
                    if loaded_model == "gemini-2.5-flash":
                        loaded_model = DEFAULT_MODEL
                    self._model = loaded_model or DEFAULT_MODEL
                if raw.get("voice"):
                    self._voice = str(raw["voice"]).strip() or DEFAULT_VOICE
                if raw.get("fish_api_key"):
                    self._fish_api_key = str(raw["fish_api_key"]).strip()
                if raw.get("fish_voice_id"):
                    self._fish_voice_id = str(raw["fish_voice_id"]).strip()
            except Exception as exc:
                logger.warning("Failed to load AI config: %s", exc)

    def _save_config(self) -> None:
        self._config_path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "api_key": self._api_key,
            "model": self._model,
            "voice": self._voice,
            "fish_api_key": self._fish_api_key,
            "fish_voice_id": self._fish_voice_id,
        }
        self._config_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    @property
    def is_configured(self) -> bool:
        return bool(self._api_key)

    def configure(
        self,
        api_key: str | None = None,
        model: str | None = None,
        voice: str | None = None,
        fish_api_key: str | None = None,
        fish_voice_id: str | None = None,
    ) -> dict[str, Any]:
        if api_key is not None and api_key.strip():
            self._api_key = api_key.strip()
        if model is not None and model.strip():
            self._model = model.strip().removeprefix("models/")
        if voice is not None and voice.strip():
            self._voice = voice.strip()
        if fish_api_key is not None and fish_api_key.strip():
            self._fish_api_key = fish_api_key.strip()
        if fish_voice_id is not None:
            raw_vid = fish_voice_id.strip()
            # Allow pasting full URL like https://fish.audio/m/abc123/ -> extract abc123
            if "/m/" in raw_vid:
                raw_vid = raw_vid.split("/m/", 1)[1].strip("/").split("/")[0].split("?")[0]
            if raw_vid:
                self._fish_voice_id = raw_vid
        self._save_config()
        return self.get_public_state()

    def clear_history(self) -> dict[str, Any]:
        self._messages.clear()
        return self.get_public_state()

    def list_local_piper_voices(self) -> list[dict[str, str]]:
        model_dir = Path.home() / ".local" / "share" / "ecosync" / "piper"
        if not model_dir.exists():
            return []
        result: list[dict[str, str]] = []
        for onnx in sorted(model_dir.glob("*.onnx")):
            stem = onnx.stem
            low = stem.lower()
            if "irina" in low or "dmitri" in low:
                continue
            label = "Джарвис · локальный" if "jarvis" in low else f"{stem} · локальный"
            result.append({"id": f"piper:{onnx.name}", "label": label})
        return result

    def get_public_state(self) -> dict[str, Any]:
        return {
            "configured": self.is_configured,
            "model": self._model,
            "voice": self._voice,
            "fish_configured": bool(self._fish_api_key and self._fish_voice_id),
            "fish_voice_id": self._fish_voice_id,
            "custom_voices": self.list_local_piper_voices(),
            "messages": list(self._messages),
        }

    def _append_msg(
        self,
        role: str,
        text: str,
        source: str,
        actions: list[str] | None = None,
    ) -> dict[str, Any]:
        msg = {
            "id": uuid.uuid4().hex[:10],
            "role": role,
            "text": text,
            "source": source,
            "actions": actions or [],
            "timestamp": time.time(),
        }
        self._messages.append(msg)
        return msg

    def _call_gemini_sync(self, body: dict[str, Any]) -> dict[str, Any]:
        models_to_try: list[str] = [self._model]
        for m in FALLBACK_MODELS:
            if m not in models_to_try:
                models_to_try.append(m)

        data = json.dumps(body).encode("utf-8")
        last_error: Exception | None = None

        for idx, model_name in enumerate(models_to_try):
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model_name}:generateContent?key={self._api_key}"
            )
            # Retry the primary model once on transient 503 before trying fallbacks
            attempts = 2 if idx == 0 else 1
            for attempt in range(attempts):
                req = urllib.request.Request(
                    url,
                    data=data,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=35) as resp:
                        return json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as exc:
                    err_body = exc.read().decode("utf-8", errors="ignore")
                    detail = err_body
                    try:
                        parsed = json.loads(err_body)
                        detail = parsed.get("error", {}).get("message") or err_body
                    except Exception:
                        pass
                    last_error = RuntimeError(f"Gemini API HTTP {exc.code} ({model_name}): {detail}")
                    if exc.code in (503, 429):
                        if attempt + 1 < attempts:
                            time.sleep(1.5)
                            continue
                        # Try next fallback model
                        break
                    if exc.code == 404:
                        # Model unavailable for this key -> try next fallback model
                        break
                    raise last_error from exc
                except Exception as exc:
                    raise RuntimeError(f"Ошибка сети Gemini API: {exc}") from exc

        raise last_error or RuntimeError("Gemini API временно перегружен, попробуй чуть позже.")

    @staticmethod
    def _transliterate_latin_word(word: str) -> str:
        """Convert arbitrary English/Latin words to natural Russian phonetic spelling for Russian Piper TTS."""
        w = word.lower()
        # Multi-letter English phonetic patterns (order matters)
        rules = [
            ("tion", "шн"),
            ("sion", "жн"),
            ("ight", "айт"),
            ("ough", "оу"),
            ("eigh", "эй"),
            ("tch", "ч"),
            ("sch", "ш"),
            ("sh", "ш"),
            ("ch", "ч"),
            ("th", "з"),
            ("ph", "ф"),
            ("wh", "у"),
            ("ck", "к"),
            ("qu", "кв"),
            ("ee", "и"),
            ("oo", "у"),
            ("ea", "и"),
            ("ai", "эй"),
            ("ay", "эй"),
            ("ey", "эй"),
            ("oy", "ой"),
            ("oi", "ой"),
            ("ou", "ау"),
            ("ow", "оу"),
            ("au", "о"),
            ("aw", "о"),
            ("ng", "нг"),
            ("kn", "н"),
            ("wr", "р"),
            ("ce", "се"),
            ("ci", "си"),
            ("cy", "сай"),
            ("ge", "дже"),
            ("gi", "джи"),
            ("gy", "джи"),
        ]
        for src, dst in rules:
            w = w.replace(src, dst)
        # Drop silent trailing 'e' on longer words (e.g. 'make' -> 'мэйк', 'code' -> 'код')
        if len(w) > 3 and w.endswith("e"):
            w = w[:-1]
        char_map = {
            "a": "а", "b": "б", "c": "к", "d": "д", "e": "е",
            "f": "ф", "g": "г", "h": "х", "i": "и", "j": "дж",
            "k": "к", "l": "л", "m": "м", "n": "н", "o": "о",
            "p": "п", "q": "к", "r": "р", "s": "с", "t": "т",
            "u": "у", "v": "в", "w": "в", "x": "кс", "y": "й",
            "z": "з",
        }
        return "".join(char_map.get(ch, ch) for ch in w)

    @classmethod
    def _clean_for_tts(cls, text: str) -> str:
        cleaned = re.sub(r"```[\s\S]*?```", " ", text)
        cleaned = re.sub(r"[`*_#>]", "", cleaned)
        cleaned = re.sub(r"https?://\S+", "ссылка", cleaned)
        # Keep original English in chat UI, but pronounce common tech/brand terms naturally for Russian TTS
        replacements = [
            (r"\bYouTube\b", "Ютуб"),
            (r"\bYandex\b", "Яндекс"),
            (r"\bEcoSync\b", "ЭкоСинк"),
            (r"\bJBL\b", "Джей Би Эль"),
            (r"\bTune\s*770\s*NC\b", "Тьюн семьсот семьдесят"),
            (r"\bGalaxy\s*Buds\s*2\b", "Гэлакси Бадс два"),
            (r"\bGalaxy\s*Buds\b", "Гэлакси Бадс"),
            (r"\bSpotify\b", "Спотифай"),
            (r"\bFirefox\b", "Файрфокс"),
            (r"\bChrome\b", "Хром"),
            (r"\bGoogle\b", "Гугл"),
            (r"\bColab\b", "Колаб"),
            (r"\bKaggle\b", "Кэгл"),
            (r"\bLinux\s*Mint\b", "Линукс Минт"),
            (r"\bLinux\b", "Линукс"),
            (r"\bWindows\b", "Виндовс"),
            (r"\bAndroid\b", "Андроид"),
            (r"\bPython\b", "Пайтон"),
            (r"\bGitHub\b", "ГитХаб"),
            (r"\bDiscord\b", "Дискорд"),
            (r"\bWhatsApp\b", "Вотсап"),
            (r"\bTelegram\b", "Телеграм"),
            (r"\bSteam\b", "Стим"),
            (r"\bBluetooth\b", "Блютуз"),
            (r"\bWi-?Fi\b", "Вай-Фай"),
            (r"\bGemini\b", "Джемини"),
            (r"\bJarvis\b", "Джарвис"),
            (r"\bPiper\b", "Пайпер"),
            (r"\bFish\s*Audio\b", "Фиш Аудио"),
            (r"\bMute\b", "мьют"),
            (r"\bPlay\b", "плей"),
            (r"\bPause\b", "пауза"),
            (r"\bNext\b", "некст"),
            (r"\bAPI\b", "эй пи ай"),
            (r"\bGPU\b", "джи пи ю"),
            (r"\bCPU\b", "си пи ю"),
            (r"\bONNX\b", "он икс"),
            (r"\bPDF\b", "пэ дэ эф"),
            (r"\bMP3\b", "эм пэ три"),
            (r"\bWAV\b", "вав"),
            (r"\bVLC\b", "вэ эл си"),
            (r"\bOK\b", "окей"),
        ]
        for pattern, repl in replacements:
            cleaned = re.sub(pattern, repl, cleaned, flags=re.IGNORECASE)
        # Auto-transliterate any remaining Latin words so Russian Piper never spells them out awkwardly
        cleaned = re.sub(r"\b[A-Za-z]{2,}\b", lambda m: cls._transliterate_latin_word(m.group(0)), cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        return cleaned[:1200]

    async def _polish_jarvis_wav(self, wav_bytes: bytes) -> bytes:
        """Apply a subtle ~20ms cinema EQ polish (warmer low-mids, less high-freq harshness) via ffmpeg."""
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            return wav_bytes
        try:
            proc = await asyncio.create_subprocess_exec(
                ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "wav",
                "-i",
                "pipe:0",
                "-af",
                "highpass=f=75,lowpass=f=7200,equalizer=f=180:width_type=o:width=1.2:g=2.2,equalizer=f=3200:width_type=o:width=1.0:g=-1.5",
                "-f",
                "wav",
                "pipe:1",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await asyncio.wait_for(proc.communicate(wav_bytes), timeout=5)
            if proc.returncode == 0 and len(out) > 100:
                return out
        except Exception:
            pass
        return wav_bytes

    @staticmethod
    def _pcm_to_wav(pcm_bytes: bytes, sample_rate: int = 24000) -> bytes:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(pcm_bytes)
        return buf.getvalue()

    async def synthesize_speech(self, text: str, voice: str = "") -> tuple[bytes, str]:
        """Synthesize natural Russian speech: Fish Audio (if selected) -> local Piper -> gTTS -> Gemini TTS -> edge-tts."""
        chosen_voice = voice.strip() or self._voice or DEFAULT_VOICE
        clean = self._clean_for_tts(text)
        if not clean:
            raise RuntimeError("Пустой текст для озвучки")

        # 0. Fish Audio API (fast balanced latency MP3 with custom voice reference_id, e.g. Jarvis)
        if chosen_voice == "fish":
            if not self._fish_api_key:
                raise RuntimeError("Укажи Fish Audio API-ключ в «Ключ API»")
            if not self._fish_voice_id:
                raise RuntimeError("Укажи Voice ID (или ссылку на голос) Fish Audio в «Ключ API»")

            def _fish_tts_sync() -> bytes:
                payload = {
                    "text": clean,
                    "reference_id": self._fish_voice_id,
                    "format": "mp3",
                    "mp3_bitrate": 128,
                    "latency": "balanced",
                }
                data = json.dumps(payload).encode("utf-8")
                last_err: Exception | None = None
                for fish_model in ("s1", "speech-1.6"):
                    req = urllib.request.Request(
                        "https://api.fish.audio/v1/tts",
                        data=data,
                        headers={
                            "Authorization": f"Bearer {self._fish_api_key}",
                            "Content-Type": "application/json",
                            "model": fish_model,
                        },
                        method="POST",
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=25) as resp:
                            return resp.read()
                    except urllib.error.HTTPError as exc:
                        err_body = exc.read().decode("utf-8", errors="ignore")
                        last_err = RuntimeError(f"Fish Audio HTTP {exc.code}: {err_body[:160]}")
                        if exc.code in (400, 404) and fish_model == "s1":
                            continue
                        raise last_err from exc
                    except Exception as exc:
                        raise RuntimeError(f"Fish Audio ошибка сети: {exc}") from exc
                raise last_err or RuntimeError("Fish Audio не вернул аудио")

            mp3_bytes = await asyncio.to_thread(_fish_tts_sync)
            if mp3_bytes:
                return mp3_bytes, "audio/mpeg"
            raise RuntimeError("Fish Audio вернул пустой ответ")

        # 1. Local offline neural Russian TTS via piper (fastest, 0 quota, 100% offline!)
        piper_bin = shutil.which("piper")
        if not piper_bin:
            local_piper = Path.home() / ".local" / "bin" / "piper"
            if local_piper.exists():
                piper_bin = str(local_piper)
        model_dir = Path.home() / ".local" / "share" / "ecosync" / "piper"
        onnx_files = sorted(model_dir.glob("*.onnx")) if model_dir.exists() else []
        if onnx_files:
            chosen_onnx = None
            if chosen_voice.startswith("piper:"):
                exact = model_dir / chosen_voice.removeprefix("piper:")
                if exact.exists():
                    chosen_onnx = exact
            if chosen_onnx is None:
                if "jarvis" in chosen_voice.lower():
                    chosen_onnx = next((p for p in onnx_files if "jarvis" in p.name.lower()), None)
            if chosen_onnx is None:
                is_male = chosen_voice in MALE_VOICES or "dmitr" in chosen_voice.lower()
                preferred = "dmitri" if is_male else "irina"
                chosen_onnx = next((p for p in onnx_files if preferred in p.name.lower()), None) or onnx_files[0]

            # Read exact sample_rate from .onnx.json (16000 or 22050 Hz) so voice speed is always accurate
            sample_rate = 22050
            json_cfg = Path(str(chosen_onnx) + ".json")
            if json_cfg.exists():
                try:
                    meta = json.loads(json_cfg.read_text(encoding="utf-8"))
                    sr = meta.get("audio", {}).get("sample_rate")
                    if sr:
                        sample_rate = int(sr)
                except Exception:
                    pass

            is_jarvis = "jarvis" in chosen_onnx.name.lower()
            length_scale = "0.88" if ":fast" in chosen_voice else "1.10" if (":calm" in chosen_voice or ":deep" in chosen_voice) else "1.0"
            piper_err = ""
            if piper_bin:
                try:
                    cmd = [piper_bin, "--model", str(chosen_onnx), "--output-raw"]
                    if length_scale != "1.0":
                        cmd.extend(["--length-scale", length_scale])
                    if is_jarvis:
                        cmd.extend(["--noise-scale", "0.45", "--noise-w-scale", "0.6"])
                    proc = await asyncio.create_subprocess_exec(
                        *cmd,
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )
                    pcm_out, err_out = await asyncio.wait_for(proc.communicate(clean.encode("utf-8")), timeout=20)
                    if proc.returncode == 0 and pcm_out:
                        wav_data = self._pcm_to_wav(pcm_out, sample_rate=sample_rate)
                        if is_jarvis:
                            wav_data = await self._polish_jarvis_wav(wav_data)
                        return wav_data, "audio/wav"
                    piper_err = err_out.decode("utf-8", errors="ignore").strip() or f"exit {proc.returncode}"
                    logger.warning("piper CLI TTS failed (%s): %s", chosen_onnx.name, piper_err)
                except Exception as exc:
                    piper_err = str(exc)
                    logger.warning("piper CLI TTS failed: %s", exc)

            # Fallback to Python PiperVoice if CLI wasn't found or failed
            try:
                from piper.voice import PiperVoice  # type: ignore

                def _piper_py_sync() -> bytes:
                    v = PiperVoice.load(str(chosen_onnx))
                    buf = io.BytesIO()
                    with wave.open(buf, "wb") as wf:
                        v.synthesize(clean, wf)
                    return buf.getvalue()

                wav_out = await asyncio.to_thread(_piper_py_sync)
                if wav_out:
                    return wav_out, "audio/wav"
            except Exception as exc:
                if not piper_err:
                    piper_err = str(exc)
                logger.warning("piper Python TTS failed: %s", exc)

            if chosen_voice.startswith("piper:"):
                raise RuntimeError(f"Piper ошибка ({chosen_onnx.name}): {piper_err[:140]}")

        # 2. Fast, free Russian TTS via gTTS (no API key, no daily quota!)
        try:
            from gtts import gTTS  # type: ignore

            def _gtts_sync() -> bytes:
                buf = io.BytesIO()
                gTTS(text=clean, lang="ru", slow=False).write_to_fp(buf)
                return buf.getvalue()

            mp3_bytes = await asyncio.to_thread(_gtts_sync)
            if mp3_bytes:
                return mp3_bytes, "audio/mpeg"
        except ImportError:
            pass
        except Exception as exc:
            logger.warning("gTTS failed, trying Gemini TTS: %s", exc)

        gemini_voice_map = {
            "ru-RU-SvetlanaNeural": "Kore",
            "ru-RU-SvetlanaNeural:fast": "Leda",
            "ru-RU-SvetlanaNeural:calm": "Aoede",
            "ru-RU-DmitryNeural": "Puck",
            "ru-RU-DmitryNeural:fast": "Fenrir",
            "ru-RU-DmitryNeural:deep": "Charon",
        }
        gemini_voice = gemini_voice_map.get(
            chosen_voice,
            chosen_voice if chosen_voice in {"Kore", "Aoede", "Leda", "Zephyr", "Puck", "Charon", "Fenrir", "Orus"} else "Kore",
        )

        # 3. Gemini native neural TTS
        gemini_err = ""
        if self.is_configured:
            def _gemini_tts_sync() -> tuple[bytes, str]:
                body = {
                    "contents": [{"parts": [{"text": clean}]}],
                    "generationConfig": {
                        "responseModalities": ["AUDIO"],
                        "speechConfig": {
                            "voiceConfig": {
                                "prebuiltVoiceConfig": {"voiceName": gemini_voice},
                            }
                        },
                    },
                }
                data = json.dumps(body).encode("utf-8")
                tts_models = ["gemini-2.5-flash-preview-tts", "gemini-2.5-pro-preview-tts"]
                last_err: Exception | None = None
                for m_name in tts_models:
                    url = (
                        "https://generativelanguage.googleapis.com/v1beta/models/"
                        f"{m_name}:generateContent?key={self._api_key}"
                    )
                    for attempt in range(2):
                        req = urllib.request.Request(
                            url,
                            data=data,
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        try:
                            with urllib.request.urlopen(req, timeout=25) as resp:
                                parsed = json.loads(resp.read().decode("utf-8"))
                            parts = (
                                (parsed.get("candidates") or [{}])[0]
                                .get("content", {})
                                .get("parts")
                                or []
                            )
                            for p in parts:
                                inline = p.get("inlineData") or {}
                                b64 = inline.get("data")
                                if b64:
                                    raw = base64.b64decode(b64)
                                    mime = str(inline.get("mimeType") or "audio/L16;rate=24000")
                                    if "pcm" in mime.lower() or "l16" in mime.lower():
                                        m = re.search(r"rate=(\d+)", mime)
                                        rate = int(m.group(1)) if m else 24000
                                        return self._pcm_to_wav(raw, rate), "audio/wav"
                                    return raw, mime
                        except urllib.error.HTTPError as exc:
                            err_body = exc.read().decode("utf-8", errors="ignore")
                            last_err = RuntimeError(f"Gemini TTS HTTP {exc.code} ({m_name}): {err_body[:160]}")
                            if exc.code in (503, 429) and attempt == 0:
                                time.sleep(0.8)
                                continue
                            break
                        except Exception as exc:
                            last_err = RuntimeError(f"Gemini TTS error: {exc}")
                            break
                raise last_err or RuntimeError("Gemini TTS не вернул аудио")

            try:
                return await asyncio.to_thread(_gemini_tts_sync)
            except Exception as exc:
                gemini_err = str(exc)
                logger.warning("Gemini TTS failed, trying edge-tts fallback: %s", exc)

        # 4. Fallback: edge-tts (if installed and reachable)
        try:
            import edge_tts  # type: ignore

            if chosen_voice in EDGE_VOICE_PRESETS:
                edge_voice, rate, pitch = EDGE_VOICE_PRESETS[chosen_voice]
            elif chosen_voice in MALE_VOICES:
                edge_voice, rate, pitch = ("ru-RU-DmitryNeural", "+0%", "+0Hz")
            else:
                edge_voice, rate, pitch = ("ru-RU-SvetlanaNeural", "+0%", "+0Hz")
            proxy_url = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or None
            comm = edge_tts.Communicate(clean, voice=edge_voice, rate=rate, pitch=pitch, proxy=proxy_url)
            chunks: list[bytes] = []
            async for chunk in comm.stream():
                if chunk.get("type") == "audio":
                    chunks.append(chunk["data"])
            if chunks:
                return b"".join(chunks), "audio/mpeg"
        except Exception as exc:
            raise RuntimeError(gemini_err or str(exc)) from exc

        raise RuntimeError(gemini_err or "Не удалось синтезировать речь")

    def _build_gemini_history(self) -> list[dict[str, Any]]:
        contents: list[dict[str, Any]] = []
        # Include last 12 turns for fast, relevant context
        for m in list(self._messages)[-12:]:
            role = "user" if m["role"] == "user" else "model"
            txt = m.get("text") or ""
            if m.get("actions"):
                txt += "\n[Выполненные действия: " + "; ".join(m["actions"]) + "]"
            if txt.strip():
                contents.append({"role": role, "parts": [{"text": txt}]})
        return contents

    async def process_request(
        self,
        text: str = "",
        source: str = "ПК",
        audio_bytes: bytes | None = None,
        audio_mime: str = "audio/webm",
        image_bytes: bytes | None = None,
        image_mime: str = "image/png",
        dialogue_mode: bool = False,
    ) -> dict[str, Any]:
        if not self.is_configured:
            return {
                "ok": False,
                "reply": "Сначала укажи Gemini API-ключ в настройках ИИ.",
                "actions": [],
                "state": self.get_public_state(),
            }

        async with self._lock:
            live_ctx = await self._context_provider()
            dialogue_hint = (
                " Сейчас включён живой голосовой диалог: отвечай максимально естественно, "
                "разговорно и лаконично (1-3 коротких предложения без списков и markdown), "
                "как живой собеседник."
                if dialogue_mode
                else ""
            )
            jarvis_hint = (
                " Если уместно, отвечай в спокойном, вежливом и собранном стиле Д.Ж.А.Р.В.И.С.а "
                "(можно обращаться «сэр»), но в тексте пиши нормальные названия на английском (YouTube, JBL, EcoSync и т.д.)."
                if "jarvis" in (self._voice or "").lower()
                else ""
            )
            system_text = (
                "Ты — встроенный голосовой и текстовый ИИ-ассистент экосистемы EcoSync "
                "(связка Linux Mint ПК и Android телефона). Отвечай кратко, живо и по-русски. "
                "Если пользователь просит что-то сделать с плеером, громкостью, наушниками, "
                "ссылками, буфером обмена или файлами — ОБЯЗАТЕЛЬНО вызывай соответствующие функции (tools), "
                "а затем кратко подтверди результат. Плееры пронумерованы (#1, #2, #3...): если пользователь "
                "называет плеер по номеру (первый, второй, 3-й), передавай player_number. Если передано голосовое сообщение — выполни просьбу "
                f"и коротко ответь, что сделано.{jarvis_hint}{dialogue_hint}\n\n"
                f"Текущее состояние EcoSync:\n{live_ctx}"
            )

            contents = self._build_gemini_history()

            user_parts: list[dict[str, Any]] = []
            display_user_text = text.strip()
            if audio_bytes:
                user_parts.append(
                    {
                        "inlineData": {
                            "mimeType": audio_mime or "audio/webm",
                            "data": base64.b64encode(audio_bytes).decode("ascii"),
                        }
                    }
                )
                if not display_user_text:
                    display_user_text = "🎙️ Голосовая команда"
                    user_parts.append(
                        {
                            "text": "Прослушай голосовую команду пользователя и выполни её (или ответь на вопрос)."
                        }
                    )
            if image_bytes:
                user_parts.append(
                    {
                        "inlineData": {
                            "mimeType": image_mime or "image/png",
                            "data": base64.b64encode(image_bytes).decode("ascii"),
                        }
                    }
                )
            if text.strip():
                user_parts.append({"text": text.strip()})

            if not user_parts:
                return {
                    "ok": False,
                    "reply": "Пустой запрос",
                    "actions": [],
                    "state": self.get_public_state(),
                }

            self._append_msg("user", display_user_text, source)
            contents.append({"role": "user", "parts": user_parts})

            executed_actions: list[str] = []
            final_reply = ""

            try:
                for _ in range(4):
                    gen_cfg: dict[str, Any] = {"temperature": 0.4}
                    req_body = {
                        "systemInstruction": {"parts": [{"text": system_text}]},
                        "contents": contents,
                        "tools": GEMINI_TOOLS,
                        "generationConfig": gen_cfg,
                    }
                    resp = await asyncio.to_thread(self._call_gemini_sync, req_body)
                    candidates = resp.get("candidates") or []
                    if not candidates:
                        final_reply = "Gemini не вернул ответ."
                        break

                    model_content = candidates[0].get("content") or {}
                    parts = model_content.get("parts") or []
                    contents.append({"role": "model", "parts": parts})

                    fn_calls = [p["functionCall"] for p in parts if "functionCall" in p]
                    text_parts = [p.get("text", "") for p in parts if p.get("text")]

                    if not fn_calls:
                        final_reply = "\n".join(text_parts).strip()
                        break

                    fn_response_parts: list[dict[str, Any]] = []
                    for fc in fn_calls:
                        fname = str(fc.get("name") or "")
                        fargs = fc.get("args") or {}
                        try:
                            res = await self._tool_executor(fname, fargs)
                        except Exception as exc:
                            res = {"ok": False, "message": str(exc)}
                        summary = str(res.get("summary") or res.get("message") or fname)
                        executed_actions.append(summary)
                        fn_response_parts.append(
                            {
                                "functionResponse": {
                                    "name": fname,
                                    "response": res,
                                }
                            }
                        )

                    contents.append({"role": "user", "parts": fn_response_parts})

                if not final_reply:
                    final_reply = "Готово: " + ", ".join(executed_actions) if executed_actions else "Готово."

                self._append_msg("assistant", final_reply, "Gemini", executed_actions)
                return {
                    "ok": True,
                    "reply": final_reply,
                    "actions": executed_actions,
                    "state": self.get_public_state(),
                }
            except Exception as exc:
                err_text = str(exc)
                logger.warning("Gemini request failed: %s", err_text)
                self._append_msg("assistant", f"Ошибка: {err_text}", "Gemini")
                return {
                    "ok": False,
                    "reply": err_text,
                    "actions": executed_actions,
                    "state": self.get_public_state(),
                }
