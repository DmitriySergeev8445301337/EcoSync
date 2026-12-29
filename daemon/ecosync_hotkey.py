#!/usr/bin/env python3
"""Fast CLI trigger for Linux Mint global hotkeys (calls local EcoSync daemon)."""

from __future__ import annotations

import json
import os
import sys
import urllib.request

BASE = f"http://127.0.0.1:{os.environ.get('ECOSYNC_PORT', '8765')}"
TOKEN = os.environ.get("ECOSYNC_TOKEN", "")


def _headers(json_body: bool = False) -> dict[str, str]:
    h: dict[str, str] = {}
    if json_body:
        h["Content-Type"] = "application/json"
    if TOKEN:
        h["X-EcoSync-Token"] = TOKEN
    return h


def _get(path: str) -> dict:
    req = urllib.request.Request(f"{BASE}{path}", headers=_headers(), method="GET")
    with urllib.request.urlopen(req, timeout=2.5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _post(path: str, payload: dict) -> dict:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(f"{BASE}{path}", data=body, headers=_headers(True), method="POST")
    with urllib.request.urlopen(req, timeout=4.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _active_pc_player_id() -> str:
    media = _get("/api/media")
    players = media.get("players") or []
    playing = next((p for p in players if p.get("status") == "Playing"), None)
    chosen = playing or (players[0] if players else None)
    return str(chosen["player_id"]) if chosen else ""


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: ecosync_hotkey.py <play_pause|next|previous|seek_back|seek_forward|vol_up|vol_down|mute|handoff_phone|handoff_pc|bt_toggle>")
        return 1

    action = sys.argv[1].strip().lower()

    try:
        if action in ("play_pause", "next", "previous"):
            pid = _active_pc_player_id()
            _post("/api/media/command", {"action": action, "player_id": pid})
        elif action == "seek_back":
            pid = _active_pc_player_id()
            _post("/api/media/command", {"action": "seek_relative", "player_id": pid, "value": -10})
        elif action == "seek_forward":
            pid = _active_pc_player_id()
            _post("/api/media/command", {"action": "seek_relative", "player_id": pid, "value": 10})
        elif action in ("vol_up", "vol_down"):
            media = _get("/api/media")
            cur = int(media.get("system_volume") or 50)
            nxt = max(0, min(100, cur + (5 if action == "vol_up" else -5)))
            _post("/api/media/command", {"action": "system_volume", "player_id": "", "value": nxt})
        elif action == "mute":
            _post("/api/media/command", {"action": "mute", "player_id": ""})
        elif action == "handoff_phone":
            _post("/api/handoff", {"target": "phone"})
        elif action == "handoff_pc":
            rem = _get("/api/remote").get("devices") or []
            if rem:
                phone = rem[0]
                players = phone.get("players") or []
                p = players[0] if players else {}
                bt = next((d for d in (phone.get("audio_devices") or []) if d.get("connected")), None)
                _post(
                    "/api/handoff",
                    {
                        "target": "pc",
                        "target_id": phone.get("device_id", ""),
                        "player_name": p.get("name", ""),
                        "title": p.get("title", ""),
                        "artist": p.get("artist", ""),
                        "position_ms": int(p.get("position_ms") or 0),
                        "mac": bt["mac"] if bt else "",
                    },
                )
        elif action == "bt_swap":
            # Transfer ONLY headphones between PC and Phone (no player/URL handoff)
            pc_devs = _get("/api/audio/devices").get("devices") or []
            rem = _get("/api/remote").get("devices") or []
            phone = rem[0] if rem else None
            phone_id = phone.get("device_id", "") if phone else ""
            phone_devs = (phone.get("audio_devices") or []) if phone else []

            pc_connected = next((d for d in pc_devs if d.get("connected")), None)
            phone_connected = next((d for d in phone_devs if d.get("connected")), None)

            if pc_connected is not None and phone is not None:
                _post(
                    "/api/audio/transfer",
                    {"direction": "to_phone", "mac": pc_connected["mac"], "target_id": phone_id},
                )
            elif phone_connected is not None:
                _post(
                    "/api/audio/transfer",
                    {"direction": "to_pc", "mac": phone_connected["mac"], "target_id": phone_id},
                )
            elif pc_devs:
                _post("/api/audio/command", {"action": "connect", "mac": pc_devs[0]["mac"]})
        elif action == "bt_toggle":
            devs = _get("/api/audio/devices").get("devices") or []
            if devs:
                connected = next((d for d in devs if d.get("connected")), None)
                target = connected or devs[0]
                _post(
                    "/api/audio/command",
                    {"action": "disconnect" if target.get("connected") else "connect", "mac": target["mac"]},
                )
        else:
            print(f"Unknown action: {action}", file=sys.stderr)
            return 2
    except Exception as exc:
        print(f"EcoSync hotkey error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
