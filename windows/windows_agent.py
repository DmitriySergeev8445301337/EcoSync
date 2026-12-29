from __future__ import annotations

import argparse
import asyncio
import ctypes
import hashlib
import io
import json
import logging
import os
import platform
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

import websockets

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("ecosync.windows")

DISCOVERY_PORT = 8766
DEFAULT_HTTP_PORT = 8765
CONFIG_PATH = Path(os.environ.get("APPDATA") or Path.home()) / "EcoSync" / "windows_agent.json"


def _load_saved_host() -> str:
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            return str(data.get("host_ip") or "").strip()
        except Exception:
            pass
    return ""


def _save_host(ip: str) -> None:
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps({"host_ip": ip}, indent=2), encoding="utf-8")
    except Exception:
        pass


# --- Windows Native Clipboard (Text + Image CF_DIB via ctypes, no pywin32 needed) ---
def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_win_clipboard_image() -> bytes | None:
    try:
        from PIL import Image, ImageGrab  # type: ignore

        grabbed = ImageGrab.grabclipboard()
        if isinstance(grabbed, Image.Image):
            buf = io.BytesIO()
            grabbed.save(buf, format="PNG")
            return buf.getvalue()
    except Exception:
        pass
    return None


def _write_win_clipboard_image(png_bytes: bytes) -> bool:
    if sys.platform != "win32":
        return False
    try:
        from PIL import Image  # type: ignore

        img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
        bmp_buf = io.BytesIO()
        img.save(bmp_buf, format="BMP")
        dib_data = bmp_buf.getvalue()[14:]  # Strip 14-byte BITMAPFILEHEADER -> pure CF_DIB

        CF_DIB = 8
        GMEM_MOVEABLE = 0x0002

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]

        if not user32.OpenClipboard(0):
            return False
        try:
            user32.EmptyClipboard()
            h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(dib_data))
            if not h_mem:
                return False
            ptr = kernel32.GlobalLock(h_mem)
            ctypes.memmove(ptr, dib_data, len(dib_data))
            kernel32.GlobalUnlock(h_mem)
            user32.SetClipboardData(CF_DIB, h_mem)
            return True
        finally:
            user32.CloseClipboard()
    except Exception as exc:
        logger.debug("Failed to write CF_DIB to Windows clipboard: %s", exc)
        return False


def _read_win_clipboard_text() -> str:
    try:
        import pyperclip  # type: ignore

        return str(pyperclip.paste() or "")
    except Exception:
        return ""


def _write_win_clipboard_text(text: str) -> None:
    try:
        import pyperclip  # type: ignore

        pyperclip.copy(text)
    except Exception:
        pass


# --- Windows Media Controls (WinRT GSMTC + Virtual Media Keys fallback) ---
def _send_media_key_fallback(action: str) -> bool:
    if sys.platform != "win32":
        return False
    vk_map = {
        "play_pause": 0xB3,  # VK_MEDIA_PLAY_PAUSE
        "play": 0xB3,
        "pause": 0xB3,
        "next": 0xB0,        # VK_MEDIA_NEXT_TRACK
        "previous": 0xB1,    # VK_MEDIA_PREV_TRACK
        "mute": 0xAD,        # VK_VOLUME_MUTE
    }
    vk = vk_map.get(action)
    if not vk:
        return False
    try:
        user32 = ctypes.windll.user32
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, 2, 0)  # KEYEVENTF_KEYUP
        return True
    except Exception:
        return False


async def _get_windows_players() -> list[dict[str, Any]]:
    try:
        from winrt.windows.media.control import (  # type: ignore
            GlobalSystemMediaTransportControlsSessionManager as SessionManager,
            GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
        )

        mgr = await SessionManager.request_async()
        sessions = mgr.get_sessions()
        players: list[dict[str, Any]] = []
        for s in sessions:
            try:
                app_id = str(s.source_app_user_model_id or "Windows")
                info = await s.try_get_media_properties_async()
                pb = s.get_playback_info()
                tl = s.get_timeline_properties()

                st_val = pb.playback_status if pb else None
                status = (
                    "Playing"
                    if st_val == PlaybackStatus.PLAYING
                    else "Paused"
                    if st_val == PlaybackStatus.PAUSED
                    else "Stopped"
                )
                title = (str(info.title or "").strip() if info else "") or "Без названия"
                artist = str(info.artist or "").strip() if info else ""

                low = app_id.lower()
                if "firefox" in low or "chrome" in low or "edge" in low or "opera" in low:
                    name = "YouTube / Браузер"
                elif "yandex" in low:
                    name = "Яндекс Музыка"
                elif "spotify" in low:
                    name = "Spotify"
                elif "vlc" in low:
                    name = "VLC"
                else:
                    name = app_id.split("!")[-1].replace(".exe", "")[:24] or "Windows"

                length_ms = int(tl.end_time.total_seconds() * 1000) if (tl and tl.end_time) else 0
                pos_ms = int(tl.position.total_seconds() * 1000) if (tl and tl.position) else 0

                players.append(
                    {
                        "player_id": app_id,
                        "name": name,
                        "status": status,
                        "title": title,
                        "artist": artist,
                        "length_ms": max(0, length_ms),
                        "position_ms": max(0, pos_ms),
                    }
                )
            except Exception:
                continue
        players.sort(key=lambda x: x["player_id"].lower())
        return players
    except Exception:
        return []


async def _exec_windows_media(action: str, player_id: str = "", value: float | None = None) -> bool:
    try:
        from winrt.windows.media.control import (  # type: ignore
            GlobalSystemMediaTransportControlsSessionManager as SessionManager,
        )

        mgr = await SessionManager.request_async()
        sessions = list(mgr.get_sessions())
        target = None
        if player_id:
            target = next((s for s in sessions if str(s.source_app_user_model_id) == player_id), None)
        if target is None:
            target = mgr.get_current_session() or (sessions[0] if sessions else None)

        if target is not None:
            if action == "play_pause":
                return bool(await target.try_toggle_play_pause_async())
            if action == "play":
                return bool(await target.try_play_async())
            if action == "pause":
                return bool(await target.try_pause_async())
            if action == "next":
                return bool(await target.try_skip_next_async())
            if action == "previous":
                return bool(await target.try_skip_previous_async())
            if action == "set_position" and value is not None:
                # WinRT expects 100-nanosecond ticks
                ticks = max(0, int(float(value) * 10_000))
                return bool(await target.try_change_playback_position_async(ticks))
            if action == "seek_relative" and value is not None:
                tl = target.get_timeline_properties()
                cur_ms = int(tl.position.total_seconds() * 1000) if (tl and tl.position) else 0
                ticks = max(0, int((cur_ms + float(value) * 1000.0) * 10_000))
                return bool(await target.try_change_playback_position_async(ticks))
    except Exception as exc:
        logger.debug("WinRT media control fallback: %s", exc)

    return _send_media_key_fallback(action)


# --- Windows Bluetooth Audio Devices (PowerShell query, cached every 12s) ---
def _list_win_bluetooth_sync() -> list[dict[str, Any]]:
    if sys.platform != "win32":
        return []
    ps_cmd = (
        "Get-PnpDevice -Class Bluetooth | "
        "Where-Object { $_.FriendlyName -and $_.InstanceId -match 'DEV_([0-9A-F]{12})' } | "
        "Select-Object FriendlyName, Status, InstanceId | ConvertTo-Json -Compress"
    )
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            stderr=subprocess.DEVNULL,
            timeout=5,
        ).decode("utf-8", errors="ignore").strip()
        if not out:
            return []
        raw = json.loads(out)
        if isinstance(raw, dict):
            raw = [raw]
        seen: dict[str, dict[str, Any]] = {}
        for item in raw:
            name = str(item.get("FriendlyName") or "").strip()
            inst = str(item.get("InstanceId") or "")
            status = str(item.get("Status") or "")
            if not name or "DEV_" not in inst:
                continue
            raw_mac = inst.split("DEV_", 1)[1][:12].upper()
            if len(raw_mac) != 12:
                continue
            mac = ":".join(raw_mac[i : i + 2] for i in range(0, 12, 2))
            low = name.lower()
            if not any(k in low for k in ("jbl", "buds", "head", "airpod", "audio", "ear", "sony", "beats", "esp32")):
                continue
            seen[mac] = {
                "mac": mac,
                "name": name,
                "connected": status.upper() == "OK",
                "battery": None,
                "kind": "headphones",
            }
        return list(seen.values())
    except Exception:
        return []


# --- UDP Auto-Discovery of Linux Mint EcoSync Hub ---
async def _discover_hub_ip(timeout_sec: float = 5.0) -> str | None:
    def _listen_sync() -> str | None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("", DISCOVERY_PORT))
            sock.settimeout(timeout_sec)
            while True:
                data, addr = sock.recvfrom(4096)
                try:
                    msg = json.loads(data.decode("utf-8", errors="ignore"))
                    if msg.get("service") == "ecosync":
                        return addr[0]
                except Exception:
                    continue
        except socket.timeout:
            return None
        except OSError:
            return None
        finally:
            sock.close()

    return await asyncio.to_thread(_listen_sync)


class WindowsEcoSyncAgent:
    def __init__(self, host_ip: str, port: int = DEFAULT_HTTP_PORT, token: str = "") -> None:
        self.host_ip = host_ip
        self.port = port
        self.token = token
        self.hostname = platform.node() or "Windows-PC"
        self.device_id = f"windows-{self.hostname}"
        self.display_name = f"Win · {self.hostname}"
        self._last_clip_hash = ""
        self._last_img_hash = ""
        self._last_bt_check = 0.0
        self._cached_bt: list[dict[str, Any]] = []
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    @property
    def base_url(self) -> str:
        return f"http://{self.host_ip}:{self.port}"

    def _upload_image_sync(self, png_bytes: bytes) -> None:
        url = f"{self.base_url}/api/clipboard/image?sender={urllib.request.quote(self.display_name)}"
        headers = {"Content-Type": "image/png"}
        if self.token:
            headers["X-EcoSync-Token"] = self.token
        req = urllib.request.Request(url, data=png_bytes, headers=headers, method="POST")
        with self._opener.open(req, timeout=8) as resp:
            resp.read()

    def _download_image_sync(self) -> bytes | None:
        url = f"{self.base_url}/api/clipboard/image"
        headers = {"X-EcoSync-Token": self.token} if self.token else {}
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with self._opener.open(req, timeout=8) as resp:
                return resp.read()
        except Exception:
            return None

    async def _handle_remote_command(self, payload: dict[str, Any]) -> None:
        kind = str(payload.get("kind") or "")
        action = str(payload.get("action") or "")
        mac_or_id = str(payload.get("mac") or "")
        val = payload.get("value")
        num_val = float(val) if val is not None else None

        if kind == "media":
            await _exec_windows_media(action, mac_or_id, num_val)
        elif kind == "open_url" and mac_or_id.startswith(("http://", "https://")):
            webbrowser.open(mac_or_id)

    async def _clipboard_watcher(self, ws) -> None:
        while True:
            await asyncio.sleep(0.9)
            img = await asyncio.to_thread(_read_win_clipboard_image)
            if img:
                h = _sha256_bytes(img)
                if h != self._last_img_hash:
                    self._last_img_hash = h
                    try:
                        await asyncio.to_thread(self._upload_image_sync, img)
                        logger.info("Отправлено изображение из буфера Windows на Hub")
                    except Exception as exc:
                        logger.debug("Image upload error: %s", exc)
                continue

            txt = await asyncio.to_thread(_read_win_clipboard_text)
            if txt:
                h = _sha256_bytes(txt.encode("utf-8"))
                if h != self._last_clip_hash:
                    self._last_clip_hash = h
                    await ws.send(
                        json.dumps(
                            {
                                "type": "clipboard.update",
                                "payload": {"text": txt, "source_name": self.display_name},
                            }
                        )
                    )

    async def _state_publisher(self, ws) -> None:
        while True:
            players = await _get_windows_players()
            now = time.time()
            if now - self._last_bt_check > 12.0:
                self._last_bt_check = now
                self._cached_bt = await asyncio.to_thread(_list_win_bluetooth_sync)

            await ws.send(
                json.dumps(
                    {
                        "type": "remote.register",
                        "payload": {
                            "device_id": self.device_id,
                            "name": self.display_name,
                            "players": players,
                            "audio_devices": self._cached_bt,
                        },
                    }
                )
            )
            await asyncio.sleep(1.5)

    async def run_forever(self) -> None:
        q = f"?token={self.token}" if self.token else ""
        ws_url = f"ws://{self.host_ip}:{self.port}/ws{q}"
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            os.environ.pop(k, None)
        while True:
            try:
                logger.info("Подключаюсь к EcoSync Hub: %s", ws_url)
                async with websockets.connect(ws_url, ping_interval=15, ping_timeout=15, proxy=None) as ws:
                    logger.info("✅ Подключено к EcoSync Hub (%s)! Открывай панель: %s", self.host_ip, self.base_url)
                    pub_task = asyncio.create_task(self._state_publisher(ws))
                    clip_task = asyncio.create_task(self._clipboard_watcher(ws))
                    try:
                        async for raw in ws:
                            msg = json.loads(raw)
                            mtype = msg.get("type")
                            payload = msg.get("payload") or {}
                            if mtype == "remote.command":
                                asyncio.create_task(self._handle_remote_command(payload))
                            elif mtype == "clipboard.update":
                                src = str(payload.get("source_name") or "")
                                if src == self.display_name:
                                    continue
                                kind = str(payload.get("kind") or "text")
                                if kind == "image":
                                    img_bytes = await asyncio.to_thread(self._download_image_sync)
                                    if img_bytes:
                                        self._last_img_hash = _sha256_bytes(img_bytes)
                                        await asyncio.to_thread(_write_win_clipboard_image, img_bytes)
                                        logger.info("Получено изображение в буфер Windows (Ctrl+V)")
                                else:
                                    txt = str(payload.get("text") or "")
                                    if txt:
                                        self._last_clip_hash = _sha256_bytes(txt.encode("utf-8"))
                                        await asyncio.to_thread(_write_win_clipboard_text, txt)
                    finally:
                        pub_task.cancel()
                        clip_task.cancel()
            except Exception as exc:
                logger.warning("Нет связи с %s (%s). Повтор через 3 сек...", self.host_ip, exc)
                await asyncio.sleep(3.0)


async def main() -> None:
    parser = argparse.ArgumentParser(description="EcoSync Windows Agent")
    parser.add_argument("--host", default="", help="IP-адрес Linux Mint ноутбука с EcoSync")
    parser.add_argument("--port", type=int, default=DEFAULT_HTTP_PORT)
    parser.add_argument("--token", default="")
    args = parser.parse_args()

    host_ip = args.host.strip() or _load_saved_host()
    if not host_ip:
        logger.info("Ищу EcoSync Hub в локальной сети (UDP 8766)...")
        found = await _discover_hub_ip(timeout_sec=5.0)
        if found:
            host_ip = found
            logger.info("Найден EcoSync Hub: %s", host_ip)
        else:
            host_ip = input("Введи IP-адрес Linux Mint с EcoSync (например 192.168.1.61): ").strip()

    if not host_ip:
        logger.error("IP-адрес не указан.")
        return

    _save_host(host_ip)
    agent = WindowsEcoSyncAgent(host_ip=host_ip, port=args.port, token=args.token)
    await agent.run_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
