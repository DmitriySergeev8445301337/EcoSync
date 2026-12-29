from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import urllib.request
from typing import Literal

from .models import AudioCommand, AudioDevice, AudioState

logger = logging.getLogger("ecosync.bluetooth")

MAC_RE = re.compile(r"^Device\s+([0-9A-Fa-f:]{17})\s+(.+)$")
BATTERY_RE = re.compile(r"Battery Percentage:\s+0x[0-9A-Fa-f]+\s+\((\d+)\)")


def classify_device(name: str) -> Literal["galaxy_buds2", "jbl_770nc", "headphones", "generic"]:
    low = name.lower()
    if "buds2" in low or "buds 2" in low:
        return "galaxy_buds2"
    if "770nc" in low or ("jbl" in low and "tune" in low):
        return "jbl_770nc"
    if any(k in low for k in ("buds", "jbl", "airpods", "headphone", "wh-", "wf-", "ear")):
        return "headphones"
    return "generic"


class BluetoothController:
    """Manages Bluetooth headphones (JBL Tune 770NC, Galaxy Buds 2, etc.) via BlueZ."""

    def __init__(self, auth_token: str = "") -> None:
        self._btctl = shutil.which("bluetoothctl")
        self._pactl = shutil.which("pactl")
        self._auth_token = auth_token

    async def set_default_audio_sink_for_mac(self, mac: str) -> bool:
        """Route PipeWire/PulseAudio output to the connected Bluetooth headphones."""
        if not self._pactl:
            return False
        mac_key = mac.upper().replace(":", "_")
        try:
            proc = await asyncio.create_subprocess_exec(
                self._pactl,
                "list",
                "short",
                "sinks",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=2.0)
            for line in out.decode("utf-8", errors="replace").splitlines():
                parts = line.split("\t")
                if len(parts) >= 2 and mac_key in parts[1].upper():
                    sink_name = parts[1]
                    proc_set = await asyncio.create_subprocess_exec(
                        self._pactl,
                        "set-default-sink",
                        sink_name,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                    )
                    await asyncio.wait_for(proc_set.communicate(), timeout=2.0)
                    return proc_set.returncode == 0
        except (OSError, asyncio.TimeoutError):
            pass
        return False

    async def _run_btctl(self, *args: str, timeout: float = 5.0) -> tuple[int, str]:
        if not self._btctl:
            return -1, ""
        try:
            proc = await asyncio.create_subprocess_exec(
                self._btctl,
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            return proc.returncode or 0, stdout.decode("utf-8", errors="replace")
        except (OSError, asyncio.TimeoutError):
            return -1, ""

    async def _inspect_device(self, mac: str, fallback_name: str) -> AudioDevice:
        rc, out = await self._run_btctl("info", mac, timeout=3.0)
        connected = False
        paired = True
        battery: int | None = None
        name = fallback_name

        if rc == 0:
            for line in out.splitlines():
                stripped = line.strip()
                if stripped.startswith("Name:"):
                    name = stripped.split(":", 1)[1].strip() or fallback_name
                elif stripped.startswith("Connected:"):
                    connected = stripped.endswith("yes")
                elif stripped.startswith("Paired:"):
                    paired = stripped.endswith("yes")
                else:
                    match = BATTERY_RE.search(stripped)
                    if match:
                        battery = int(match.group(1))

        return AudioDevice(
            mac=mac,
            name=name,
            connected=connected,
            paired=paired,
            battery=battery,
            kind=classify_device(name),
        )

    async def get_state(self) -> AudioState:
        if not self._btctl:
            return AudioState(devices=[], bluetooth_available=False)

        rc, out = await self._run_btctl("devices", "Paired", timeout=3.0)
        if rc != 0 or not out.strip():
            # Older BlueZ fallback
            rc, out = await self._run_btctl("paired-devices", timeout=3.0)
        if rc != 0:
            return AudioState(devices=[], bluetooth_available=False)

        entries: list[tuple[str, str]] = []
        for line in out.splitlines():
            match = MAC_RE.match(line.strip())
            if match:
                entries.append((match.group(1), match.group(2)))

        devices = await asyncio.gather(
            *(self._inspect_device(mac, name) for mac, name in entries)
        )
        # Keep device order completely static (never jump on Connect/Disconnect)
        devices_sorted = sorted(
            devices,
            key=lambda d: (
                d.kind == "generic",
                d.name.lower(),
                d.mac,
            ),
        )
        return AudioState(devices=devices_sorted, bluetooth_available=True)

    def _remote_disconnect_sync(self, peer_url: str, mac: str) -> bool:
        url = f"{peer_url.rstrip('/')}/api/audio/command"
        body = json.dumps({"action": "disconnect", "mac": mac}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self._auth_token:
            headers["X-EcoSync-Token"] = self._auth_token
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=4.0) as resp:
                return 200 <= resp.status < 300
        except Exception as exc:
            logger.debug("Remote disconnect failed on %s: %s", peer_url, exc)
            return False

    async def execute(self, cmd: AudioCommand) -> tuple[bool, str]:
        if not self._btctl:
            return False, "bluetoothctl не найден"

        if cmd.action == "connect":
            await self.set_trusted(cmd.mac, True)
            rc, out = await self._run_btctl("connect", cmd.mac, timeout=10.0)
            ok = rc == 0 and ("Connection successful" in out or "Connected: yes" in out)
            if not ok:
                # Headphones switching from another host often need a brief pause before accepting reconnect
                await asyncio.sleep(0.8)
                rc, out = await self._run_btctl("connect", cmd.mac, timeout=10.0)
                ok = rc == 0 and ("Connection successful" in out or "Connected: yes" in out)
            if ok:
                await asyncio.sleep(0.5)
                await self.set_default_audio_sink_for_mac(cmd.mac)
            return ok, out.strip() or ("Подключено" if ok else "Не удалось подключиться")

        if cmd.action == "disconnect":
            rc, out = await self._run_btctl("disconnect", cmd.mac, timeout=8.0)
            ok = rc == 0
            return ok, out.strip() or ("Отключено" if ok else "Не удалось отключиться")

        if cmd.action == "handoff":
            if cmd.from_peer_url:
                await asyncio.to_thread(self._remote_disconnect_sync, cmd.from_peer_url, cmd.mac)
                await asyncio.sleep(0.45)
            rc, out = await self._run_btctl("connect", cmd.mac, timeout=10.0)
            ok = rc == 0 and "Connection successful" in out
            if ok:
                await asyncio.sleep(0.5)
                await self.set_default_audio_sink_for_mac(cmd.mac)
            return ok, out.strip() or ("Перехвачено" if ok else "Ошибка перехвата")

        return False, "Неизвестная команда"

    async def set_trusted(self, mac: str, trusted: bool) -> bool:
        if not self._btctl:
            return False
        rc, _ = await self._run_btctl("trust" if trusted else "untrust", mac, timeout=4.0)
        return rc == 0
