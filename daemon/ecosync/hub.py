from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.request
from typing import Any

from fastapi import WebSocket

from .models import ClipboardPayload, PeerInfo

logger = logging.getLogger("ecosync.hub")


class SyncHub:
    """Manages active WebSocket clients, remote phone state, and mesh broadcasts."""

    def __init__(self, device_id: str, auth_token: str = "") -> None:
        self.device_id = device_id
        self.auth_token = auth_token
        self._clients: set[WebSocket] = set()
        self._remote_clients: dict[str, WebSocket] = {}
        self._remote_states: dict[str, dict[str, Any]] = {}

    @property
    def client_count(self) -> int:
        return len(self._clients)

    def get_remote_devices(self) -> list[dict[str, Any]]:
        now = time.time()
        stale = [
            k for k, v in self._remote_states.items()
            if (now - float(v.get("_last_seen", now))) > 15.0
        ]
        for k in stale:
            self._remote_states.pop(k, None)
            self._remote_clients.pop(k, None)
        return [
            {kk: vv for kk, vv in v.items() if kk != "_last_seen"}
            for v in self._remote_states.values()
        ]

    async def register_remote_state(self, ws: WebSocket, state: dict[str, Any]) -> None:
        dev_id = str(state.get("device_id") or "android-phone")
        stored = dict(state)
        stored["_last_seen"] = time.time()
        self._remote_clients[dev_id] = ws
        self._remote_states[dev_id] = stored
        await self.broadcast("remote.state", {"devices": self.get_remote_devices()})

    async def send_remote_command(self, target_id: str, command: dict[str, Any]) -> bool:
        ws = self._remote_clients.get(target_id)
        if ws is None and self._remote_clients:
            ws = next(iter(self._remote_clients.values()))
        if ws is None:
            return False
        try:
            await self.send_to(ws, "remote.command", command)
            return True
        except Exception:
            return False

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)
        removed = [k for k, v in self._remote_clients.items() if v is ws]
        for k in removed:
            self._remote_clients.pop(k, None)
            self._remote_states.pop(k, None)

    async def send_to(self, ws: WebSocket, event_type: str, payload: dict[str, Any]) -> None:
        message = {
            "type": event_type,
            "source": self.device_id,
            "timestamp": time.time(),
            "payload": payload,
        }
        await ws.send_text(json.dumps(message, ensure_ascii=False))

    async def broadcast(self, event_type: str, payload: dict[str, Any]) -> None:
        if not self._clients:
            return
        message = json.dumps(
            {
                "type": event_type,
                "source": self.device_id,
                "timestamp": time.time(),
                "payload": payload,
            },
            ensure_ascii=False,
        )
        stale: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_text(message)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self._clients.discard(ws)

    def _push_clipboard_to_peer_sync(self, peer: PeerInfo, payload: ClipboardPayload) -> None:
        url = f"{peer.base_url}/api/clipboard?propagate=false"
        body = json.dumps(payload.model_dump(), ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.auth_token:
            headers["X-EcoSync-Token"] = self.auth_token
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=2.5):
                pass
        except Exception as exc:
            logger.debug("Clipboard push to %s failed: %s", peer.base_url, exc)

    async def propagate_clipboard_to_peers(
        self,
        peers: list[PeerInfo],
        payload: ClipboardPayload,
    ) -> None:
        if not peers:
            return
        await asyncio.gather(
            *(asyncio.to_thread(self._push_clipboard_to_peer_sync, peer, payload) for peer in peers),
            return_exceptions=True,
        )
