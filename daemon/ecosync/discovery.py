from __future__ import annotations

import asyncio
import json
import logging
import socket
import struct
import time
from typing import Awaitable, Callable

from .config import Settings
from .models import PeerInfo

logger = logging.getLogger("ecosync.discovery")

MAGIC = "ecosync_v1"
PEER_TTL_SECONDS = 18.0
BEACON_INTERVAL_SECONDS = 3.0


def get_default_gateway_ip() -> str | None:
    """Read Linux default gateway IP (handy when tethered to Android Hotspot)."""
    try:
        with open("/proc/net/route", "r", encoding="utf-8") as fh:
            for line in fh.readlines()[1:]:
                parts = line.strip().split()
                if len(parts) < 3:
                    continue
                if parts[1] == "00000000":
                    gateway_hex = int(parts[2], 16)
                    return socket.inet_ntoa(struct.pack("<L", gateway_hex))
    except OSError:
        return None
    return None


def get_broadcast_addresses() -> list[str]:
    """Return subnet broadcast addresses (e.g. 192.168.1.255) for all active IPv4 interfaces."""
    import subprocess

    targets: list[str] = ["255.255.255.255"]
    try:
        out = subprocess.check_output(
            ["ip", "-4", "-o", "addr", "show", "scope", "global"],
            text=True,
            timeout=2.0,
        )
        for line in out.splitlines():
            parts = line.split()
            if "brd" in parts:
                idx = parts.index("brd")
                if idx + 1 < len(parts):
                    brd = parts[idx + 1]
                    if brd not in targets:
                        targets.append(brd)
    except Exception:
        pass
    gw = get_default_gateway_ip()
    if gw and gw not in targets:
        targets.append(gw)
    return targets


class _DiscoveryProtocol(asyncio.DatagramProtocol):
    def __init__(self, on_packet: Callable[[dict, str], None]) -> None:
        self._on_packet = on_packet

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        try:
            payload = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        if isinstance(payload, dict) and payload.get("magic") == MAGIC:
            self._on_packet(payload, addr[0])


class PeerDiscovery:
    """UDP broadcast peer discovery + manual peers (works on Wi-Fi and Android Hotspot)."""

    def __init__(
        self,
        settings: Settings,
        on_peers_changed: Callable[[list[PeerInfo]], Awaitable[None]] | None = None,
    ) -> None:
        self.settings = settings
        self._on_peers_changed = on_peers_changed
        self._peers: dict[str, PeerInfo] = {}
        self._transport: asyncio.DatagramTransport | None = None
        self._tasks: list[asyncio.Task] = []
        self._running = False

    def list_peers(self) -> list[PeerInfo]:
        now = time.time()
        return [
            peer
            for peer in self._peers.values()
            if peer.manual or (now - peer.last_seen) <= PEER_TTL_SECONDS
        ]

    def add_manual_peer(self, ip: str, http_port: int, name: str | None = None) -> PeerInfo:
        peer_id = f"manual-{ip}-{http_port}"
        peer = PeerInfo(
            device_id=peer_id,
            name=name or f"Device ({ip})",
            os="unknown",
            ip=ip,
            http_port=http_port,
            last_seen=time.time(),
            manual=True,
        )
        self._peers[peer_id] = peer
        self._schedule_notify()
        return peer

    def _schedule_notify(self) -> None:
        if self._on_peers_changed is not None:
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(self._on_peers_changed(self.list_peers()))
            except RuntimeError:
                pass

    def _handle_packet(self, payload: dict, sender_ip: str) -> None:
        device_id = str(payload.get("device_id", ""))
        if not device_id or device_id == self.settings.device_id:
            return

        is_new = device_id not in self._peers
        self._peers[device_id] = PeerInfo(
            device_id=device_id,
            name=str(payload.get("name", sender_ip)),
            os=str(payload.get("os", "unknown")),
            ip=sender_ip,
            http_port=int(payload.get("http_port", 8765)),
            last_seen=time.time(),
            manual=False,
        )
        if is_new:
            logger.info("Discovered peer %s at %s:%s", payload.get("name"), sender_ip, payload.get("http_port"))
            self._schedule_notify()

    async def start(self) -> None:
        self._running = True
        loop = asyncio.get_running_loop()
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind(("", self.settings.discovery_port))
            self._transport, _ = await loop.create_datagram_endpoint(
                lambda: _DiscoveryProtocol(self._handle_packet),
                sock=sock,
            )
            self._tasks.append(asyncio.create_task(self._beacon_loop()))
            self._tasks.append(asyncio.create_task(self._prune_loop()))
        except OSError as exc:
            logger.warning("UDP discovery disabled (bind failed): %s", exc)

    async def stop(self) -> None:
        self._running = False
        for task in self._tasks:
            task.cancel()
        self._tasks.clear()
        if self._transport is not None:
            self._transport.close()
            self._transport = None

    async def _beacon_loop(self) -> None:
        packet = json.dumps(
            {
                "magic": MAGIC,
                "device_id": self.settings.device_id,
                "name": self.settings.device_name,
                "os": self.settings.os_name,
                "http_port": self.settings.http_port,
            }
        ).encode("utf-8")

        while self._running:
            if self._transport is not None:
                for target in get_broadcast_addresses():
                    try:
                        self._transport.sendto(packet, (target, self.settings.discovery_port))
                    except OSError:
                        pass
            await asyncio.sleep(BEACON_INTERVAL_SECONDS)

    async def _prune_loop(self) -> None:
        while self._running:
            await asyncio.sleep(5.0)
            now = time.time()
            stale = [
                pid
                for pid, peer in self._peers.items()
                if not peer.manual and (now - peer.last_seen) > PEER_TTL_SECONDS
            ]
            if stale:
                for pid in stale:
                    del self._peers[pid]
                self._schedule_notify()
