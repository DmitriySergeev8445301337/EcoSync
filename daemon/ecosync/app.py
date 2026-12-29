from __future__ import annotations

import asyncio
import json
import logging
import math
import shutil
import signal
import struct
import tempfile
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from .ai import EcoAiAssistant, MAX_AUDIO_BYTES
from .bluetooth import BluetoothController
from .clipboard import ClipboardManager
from .config import Settings, get_local_ips
from .discovery import PeerDiscovery
from .files import FileStore
from .hub import SyncHub
from .media import MediaController
from .models import (
    AudioCommand,
    ClipboardPayload,
    DeviceInfo,
    ManualPeerRequest,
    MediaCommand,
)

logger = logging.getLogger("ecosync.app")
WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def create_app(settings: Settings | None = None, enable_background: bool = True) -> FastAPI:
    cfg = settings or Settings()
    hub = SyncHub(device_id=cfg.device_id, auth_token=cfg.auth_token)
    file_store = FileStore(cfg.download_dir)
    media_ctrl = MediaController()
    bt_ctrl = BluetoothController(auth_token=cfg.auth_token)

    async def on_peers_changed(peers):
        await hub.broadcast("peers.update", {"peers": [p.model_dump() for p in peers]})

    discovery = PeerDiscovery(cfg, on_peers_changed=on_peers_changed)

    async def on_clipboard_change(payload: ClipboardPayload):
        await hub.broadcast("clipboard.update", payload.model_dump())
        await hub.propagate_clipboard_to_peers(discovery.list_peers(), payload)

    clipboard = ClipboardManager(cfg.device_name, on_change=on_clipboard_change)

    def verify_token(
        x_ecosync_token: str | None = Header(default=None),
        token: str | None = Query(default=None),
    ) -> None:
        if not cfg.auth_token:
            return
        supplied = x_ecosync_token or token or ""
        if supplied != cfg.auth_token:
            raise HTTPException(status_code=401, detail="Invalid or missing EcoSync token")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        media_task: asyncio.Task | None = None
        if enable_background:
            await discovery.start()
            await clipboard.start()

            async def _media_poll_loop():
                last_snapshot = ""
                while True:
                    await asyncio.sleep(1.0)
                    if hub.client_count == 0:
                        continue
                    try:
                        state = await media_ctrl.get_state()
                        snap = state.model_dump_json()
                        if snap != last_snapshot:
                            last_snapshot = snap
                            await hub.broadcast("media.state", state.model_dump())
                    except Exception:
                        pass

            media_task = asyncio.create_task(_media_poll_loop())
        try:
            yield
        finally:
            if media_task is not None:
                media_task.cancel()
            if enable_background:
                await clipboard.stop()
                await discovery.stop()

    app = FastAPI(title="EcoSync Daemon", version="0.1.0", lifespan=lifespan)

    # Allow browser extension content scripts on YouTube/Yandex Music/VK to push state to localhost
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def no_cache_ui(request: Request, call_next):
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        return response

    browser_media_state: dict[str, Any] = {}
    exclusive_mode: dict[str, Any] = {
        "enabled": True,
        "preferred_owner": {},   # mac.upper() -> "pc" | "phone"
        "cooldown": {},          # mac.upper() -> last_action_ts
    }

    async def _resolve_multipoint_conflicts() -> None:
        """If Single-Host mode is enabled and JBL 770NC is connected to BOTH PC and Phone, disconnect the inactive side."""
        if not exclusive_mode["enabled"]:
            return
        remotes = hub.get_remote_devices()
        if not remotes:
            return
        phone = remotes[0]
        phone_id = str(phone.get("device_id") or "")
        phone_bt = {
            str(d.get("mac") or "").upper(): d
            for d in (phone.get("audio_devices") or [])
            if d.get("connected")
        }
        if not phone_bt:
            return

        pc_audio = await bt_ctrl.get_state()
        now = time.time()
        pc_players = None
        phone_playing = any(p.get("status") == "Playing" for p in (phone.get("players") or []))

        for dev in pc_audio.devices:
            if not dev.connected or dev.kind != "jbl_770nc":
                continue
            mac_key = dev.mac.upper()
            if mac_key not in phone_bt:
                continue
            if (now - float(exclusive_mode["cooldown"].get(mac_key, 0.0))) < 15.0:
                continue

            if pc_players is None:
                pc_players = (await media_ctrl.get_state()).players
            pc_playing = any(p.status == "Playing" for p in pc_players)

            pref = exclusive_mode["preferred_owner"].get(mac_key)
            # Decide who keeps the JBL headphones
            keep_on_phone = (phone_playing and not pc_playing) or (not pc_playing and pref == "phone")

            exclusive_mode["cooldown"][mac_key] = now
            if keep_on_phone:
                await bt_ctrl.execute(AudioCommand(action="disconnect", mac=dev.mac))
                new_audio = await bt_ctrl.get_state()
                await hub.broadcast("audio.state", new_audio.model_dump())
            else:
                await hub.send_remote_command(
                    phone_id,
                    {"kind": "audio", "action": "disconnect", "mac": dev.mac},
                )

    # Expose internals on app.state for tests/extensions
    app.state.settings = cfg
    app.state.hub = hub
    app.state.discovery = discovery
    app.state.clipboard = clipboard
    app.state.files = file_store
    app.state.media = media_ctrl
    app.state.bluetooth = bt_ctrl

    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def index():
        index_file = WEB_DIR / "index.html"
        if index_file.exists():
            return HTMLResponse(index_file.read_text(encoding="utf-8"))
        return HTMLResponse("<h1>EcoSync Daemon Running</h1>")

    @app.get("/api/info", response_model=DeviceInfo)
    async def api_info():
        return DeviceInfo(
            device_id=cfg.device_id,
            name=cfg.device_name,
            os=cfg.os_name,
            http_port=cfg.http_port,
            ips=get_local_ips(),
            auth_required=bool(cfg.auth_token),
        )

    @app.get("/api/peers", dependencies=[Depends(verify_token)])
    async def api_peers():
        return {"peers": [p.model_dump() for p in discovery.list_peers()]}

    @app.post("/api/peers/manual", dependencies=[Depends(verify_token)])
    async def api_add_manual_peer(req: ManualPeerRequest):
        peer = discovery.add_manual_peer(req.ip, req.http_port, req.name)
        return {"peer": peer.model_dump()}

    @app.get("/api/clipboard", dependencies=[Depends(verify_token)])
    async def api_get_clipboard():
        return {
            "current": clipboard.current.model_dump(),
            "history": [item.model_dump() for item in clipboard.history()],
        }

    @app.post("/api/clipboard", dependencies=[Depends(verify_token)])
    async def api_set_clipboard(
        body: ClipboardPayload,
        propagate: bool = Query(default=True),
    ):
        updated = await clipboard.set_clipboard(
            text=body.text,
            source_name=body.source_name or cfg.device_name,
            broadcast=False,
        )
        await hub.broadcast("clipboard.update", updated.model_dump())
        if propagate:
            await hub.propagate_clipboard_to_peers(discovery.list_peers(), updated)
        return updated.model_dump()

    @app.get("/api/clipboard/image", dependencies=[Depends(verify_token)])
    async def api_get_clipboard_image():
        data = clipboard.image_bytes
        if not data:
            raise HTTPException(status_code=404, detail="No image in clipboard")
        return Response(
            content=data,
            media_type=clipboard.image_mime,
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )

    @app.post("/api/clipboard/image", dependencies=[Depends(verify_token)])
    async def api_set_clipboard_image(
        request: Request,
        sender: str = Query(default=""),
    ):
        data = await request.body()
        if not data:
            raise HTTPException(status_code=400, detail="Empty image body")
        mime = request.headers.get("Content-Type", "image/png").split(";")[0].strip()
        source_name = sender or request.headers.get("X-Sender", "") or cfg.device_name
        updated = await clipboard.set_image_clipboard(
            data=data,
            mime=mime,
            source_name=source_name,
            broadcast=False,
        )
        await hub.broadcast("clipboard.update", updated.model_dump())
        return updated.model_dump()

    @app.get("/api/files", dependencies=[Depends(verify_token)])
    async def api_list_files():
        return {"files": [f.model_dump() for f in file_store.list_files()]}

    @app.post("/api/files/upload", dependencies=[Depends(verify_token)])
    async def api_upload_file(
        request: Request,
        filename: str = Query(default=""),
        sender: str = Query(default=""),
    ):
        name = filename or request.headers.get("X-Filename", "") or "upload.bin"
        sender_name = sender or request.headers.get("X-Sender", "") or "Web Client"
        record = await file_store.save_stream(name, request.stream(), sender_name)
        await hub.broadcast("file.added", record.model_dump())
        return record.model_dump()

    @app.get("/api/files/{file_id}/download", dependencies=[Depends(verify_token)])
    async def api_download_file(file_id: str):
        rec = file_store.get_record(file_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="File not found")
        path = file_store.get_path(rec.id, rec.name)
        if not path.exists():
            raise HTTPException(status_code=404, detail="File missing on disk")
        return FileResponse(path=str(path), filename=rec.name, media_type=rec.mime_type)

    @app.post("/api/files/{file_id}/copy", dependencies=[Depends(verify_token)])
    async def api_copy_file(file_id: str):
        rec = file_store.get_record(file_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="File not found")
        path = file_store.get_path(rec.id, rec.name)
        if not path.exists():
            raise HTTPException(status_code=404, detail="File missing on disk")
        ok = await clipboard.copy_file_to_clipboard(path)
        return {"ok": ok, "name": rec.name}

    @app.post("/api/files/paste_from_clipboard", dependencies=[Depends(verify_token)])
    async def api_paste_files_from_clipboard():
        paths = await clipboard.read_system_file_paths()
        added = []
        for p in paths:
            async def _iter_file(fp=p):
                with fp.open("rb") as f:
                    while True:
                        chunk = f.read(256 * 1024)
                        if not chunk:
                            break
                        yield chunk

            rec = await file_store.save_stream(p.name, _iter_file(), cfg.device_name)
            await hub.broadcast("file.added", rec.model_dump())
            added.append(rec.model_dump())

        if not added:
            # If clipboard holds an image, attach it as a PNG file
            img_bytes = await clipboard._read_system_image()
            if not img_bytes:
                img_bytes = clipboard.image_bytes
            if img_bytes:
                fname = f"clipboard_{time.strftime('%H%M%S')}.png"
                async def _iter_bytes(data=img_bytes):
                    yield data

                rec = await file_store.save_stream(fname, _iter_bytes(), cfg.device_name)
                await hub.broadcast("file.added", rec.model_dump())
                added.append(rec.model_dump())

        return {"ok": bool(added), "count": len(added), "files": added}

    @app.delete("/api/files", dependencies=[Depends(verify_token)])
    async def api_clear_files():
        records = list(file_store.list_files())
        deleted_ids: list[str] = []
        for rec in records:
            if file_store.delete_file(rec.id):
                deleted_ids.append(rec.id)
                await hub.broadcast("file.deleted", {"id": rec.id})
        return {"deleted": len(deleted_ids), "ids": deleted_ids}

    @app.delete("/api/files/{file_id}", dependencies=[Depends(verify_token)])
    async def api_delete_file(file_id: str):
        ok = file_store.delete_file(file_id)
        if not ok:
            raise HTTPException(status_code=404, detail="File not found")
        await hub.broadcast("file.deleted", {"id": file_id})
        return {"deleted": True, "id": file_id}

    @app.get("/api/media", dependencies=[Depends(verify_token)])
    async def api_get_media():
        state = await media_ctrl.get_state()
        return state.model_dump()

    @app.get("/api/media/art", dependencies=[Depends(verify_token)])
    async def api_media_art(player_id: str = Query(...)):
        art_path = media_ctrl.get_local_art_path(player_id)
        if art_path is None:
            raise HTTPException(status_code=404, detail="Cover art not found")
        return FileResponse(
            path=str(art_path),
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )

    @app.post("/api/media/command", dependencies=[Depends(verify_token)])
    async def api_media_command(cmd: MediaCommand):
        ok = await media_ctrl.execute(cmd)
        state = await media_ctrl.get_state()
        await hub.broadcast("media.state", state.model_dump())
        return {"ok": ok, "state": state.model_dump()}

    @app.post("/api/media/open_url", dependencies=[Depends(verify_token)])
    async def api_media_open_url(body: dict[str, Any]):
        """Open a YouTube / Yandex Music URL on Linux Mint (or forward to phone)."""
        url = str(body.get("url") or "").strip()
        target = str(body.get("target") or "pc")
        if not (url.startswith("http://") or url.startswith("https://")):
            raise HTTPException(status_code=400, detail="Only http/https URLs are allowed")
        if target == "phone":
            ok = await hub.send_remote_command(
                str(body.get("target_id") or ""),
                {"kind": "open_url", "action": "open", "mac": url},
            )
            return {"ok": ok}
        proc = await asyncio.create_subprocess_exec(
            "xdg-open",
            url,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        return {"ok": proc is not None}

    @app.get("/api/audio/devices", dependencies=[Depends(verify_token)])
    async def api_audio_devices():
        state = await bt_ctrl.get_state()
        return state.model_dump()

    @app.get("/api/peers/audio", dependencies=[Depends(verify_token)])
    async def api_peers_audio():
        """Fetch Bluetooth devices from all discovered LAN peers (e.g. Linux Mint laptop)."""
        import urllib.request

        def _fetch_peer(peer):
            url = f"{peer.base_url}/api/audio/devices"
            headers = {"X-EcoSync-Token": cfg.auth_token} if cfg.auth_token else {}
            req = urllib.request.Request(url, headers=headers, method="GET")
            try:
                with urllib.request.urlopen(req, timeout=2.0) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    return {
                        "device_id": peer.device_id,
                        "name": peer.name,
                        "base_url": peer.base_url,
                        "devices": data.get("devices", []),
                    }
            except Exception:
                return None

        peers = discovery.list_peers()
        if not peers:
            return {"peers": []}
        results = await asyncio.gather(*(asyncio.to_thread(_fetch_peer, p) for p in peers))
        return {"peers": [r for r in results if r is not None]}

    @app.post("/api/audio/command", dependencies=[Depends(verify_token)])
    async def api_audio_command(cmd: AudioCommand):
        if cmd.action in ("connect", "handoff") and exclusive_mode["enabled"]:
            exclusive_mode["preferred_owner"][cmd.mac.upper()] = "pc"
            exclusive_mode["cooldown"][cmd.mac.upper()] = time.time()
            # Disconnect from phone first so Multipoint JBL never holds both
            await hub.send_remote_command("", {"kind": "audio", "action": "disconnect", "mac": cmd.mac})
            await asyncio.sleep(0.25)
        ok, message = await bt_ctrl.execute(cmd)
        state = await bt_ctrl.get_state()
        await hub.broadcast("audio.state", state.model_dump())
        return {"ok": ok, "message": message, "state": state.model_dump()}

    @app.post("/api/audio/exclusive", dependencies=[Depends(verify_token)])
    async def api_audio_exclusive(body: dict[str, Any]):
        exclusive_mode["enabled"] = bool(body.get("enabled", True))
        await hub.broadcast("exclusive.state", {"enabled": exclusive_mode["enabled"]})
        if exclusive_mode["enabled"]:
            await _resolve_multipoint_conflicts()
        return {"enabled": exclusive_mode["enabled"]}

    async def _pause_all_pc_players() -> None:
        mstate = await media_ctrl.get_state()
        for p in mstate.players:
            if p.status == "Playing":
                await media_ctrl.execute(MediaCommand(player_id=p.player_id, action="pause"))

    @app.post("/api/audio/transfer", dependencies=[Depends(verify_token)])
    async def api_audio_transfer(body: dict[str, Any]):
        """Multipoint-safe headphone transfer between PC and connected Android phone."""
        direction = str(body.get("direction") or "")
        mac = str(body.get("mac") or "")
        target_id = str(body.get("target_id") or "")
        if not mac:
            raise HTTPException(status_code=400, detail="MAC address required")

        if direction == "to_phone":
            exclusive_mode["preferred_owner"][mac.upper()] = "phone"
            exclusive_mode["cooldown"][mac.upper()] = time.time()
            # 1. Pause PC media so Multipoint headphones (JBL 770NC) release A2DP audio stream
            await _pause_all_pc_players()
            # 2. Disconnect from PC cleanly (keep trusted so reconnecting back to PC always succeeds!)
            await bt_ctrl.execute(AudioCommand(action="disconnect", mac=mac))
            await asyncio.sleep(0.5)
            # 3. Tell Android phone to connect
            sent = await hub.send_remote_command(
                target_id,
                {"kind": "audio", "action": "connect", "mac": mac},
            )
            state = await bt_ctrl.get_state()
            await hub.broadcast("audio.state", state.model_dump())
            return {
                "ok": sent,
                "message": "Передано на телефон" if sent else "Телефон не подключён",
                "state": state.model_dump(),
            }

        if direction == "to_pc":
            exclusive_mode["preferred_owner"][mac.upper()] = "pc"
            exclusive_mode["cooldown"][mac.upper()] = time.time()
            # 1. Pause phone media & disconnect from phone
            await hub.send_remote_command(
                target_id,
                {"kind": "audio", "action": "release_to_pc", "mac": mac},
            )
            await asyncio.sleep(0.55)
            # 2. Connect on PC and switch default PulseAudio/PipeWire sink
            ok, msg = await bt_ctrl.execute(AudioCommand(action="connect", mac=mac))
            state = await bt_ctrl.get_state()
            await hub.broadcast("audio.state", state.model_dump())
            return {"ok": ok, "message": "Подключено к ПК" if ok else msg, "state": state.model_dump()}

        raise HTTPException(status_code=400, detail="direction must be to_pc or to_phone")

    @app.post("/api/media/browser_state")
    async def api_browser_state(body: dict[str, Any]):
        """Receive active URL + exact timestamp from EcoSync browser extension."""
        browser_media_state.clear()
        browser_media_state.update(
            {
                "source": str(body.get("source") or "Браузер"),
                "title": str(body.get("title") or ""),
                "url": str(body.get("url") or ""),
                "handoff_url": str(body.get("handoff_url") or body.get("url") or ""),
                "position_sec": int(body.get("position_sec") or 0),
                "duration_sec": int(body.get("duration_sec") or 0),
                "playing": bool(body.get("playing", False)),
                "updated_at": time.time(),
            }
        )
        await hub.broadcast("browser.state", dict(browser_media_state))
        return {"ok": True}

    @app.post("/api/handoff", dependencies=[Depends(verify_token)])
    async def api_unified_handoff(body: dict[str, Any]):
        """Unified handoff: pause PC, transfer active headphones, and continue exact media on phone."""
        from urllib.parse import parse_qsl, quote_plus, urlencode, urlparse, urlunparse

        target = str(body.get("target") or "phone")
        mac = str(body.get("mac") or "").strip()
        target_id = str(body.get("target_id") or "")
        requested_player_id = str(body.get("player_id") or "").strip()

        if target == "pc":
            # Reverse handoff: Phone -> PC (open exact video at exact second on Linux Mint + connect headphones on PC)
            import re
            import urllib.request

            raw_url = str(body.get("url") or "").strip()
            p_name = str(body.get("player_name") or "").strip()
            p_title = str(body.get("title") or "").strip()
            p_artist = str(body.get("artist") or "").strip()
            pos_ms = int(body.get("position_ms") or 0)

            def _resolve_youtube_watch_url_sync(query_text: str, position_ms: int) -> str:
                import shutil
                import subprocess

                search_url = f"https://www.youtube.com/results?search_query={quote_plus(query_text)}"
                sec = max(0, int(position_ms // 1000))
                suffix = f"&t={sec}s" if sec > 0 else ""

                # 1. Direct YouTube HTML fetch (read full page — ytInitialData is often >512 KB!)
                try:
                    req = urllib.request.Request(
                        search_url,
                        headers={
                            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:130.0) Gecko/20100101 Firefox/130.0",
                            "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.8",
                            "Cookie": "SOCS=CAESHAgBEhJnd3NfMjAyMzA4MTAtMF9SQzIaAmVuIAEaBgiA_LyaBg",
                        },
                    )
                    with urllib.request.urlopen(req, timeout=6.0) as resp:
                        html = resp.read(3 * 1024 * 1024).decode("utf-8", errors="ignore")
                    m = (
                        re.search(r'"videoRenderer":\{"videoId":"([A-Za-z0-9_-]{11})"', html)
                        or re.search(r'"videoId":"([A-Za-z0-9_-]{11})"', html)
                    )
                    if m:
                        url_out = f"https://www.youtube.com/watch?v={m.group(1)}{suffix}"
                        logger.info("YouTube handoff resolved: %s", url_out)
                        return url_out
                    logger.warning("YouTube HTML fetched (%d bytes), but no videoId found", len(html))
                except Exception as exc:
                    logger.warning("YouTube direct resolve failed: %s", exc)

                # 2. Fallback via yt-dlp if installed on Linux Mint
                ytdlp = shutil.which("yt-dlp")
                if ytdlp:
                    try:
                        vid = subprocess.check_output(
                            [ytdlp, "--no-warnings", "--get-id", f"ytsearch1:{query_text}"],
                            text=True,
                            timeout=6.0,
                        ).strip().splitlines()[0]
                        if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                            return f"https://www.youtube.com/watch?v={vid}{suffix}"
                    except Exception:
                        pass

                return search_url

            # Pause & release headphones on phone if connected
            if mac:
                await hub.send_remote_command(
                    target_id,
                    {"kind": "audio", "action": "release_to_pc", "mac": mac},
                )
            else:
                await hub.send_remote_command(
                    target_id,
                    {"kind": "media", "action": "pause", "mac": ""},
                )

            open_target_url = ""
            if raw_url.startswith("http://") or raw_url.startswith("https://"):
                open_target_url = _attach_youtube_time(raw_url, pos_ms)
            elif p_title and p_title not in ("Плеер телефона", "Воспроизведение на телефоне", "Без названия"):
                q_raw = f"{p_artist} {p_title}".strip()
                q = quote_plus(q_raw)
                low_name = p_name.lower()
                if "spotify" in low_name:
                    open_target_url = f"https://open.spotify.com/search/{q}"
                elif "youtube" in low_name:
                    open_target_url = await asyncio.to_thread(_resolve_youtube_watch_url_sync, q_raw, pos_ms)
                elif "яндекс" in low_name or "yandex" in low_name:
                    open_target_url = f"https://music.yandex.ru/search?text={q}"
                else:
                    open_target_url = await asyncio.to_thread(_resolve_youtube_watch_url_sync, q_raw, pos_ms)

            opened_pc = ""
            if open_target_url:
                try:
                    await asyncio.create_subprocess_exec(
                        "xdg-open",
                        open_target_url,
                        stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL,
                    )
                    opened_pc = open_target_url
                except OSError:
                    pass

            connected_mac = ""
            if mac:
                await asyncio.sleep(0.5)
                ok_bt, _ = await bt_ctrl.execute(AudioCommand(action="connect", mac=mac))
                if ok_bt:
                    connected_mac = mac
                audio_state = await bt_ctrl.get_state()
                await hub.broadcast("audio.state", audio_state.model_dump())

            return {
                "ok": bool(opened_pc or connected_mac),
                "opened_url": opened_pc,
                "transferred_mac": connected_mac,
                "message": (
                    "Плеер и наушники переведены на ПК"
                    if (opened_pc and connected_mac)
                    else "Открыто на ПК"
                    if opened_pc
                    else "Наушники переведены на ПК"
                    if connected_mac
                    else "Команда отправлена на ПК"
                ),
            }

        if target != "phone":
            raise HTTPException(status_code=400, detail="target must be phone or pc")

        def _attach_youtube_time(raw_url: str, pos_ms: int) -> str:
            sec = max(0, int(pos_ms // 1000))
            if sec <= 0:
                return raw_url
            try:
                parsed = urlparse(raw_url)
                if "youtube.com" in parsed.netloc.lower() and parsed.path == "/watch":
                    qs = dict(parse_qsl(parsed.query))
                    if "v" in qs:
                        qs["t"] = f"{sec}s"
                        return urlunparse(parsed._replace(query=urlencode(qs)))
            except Exception:
                pass
            return raw_url

        def _url_for_player(p) -> str:
            if p is None:
                return ""
            if p.url:
                return _attach_youtube_time(p.url, p.position_ms)
            low_name = p.name.lower()
            if "яндекс" in low_name or "yandex" in low_name:
                # Launch native Yandex Music app directly so it opens your synced playlist / Моя волна
                # instead of a dead search results page without a playlist!
                return "ecosync://launch/ru.yandex.music"
            if p.title and p.title != "Без названия":
                q = quote_plus(f"{p.artist} {p.title}".strip())
                if "spotify" in low_name:
                    return f"https://open.spotify.com/search/{q}"
                if "youtube" in low_name:
                    return f"https://www.youtube.com/results?search_query={q}"
                return f"https://music.yandex.ru/search?text={q}"
            return ""

        # 1. Read current PC players BEFORE pausing so we know which player is actually Playing
        mstate = await media_ctrl.get_state()
        explicit_player = (
            next((p for p in mstate.players if p.player_id == requested_player_id), None)
            if requested_player_id
            else None
        )
        playing_mpris = next((p for p in mstate.players if p.status == "Playing"), None)

        # Pause PC media
        await _pause_all_pc_players()

        # 2. Pick handoff URL
        handoff_url = ""
        browser_fresh = bool(
            browser_media_state
            and (time.time() - float(browser_media_state.get("updated_at", 0))) < 60
        )

        if explicit_player is not None:
            # User clicked "На телефон ↗" on a specific player card — NEVER hijack with another player!
            if explicit_player.is_browser and browser_fresh and not explicit_player.url:
                bs_src = str(browser_media_state.get("source") or "").lower()
                if "youtube" in explicit_player.name.lower() and "youtube" in bs_src:
                    handoff_url = str(browser_media_state.get("handoff_url") or "")
                elif "яндекс" in explicit_player.name.lower() and "яндекс" in bs_src:
                    handoff_url = str(browser_media_state.get("handoff_url") or "")
            if not handoff_url:
                handoff_url = _url_for_player(explicit_player)
        else:
            # General "Перекинуть плеер и наушники" button
            if playing_mpris is not None:
                if playing_mpris.is_browser and browser_fresh and not playing_mpris.url:
                    handoff_url = str(browser_media_state.get("handoff_url") or "")
                if not handoff_url:
                    handoff_url = _url_for_player(playing_mpris)

            if not handoff_url and browser_fresh:
                handoff_url = str(browser_media_state.get("handoff_url") or "")

            if not handoff_url:
                candidate = next(
                    (p for p in mstate.players if p.title and p.title != "Без названия"),
                    None,
                )
                handoff_url = _url_for_player(candidate)

        # 3. Auto-detect connected headphones on PC if MAC not explicitly passed
        audio_state = await bt_ctrl.get_state()
        if not mac:
            connected_dev = next((d for d in audio_state.devices if d.connected), None)
            if connected_dev is not None:
                mac = connected_dev.mac

        transferred_mac = ""
        if mac:
            await bt_ctrl.execute(AudioCommand(action="disconnect", mac=mac))
            await asyncio.sleep(0.45)
            sent_bt = await hub.send_remote_command(
                target_id,
                {"kind": "audio", "action": "connect", "mac": mac},
            )
            if sent_bt:
                transferred_mac = mac
            audio_state = await bt_ctrl.get_state()
            await hub.broadcast("audio.state", audio_state.model_dump())

        # 4. Open exact video/track URL on phone
        opened_url = ""
        if handoff_url:
            sent_url = await hub.send_remote_command(
                target_id,
                {"kind": "open_url", "action": "open", "mac": handoff_url},
            )
            if sent_url:
                opened_url = handoff_url

        return {
            "ok": bool(transferred_mac or opened_url),
            "transferred_mac": transferred_mac,
            "opened_url": opened_url,
            "message": (
                "Наушники и плеер переведены на телефон"
                if (transferred_mac and opened_url)
                else "Плеер открыт на телефоне"
                if opened_url
                else "Наушники переведены на телефон"
                if transferred_mac
                else "Нет подключённого телефона или активной ссылки"
            ),
        }

    @app.get("/api/remote", dependencies=[Depends(verify_token)])
    async def api_remote_devices():
        return {"devices": hub.get_remote_devices()}

    @app.post("/api/remote/command", dependencies=[Depends(verify_token)])
    async def api_remote_command(body: dict[str, Any]):
        target_id = str(body.get("target_id") or "")
        ok = await hub.send_remote_command(target_id, body)
        return {"ok": ok}

    # --- Gemini AI Assistant (synced PC <-> Phone + EcoSync tool execution) ---
    async def _get_numbered_players() -> list[dict[str, Any]]:
        mstate = await media_ctrl.get_state()
        remotes = hub.get_remote_devices()
        numbered: list[dict[str, Any]] = []
        idx = 1
        for p in mstate.players:
            numbered.append(
                {
                    "num": idx,
                    "target": "pc",
                    "device_id": "",
                    "player_id": p.player_id,
                    "name": p.name,
                    "title": p.title,
                    "artist": p.artist,
                    "status": p.status,
                    "position_ms": p.position_ms,
                }
            )
            idx += 1
        for dev in remotes:
            for rp in dev.get("players") or []:
                numbered.append(
                    {
                        "num": idx,
                        "target": "phone",
                        "device_id": str(dev.get("device_id") or ""),
                        "player_id": str(rp.get("player_id") or ""),
                        "name": str(rp.get("name") or "Телефон"),
                        "title": str(rp.get("title") or ""),
                        "artist": str(rp.get("artist") or ""),
                        "status": str(rp.get("status") or ""),
                        "position_ms": int(rp.get("position_ms") or 0),
                    }
                )
                idx += 1
        return numbered

    async def _ai_context_provider() -> str:
        mstate = await media_ctrl.get_state()
        astate = await bt_ctrl.get_state()
        remotes = hub.get_remote_devices()
        numbered = await _get_numbered_players()
        lines = [
            f"Громкость ПК: {mstate.system_volume}% ({'MUTE' if mstate.muted else 'вкл'})",
        ]
        if numbered:
            p_str = "; ".join(
                f"#{p['num']} [{'ПК' if p['target'] == 'pc' else 'Тел'} · {p['name']}] «{p['title']}» ({p['status']})"
                for p in numbered
            )
            lines.append(f"Плееры (по номерам): {p_str}")
        else:
            lines.append("Плееры: нет активных")

        if remotes:
            r = remotes[0]
            lines.append(f"Телефон подключён: {r.get('name', 'Android')}")
            r_bt = r.get("audio_devices") or []
            if r_bt:
                rb_str = ", ".join(f"{d.get('name')} ({'подкл' if d.get('connected') else 'откл'})" for d in r_bt)
                lines.append(f"Наушники телефона: {rb_str}")
        else:
            lines.append("Телефон: офлайн")

        if astate.devices:
            b_str = ", ".join(
                f"{d.name} ({'подкл' if d.connected else 'откл'}{f', {d.battery}%' if d.battery is not None else ''})"
                for d in astate.devices
            )
            lines.append(f"Наушники ПК: {b_str}")

        recent_files = file_store.list_files()[:8]
        if recent_files:
            f_str = ", ".join(f.name for f in recent_files)
            lines.append(f"Прикреплённые файлы: {f_str}")
        return "\n".join(lines)

    async def _ai_tool_executor(name: str, args: dict[str, Any]) -> dict[str, Any]:
        if name == "media_control":
            action = str(args.get("action") or "play_pause")
            target = str(args.get("target") or "pc").lower()
            player_hint = str(args.get("player_name") or "").lower().strip()
            raw_pnum = args.get("player_number")
            player_num = int(raw_pnum) if raw_pnum is not None else None
            val = args.get("value")
            num_val = float(val) if val is not None else None

            def _matches_player(pname: str, title: str, hint: str) -> bool:
                if not hint:
                    return False
                hay = f"{pname} {title}".lower()
                if hint in hay:
                    return True
                if any(k in hint for k in ("ютуб", "youtube", "браузер", "firefox")):
                    return any(k in hay for k in ("youtube", "firefox", "chrome", "chromium"))
                if any(k in hint for k in ("яндекс", "yandex", "музык", "music")):
                    return any(k in hay for k in ("яндекс", "yandex", "music"))
                return False

            chosen_by_num = None
            if player_num is not None:
                numbered = await _get_numbered_players()
                chosen_by_num = next((p for p in numbered if p["num"] == player_num), None)
                if chosen_by_num is None:
                    return {"ok": False, "summary": f"Плеер #{player_num} не найден"}
                target = chosen_by_num["target"]

            if target == "phone":
                remotes = hub.get_remote_devices()
                if not remotes:
                    return {"ok": False, "summary": "Телефон офлайн"}
                r = remotes[0]
                dev_id = chosen_by_num["device_id"] if chosen_by_num else str(r.get("device_id") or "")
                pid = chosen_by_num["player_id"] if chosen_by_num else ""
                p_label = f"#{chosen_by_num['num']} {chosen_by_num['name']}" if chosen_by_num else "Телефон"
                if not chosen_by_num and player_hint:
                    for rp in r.get("players") or []:
                        if _matches_player(str(rp.get("name") or ""), str(rp.get("title") or ""), player_hint):
                            pid = str(rp.get("player_id") or "")
                            p_label = f"Тел · {rp.get('name')}"
                            break
                send_val = (num_val * 1000.0) if (action == "set_position" and num_val is not None) else num_val
                ok = await hub.send_remote_command(
                    dev_id,
                    {"kind": "media", "action": action, "mac": pid, "value": send_val},
                )
                return {"ok": ok, "summary": f"{p_label}: {action}" + (f" ({num_val:g})" if num_val is not None else "")}

            mstate = await media_ctrl.get_state()
            if action == "volume_delta":
                delta = num_val if num_val is not None else 10.0
                next_vol = max(0, min(100, int(round((mstate.system_volume or 0) + delta))))
                ok = await media_ctrl.execute(MediaCommand(action="system_volume", value=float(next_vol)))
                state = await media_ctrl.get_state()
                await hub.broadcast("media.state", state.model_dump())
                return {"ok": ok, "summary": f"Громкость ПК: {next_vol}%"}

            pid = chosen_by_num["player_id"] if chosen_by_num else ""
            matched_name = f"#{chosen_by_num['num']} {chosen_by_num['name']}" if chosen_by_num else ""
            if not chosen_by_num and player_hint:
                for p in mstate.players:
                    if _matches_player(p.name, p.title, player_hint):
                        pid = p.player_id
                        matched_name = p.name
                        break
            send_val = (num_val * 1000.0) if (action == "set_position" and num_val is not None) else num_val
            ok = await media_ctrl.execute(MediaCommand(action=action, player_id=pid, value=send_val))
            state = await media_ctrl.get_state()
            await hub.broadcast("media.state", state.model_dump())
            prefix = matched_name or "ПК"
            if action == "system_volume" and num_val is not None:
                label = f"Громкость ПК: {int(num_val)}%"
            elif action == "set_position" and num_val is not None:
                mm, ss = divmod(max(0, int(num_val)), 60)
                label = f"{prefix}: перемотка {mm}:{ss:02d}"
            elif action == "seek_relative" and num_val is not None:
                sign = "+" if num_val >= 0 else ""
                label = f"{prefix}: {sign}{int(num_val)}с"
            else:
                label = f"{prefix}: {action}"
            return {"ok": ok, "summary": label}

        if name == "transfer_headphones":
            direction = str(args.get("direction") or "to_phone").lower()
            hint = str(args.get("device_name") or "").lower()
            astate = await bt_ctrl.get_state()
            remotes = hub.get_remote_devices()
            phone_devs = (remotes[0].get("audio_devices") or []) if remotes else []

            chosen_mac = ""
            chosen_name = ""
            all_devs = [{"mac": d.mac, "name": d.name, "connected": d.connected} for d in astate.devices]
            for pd in phone_devs:
                if not any(x["mac"].upper() == str(pd.get("mac") or "").upper() for x in all_devs):
                    all_devs.append(
                        {"mac": str(pd.get("mac") or ""), "name": str(pd.get("name") or ""), "connected": bool(pd.get("connected"))}
                    )

            if hint:
                for d in all_devs:
                    if hint in d["name"].lower():
                        chosen_mac, chosen_name = d["mac"], d["name"]
                        break
            if not chosen_mac:
                active = next((d for d in all_devs if d["connected"]), None) or (all_devs[0] if all_devs else None)
                if active:
                    chosen_mac, chosen_name = active["mac"], active["name"]
            if not chosen_mac:
                return {"ok": False, "summary": "Наушники не найдены"}

            if direction in ("to_pc", "to_phone"):
                res = await api_audio_transfer({"direction": direction, "mac": chosen_mac})
                arrow = "ПК" if direction == "to_pc" else "Телефон"
                return {"ok": bool(res.get("ok")), "summary": f"{chosen_name} → {arrow}", "message": res.get("message", "")}

            res = await api_audio_command(AudioCommand(action=direction, mac=chosen_mac))
            return {"ok": bool(res.get("ok")), "summary": f"{chosen_name}: {direction}", "message": res.get("message", "")}

        if name == "handoff_media":
            target = str(args.get("target") or "phone").lower()
            if target == "to_phone":
                target = "phone"
            elif target == "to_pc":
                target = "pc"
            body: dict[str, Any] = {"target": target}
            raw_pnum = args.get("player_number")
            if raw_pnum is not None:
                numbered = await _get_numbered_players()
                chosen = next((p for p in numbered if p["num"] == int(raw_pnum)), None)
                if chosen is None:
                    return {"ok": False, "summary": f"Плеер #{int(raw_pnum)} не найден"}
                if chosen["target"] == "pc":
                    body["player_id"] = chosen["player_id"]
                else:
                    body.update(
                        {
                            "target_id": chosen["device_id"],
                            "player_name": chosen["name"],
                            "title": chosen["title"],
                            "artist": chosen["artist"],
                            "position_ms": chosen["position_ms"],
                        }
                    )
            res = await api_unified_handoff(body)
            return {"ok": bool(res.get("ok")), "summary": res.get("message") or f"Перевод → {target}"}

        if name == "open_url":
            url = str(args.get("url") or "").strip()
            target = str(args.get("target") or "pc").lower()
            res = await api_media_open_url({"url": url, "target": target})
            return {"ok": bool(res.get("ok")), "summary": f"Открыто на {'телефоне' if target == 'phone' else 'ПК'}"}

        if name == "send_clipboard":
            txt = str(args.get("text") or "")
            updated = await clipboard.set_clipboard(text=txt, source_name="Gemini", broadcast=False)
            await hub.broadcast("clipboard.update", updated.model_dump())
            return {"ok": True, "summary": "Отправлено в буфер обмена"}

        if name == "attach_file":
            src = str(args.get("source") or "").lower()
            raw_path = str(args.get("path") or "").strip()
            if src == "clipboard" or not raw_path:
                res = await api_paste_files_from_clipboard()
                cnt = int(res.get("count") or 0)
                if cnt > 0:
                    names = ", ".join(f["name"] for f in res.get("files") or [])
                    return {"ok": True, "summary": f"Прикреплено из буфера: {names}"}
                return {"ok": False, "summary": "В буфере обмена ПК нет файла"}

            candidate = Path(raw_path).expanduser()
            if not candidate.is_file():
                for base in (Path.home() / "Downloads", Path.home() / "Desktop", Path.home() / "Documents", cfg.download_dir):
                    if not base.exists():
                        continue
                    direct = base / raw_path
                    if direct.is_file():
                        candidate = direct
                        break
                    matches = [p for p in base.iterdir() if p.is_file() and raw_path.lower() in p.name.lower()]
                    if matches:
                        matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
                        candidate = matches[0]
                        break
            if not candidate.is_file():
                return {"ok": False, "summary": f"Файл не найден: {raw_path}"}

            async def _iter_local(fp=candidate):
                with fp.open("rb") as f:
                    while True:
                        chunk = f.read(256 * 1024)
                        if not chunk:
                            break
                        yield chunk

            rec = await file_store.save_stream(candidate.name, _iter_local(), "Gemini")
            await hub.broadcast("file.added", rec.model_dump())
            return {"ok": True, "summary": f"Прикреплён файл: {rec.name}"}

        if name == "copy_attached_file":
            hint = str(args.get("file_name") or "").lower().strip()
            files = file_store.list_files()
            target_rec = None
            if hint:
                target_rec = next((f for f in files if hint in f.name.lower()), None)
            elif files:
                target_rec = files[0]
            if not target_rec:
                return {"ok": False, "summary": "Прикреплённый файл не найден"}
            res = await api_copy_file(target_rec.id)
            return {"ok": bool(res.get("ok")), "summary": f"Скопировано: {target_rec.name}"}

        if name == "delete_attached_file":
            delete_all = bool(args.get("delete_all", False))
            hint = str(args.get("file_name") or "").lower().strip()
            files = file_store.list_files()
            if not files:
                return {"ok": False, "summary": "Список файлов уже пуст"}
            if delete_all:
                res = await api_clear_files()
                return {"ok": True, "summary": f"Удалены все файлы ({res['deleted']})"}
            target_rec = next((f for f in files if hint in f.name.lower()), None) if hint else files[0]
            if not target_rec:
                return {"ok": False, "summary": f"Файл не найден: {hint}"}
            ok = file_store.delete_file(target_rec.id)
            if ok:
                await hub.broadcast("file.deleted", {"id": target_rec.id})
            return {"ok": ok, "summary": f"Удалён файл: {target_rec.name}"}

        return {"ok": False, "summary": f"Неизвестная команда: {name}"}

    ai_assistant = EcoAiAssistant(
        config_path=Path.home() / ".config" / "ecosync" / "ai_config.json",
        context_provider=_ai_context_provider,
        tool_executor=_ai_tool_executor,
    )

    @app.get("/api/ai/state", dependencies=[Depends(verify_token)])
    async def api_ai_state():
        return ai_assistant.get_public_state()

    @app.post("/api/ai/config", dependencies=[Depends(verify_token)])
    async def api_ai_config(body: dict[str, Any]):
        st = ai_assistant.configure(
            api_key=body.get("api_key"),
            model=body.get("model"),
            voice=body.get("voice"),
            fish_api_key=body.get("fish_api_key"),
            fish_voice_id=body.get("fish_voice_id"),
        )
        await hub.broadcast("ai.state", st)
        return st

    @app.post("/api/ai/clear", dependencies=[Depends(verify_token)])
    async def api_ai_clear():
        st = ai_assistant.clear_history()
        await hub.broadcast("ai.state", st)
        return st

    @app.post("/api/ai/chat", dependencies=[Depends(verify_token)])
    async def api_ai_chat(body: dict[str, Any]):
        text = str(body.get("text") or "").strip()
        source = str(body.get("source") or "ПК")
        res = await ai_assistant.process_request(text=text, source=source)
        await hub.broadcast("ai.state", res["state"])
        return res

    @app.post("/api/ai/voice", dependencies=[Depends(verify_token)])
    async def api_ai_voice(request: Request, source: str = Query(default="ПК")):
        data = await request.body()
        if not data:
            raise HTTPException(status_code=400, detail="Empty audio")
        if len(data) > MAX_AUDIO_BYTES:
            raise HTTPException(status_code=413, detail="Audio too large")
        mime = request.headers.get("Content-Type", "audio/webm").split(";")[0].strip() or "audio/webm"
        res = await ai_assistant.process_request(
            text="",
            source=source,
            audio_bytes=data,
            audio_mime=mime,
        )
        await hub.broadcast("ai.state", res["state"])
        return res

    local_mic_rec: dict[str, Any] = {"proc": None, "path": None}

    @app.post("/api/ai/voice/start", dependencies=[Depends(verify_token)])
    async def api_ai_voice_start():
        old_proc = local_mic_rec.get("proc")
        if old_proc is not None and old_proc.returncode is None:
            try:
                old_proc.terminate()
            except ProcessLookupError:
                pass
        old_path = local_mic_rec.get("path")
        if old_path and Path(old_path).exists():
            try:
                Path(old_path).unlink()
            except OSError:
                pass

        wav_path = Path(tempfile.gettempdir()) / f"ecosync_mic_{uuid.uuid4().hex[:8]}.wav"
        parecord = shutil.which("parecord")
        pw_record = shutil.which("pw-record")
        arecord = shutil.which("arecord")

        if parecord:
            cmd = [parecord, "--file-format=wav", "--channels=1", "--rate=16000", str(wav_path)]
        elif pw_record:
            cmd = [pw_record, "--channels=1", "--rate=16000", str(wav_path)]
        elif arecord:
            cmd = [arecord, "-q", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "wav", str(wav_path)]
        else:
            raise HTTPException(status_code=500, detail="На ПК не найден parecord/pw-record/arecord")

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        local_mic_rec["proc"] = proc
        local_mic_rec["path"] = str(wav_path)
        return {"ok": True}

    @app.post("/api/ai/voice/stop", dependencies=[Depends(verify_token)])
    async def api_ai_voice_stop(source: str = Query(default="ПК")):
        proc = local_mic_rec.get("proc")
        wav_str = local_mic_rec.get("path")
        local_mic_rec["proc"] = None
        local_mic_rec["path"] = None

        if proc is not None and proc.returncode is None:
            try:
                proc.send_signal(signal.SIGINT)
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), timeout=1.0)
                except Exception:
                    pass

        wav_path = Path(wav_str) if wav_str else None
        if not wav_path or not wav_path.exists():
            return {"ok": False, "reply": "Не удалось записать аудио с микрофона ПК", "actions": [], "state": ai_assistant.get_public_state()}

        data = wav_path.read_bytes()
        try:
            wav_path.unlink()
        except OSError:
            pass

        if len(data) < 200:
            return {"ok": False, "reply": "Запись слишком короткая", "actions": [], "state": ai_assistant.get_public_state()}

        res = await ai_assistant.process_request(
            text="",
            source=source,
            audio_bytes=data,
            audio_mime="audio/wav",
        )
        await hub.broadcast("ai.state", res["state"])
        return res

    live_listen_state: dict[str, Any] = {"proc": None, "cancelled": False}

    @app.post("/api/ai/voice/cancel", dependencies=[Depends(verify_token)])
    async def api_ai_voice_cancel():
        live_listen_state["cancelled"] = True
        proc = live_listen_state.get("proc")
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass
        return {"ok": True}

    @app.post("/api/ai/voice/listen", dependencies=[Depends(verify_token)])
    async def api_ai_voice_listen(source: str = Query(default="ПК")):
        """Hands-free voice turn: listens on Linux mic with auto-VAD silence detection, then replies via Gemini."""
        live_listen_state["cancelled"] = False
        parecord = shutil.which("parecord")
        arecord = shutil.which("arecord")
        if parecord:
            cmd = [parecord, "--raw", "--format=s16le", "--channels=1", "--rate=16000", "--latency-msec=80"]
        elif arecord:
            cmd = [arecord, "-q", "-f", "S16_LE", "-r", "16000", "-c", "1", "-t", "raw"]
        else:
            raise HTTPException(status_code=500, detail="На ПК не найден parecord/arecord")

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        live_listen_state["proc"] = proc

        chunk_bytes = 3200  # 100ms at 16kHz 16-bit mono
        pre_buf: deque[bytes] = deque(maxlen=6)
        recorded: list[bytes] = []
        heard_speech = False
        speech_streak = 0
        silence_chunks = 0
        noise_samples: list[float] = []
        threshold = 700.0
        max_wait_chunks = 150   # 15s max waiting for speech
        max_talk_chunks = 200   # 20s max single utterance
        chunks_read = 0

        try:
            assert proc.stdout is not None
            while not live_listen_state["cancelled"]:
                try:
                    chunk = await asyncio.wait_for(proc.stdout.readexactly(chunk_bytes), timeout=1.5)
                except (asyncio.TimeoutError, asyncio.IncompleteReadError):
                    break

                chunks_read += 1
                samples = struct.unpack(f"<{len(chunk) // 2}h", chunk)
                rms = math.sqrt(sum(s * s for s in samples) / max(1, len(samples)))

                if not heard_speech:
                    pre_buf.append(chunk)
                    if len(noise_samples) < 5:
                        noise_samples.append(rms)
                        avg_noise = sum(noise_samples) / len(noise_samples)
                        threshold = max(650.0, min(3200.0, avg_noise * 2.8 + 260.0))
                        continue
                    if rms > threshold:
                        speech_streak += 1
                        if speech_streak >= 3:  # Require 300ms of sustained speech (ignores clicks/hum/silence)
                            heard_speech = True
                            recorded.extend(pre_buf)
                            silence_chunks = 0
                    else:
                        speech_streak = 0
                    if not heard_speech and chunks_read >= max_wait_chunks:
                        break
                else:
                    recorded.append(chunk)
                    if rms < threshold * 0.72:
                        silence_chunks += 1
                        if silence_chunks >= 9:  # 0.9s of silence -> user finished speaking
                            break
                    else:
                        silence_chunks = 0
                    if len(recorded) >= max_talk_chunks:
                        break
        finally:
            live_listen_state["proc"] = None
            if proc.returncode is None:
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), timeout=1.0)
                except Exception:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass

        if live_listen_state["cancelled"]:
            return {"ok": True, "cancelled": True, "heard_speech": False, "state": ai_assistant.get_public_state()}

        if not heard_speech or len(recorded) < 6:
            return {"ok": True, "heard_speech": False, "state": ai_assistant.get_public_state()}

        wav_bytes = ai_assistant._pcm_to_wav(b"".join(recorded), sample_rate=16000)
        res = await ai_assistant.process_request(
            text="",
            source=source,
            audio_bytes=wav_bytes,
            audio_mime="audio/wav",
            dialogue_mode=True,
        )
        res["heard_speech"] = True
        await hub.broadcast("ai.state", res["state"])
        return res

    @app.post("/api/ai/tts", dependencies=[Depends(verify_token)])
    async def api_ai_tts(body: dict[str, Any]):
        text = str(body.get("text") or "").strip()
        voice = str(body.get("voice") or "").strip()
        if not text:
            raise HTTPException(status_code=400, detail="Empty text")
        try:
            audio_bytes, mime = await ai_assistant.synthesize_speech(text, voice=voice)
            return Response(content=audio_bytes, media_type=mime, headers={"Cache-Control": "no-store"})
        except Exception as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket, token: str = Query(default="")):
        if cfg.auth_token and token != cfg.auth_token:
            await ws.close(code=4401)
            return

        await hub.connect(ws)
        try:
            media_state = await media_ctrl.get_state()
            audio_state = await bt_ctrl.get_state()
            await hub.send_to(
                ws,
                "hello",
                {
                    "device": DeviceInfo(
                        device_id=cfg.device_id,
                        name=cfg.device_name,
                        os=cfg.os_name,
                        http_port=cfg.http_port,
                        ips=get_local_ips(),
                        auth_required=bool(cfg.auth_token),
                    ).model_dump(),
                    "peers": [p.model_dump() for p in discovery.list_peers()],
                    "clipboard": clipboard.current.model_dump(),
                    "files": [f.model_dump() for f in file_store.list_files()],
                    "media": media_state.model_dump(),
                    "audio": audio_state.model_dump(),
                    "remote_devices": hub.get_remote_devices(),
                    "browser_state": dict(browser_media_state),
                    "exclusive_mode": exclusive_mode["enabled"],
                    "ai": ai_assistant.get_public_state(),
                },
            )

            while True:
                raw = await ws.receive_text()
                try:
                    msg: dict[str, Any] = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                msg_type = msg.get("type", "")
                payload = msg.get("payload") or {}

                if msg_type == "clipboard.update" and "text" in payload:
                    updated = await clipboard.set_clipboard(
                        text=str(payload["text"]),
                        source_name=str(payload.get("source_name") or "Web Client"),
                        broadcast=False,
                    )
                    await hub.broadcast("clipboard.update", updated.model_dump())
                    await hub.propagate_clipboard_to_peers(discovery.list_peers(), updated)

                elif msg_type == "media.command":
                    cmd = MediaCommand(**payload)
                    await media_ctrl.execute(cmd)
                    state = await media_ctrl.get_state()
                    await hub.broadcast("media.state", state.model_dump())

                elif msg_type == "audio.command":
                    cmd = AudioCommand(**payload)
                    await bt_ctrl.execute(cmd)
                    state = await bt_ctrl.get_state()
                    await hub.broadcast("audio.state", state.model_dump())

                elif msg_type == "remote.register":
                    await hub.register_remote_state(ws, payload)
                    await _resolve_multipoint_conflicts()

                elif msg_type == "remote.command":
                    target_id = str(payload.get("target_id") or "")
                    await hub.send_remote_command(target_id, payload)

        except WebSocketDisconnect:
            pass
        finally:
            hub.disconnect(ws)
            await hub.broadcast("remote.state", {"devices": hub.get_remote_devices()})

    return app


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    settings = Settings()
    ips = get_local_ips()
    print("\n=== EcoSync Daemon ===")
    print(f"Устройство : {settings.device_name} ({settings.device_id})")
    print(f"Файлы      : {settings.download_dir}")
    for ip in ips:
        print(f"Открой URL : http://{ip}:{settings.http_port}")
    print("======================\n")

    app = create_app(settings=settings, enable_background=True)
    uvicorn.run(app, host=settings.host, port=settings.http_port, log_level="warning")
