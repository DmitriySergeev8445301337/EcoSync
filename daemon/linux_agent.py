#!/usr/bin/env python3
"""EcoSync Linux Agent — connects a second Linux Mint PC to the main EcoSync Hub
so players, Bluetooth headphones, text+image clipboard, files, and AI chat are 100% unified!
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import os
import platform
import socket
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ecosync.bluetooth import BluetoothController
from ecosync.clipboard import ClipboardManager
from ecosync.media import MediaController
from ecosync.models import AudioCommand, MediaCommand

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("ecosync.linux_agent")

DISCOVERY_PORT = 8766
DEFAULT_HTTP_PORT = 8765
CONFIG_PATH = Path.home() / ".config" / "ecosync" / "linux_agent.json"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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
        except (socket.timeout, OSError):
            return None
        finally:
            sock.close()

    return await asyncio.to_thread(_listen_sync)


def _no_proxy_opener() -> urllib.request.OpenerDirector:
    """Bypass VPN HTTP/SOCKS proxies for local LAN requests to the Hub."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


class LinuxEcoSyncAgent:
    def __init__(self, host_ip: str, port: int = DEFAULT_HTTP_PORT, token: str = "") -> None:
        self.host_ip = host_ip
        self.port = port
        self.token = token
        self.hostname = platform.node() or "Linux-PC"
        self.device_id = f"linux-{self.hostname}"
        self.display_name = self.hostname
        self.media = MediaController()
        self.bt = BluetoothController(auth_token=token)
        self.clip = ClipboardManager(self.display_name)
        self._last_clip_hash = ""
        self._last_img_hash = ""
        self._opener = _no_proxy_opener()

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
            await self.media.execute(MediaCommand(action=action, player_id=mac_or_id, value=num_val))
        elif kind == "audio":
            if action == "release_to_pc":
                # Pause local players & disconnect headphones cleanly
                mstate = await self.media.get_state()
                for p in mstate.players:
                    if p.status == "Playing":
                        await self.media.execute(MediaCommand(player_id=p.player_id, action="pause"))
                if mac_or_id:
                    await self.bt.execute(AudioCommand(action="disconnect", mac=mac_or_id))
            elif mac_or_id and action in ("connect", "disconnect"):
                await self.bt.execute(AudioCommand(action=action, mac=mac_or_id))
        elif kind == "open_url" and mac_or_id.startswith(("http://", "https://")):
            await asyncio.create_subprocess_exec(
                "xdg-open",
                mac_or_id,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )

    async def _clipboard_watcher(self, ws) -> None:
        while True:
            await asyncio.sleep(0.9)
            targets = await self.clip._read_targets()
            if "text/uri-list" in targets or "x-special/gnome-copied-files" in targets:
                continue
            if "image/png" in targets:
                img = await self.clip._read_system_image()
                if img:
                    h = _sha256_bytes(img)
                    if h != self._last_img_hash:
                        self._last_img_hash = h
                        try:
                            await asyncio.to_thread(self._upload_image_sync, img)
                            logger.info("Отправлено изображение из буфера на Hub")
                        except Exception as exc:
                            logger.debug("Image upload error: %s", exc)
                continue

            txt = await self.clip._read_system_clipboard()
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
            mstate = await self.media.get_state()
            astate = await self.bt.get_state()
            players = [
                {
                    "player_id": p.player_id,
                    "name": p.name,
                    "status": p.status,
                    "title": p.title,
                    "artist": p.artist,
                    "length_ms": p.length_ms,
                    "position_ms": p.position_ms,
                    "art_url": p.art_url if p.art_url.startswith("http") else "",
                }
                for p in mstate.players
            ]
            audio_devices = [
                {
                    "mac": d.mac,
                    "name": d.name,
                    "connected": d.connected,
                    "battery": d.battery,
                    "kind": d.kind,
                }
                for d in astate.devices
            ]
            await ws.send(
                json.dumps(
                    {
                        "type": "remote.register",
                        "payload": {
                            "device_id": self.device_id,
                            "name": self.display_name,
                            "players": players,
                            "audio_devices": audio_devices,
                        },
                    }
                )
            )
            await asyncio.sleep(1.5)

    async def run_forever(self) -> None:
        q = f"?token={self.token}" if self.token else ""
        ws_url = f"ws://{self.host_ip}:{self.port}/ws{q}"
        # Ensure local LAN websocket bypasses VPN HTTP_PROXY/ALL_PROXY env vars!
        for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            os.environ.pop(k, None)

        while True:
            try:
                logger.info("Подключаюсь к главному EcoSync Hub: %s", ws_url)
                async with websockets.connect(ws_url, ping_interval=15, ping_timeout=15, proxy=None) as ws:
                    logger.info("✅ Подключено к EcoSync Hub! Единая панель: %s", self.base_url)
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
                                        await self.clip._write_system_image(img_bytes, "image/png")
                                else:
                                    txt = str(payload.get("text") or "")
                                    if txt:
                                        self._last_clip_hash = _sha256_bytes(txt.encode("utf-8"))
                                        await self.clip._write_system_clipboard(txt)
                    finally:
                        pub_task.cancel()
                        clip_task.cancel()
            except Exception as exc:
                logger.warning("Нет связи с %s (%s). Повтор через 3 сек...", self.host_ip, exc)
                await asyncio.sleep(3.0)


async def main() -> None:
    parser = argparse.ArgumentParser(description="EcoSync Linux Agent (Unified Multi-PC)")
    parser.add_argument("--host", default="", help="IP главного EcoSync Hub (например ноутбука)")
    parser.add_argument("--port", type=int, default=DEFAULT_HTTP_PORT)
    parser.add_argument("--token", default="")
    args = parser.parse_args()

    host_ip = args.host.strip() or _load_saved_host()
    if not host_ip:
        logger.info("Ищу главный EcoSync Hub в локальной сети (UDP 8766)...")
        found = await _discover_hub_ip(timeout_sec=5.0)
        if found:
            host_ip = found
            logger.info("Найден EcoSync Hub: %s", host_ip)
        else:
            host_ip = input("Введи IP главного EcoSync (например 192.168.1.61): ").strip()

    if not host_ip:
        logger.error("IP не указан.")
        return

    _save_host(host_ip)
    agent = LinuxEcoSyncAgent(host_ip=host_ip, port=args.port, token=args.token)
    await agent.run_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
