from __future__ import annotations

import asyncio
import hashlib
import json
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import uvicorn
import websockets

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "daemon"))

from ecosync.app import create_app
from ecosync.bluetooth import classify_device
from ecosync.config import Settings
from ecosync.files import FileStore


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class TestUnitHelpers(unittest.TestCase):
    def test_classify_headphones(self) -> None:
        self.assertEqual(classify_device("Galaxy Buds2 (A1B2)"), "galaxy_buds2")
        self.assertEqual(classify_device("Samsung Galaxy Buds 2"), "galaxy_buds2")
        self.assertEqual(classify_device("JBL TUNE 770NC"), "jbl_770nc")
        self.assertEqual(classify_device("Sony WH-1000XM5"), "headphones")
        self.assertEqual(classify_device("Logitech MX Master 3"), "generic")

    def test_file_store_sanitizes_path_traversal(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                store = FileStore(Path(tmp))

                async def gen():
                    yield b"hello "
                    yield b"world"

                rec = await store.save_stream("../../etc/passwd", gen(), "test")
                self.assertEqual(rec.name, "passwd")
                self.assertEqual(rec.size, 11)
                self.assertEqual(rec.sha256, hashlib.sha256(b"hello world").hexdigest())
                saved = store.get_path(rec.id, rec.name)
                self.assertEqual(saved.parent, Path(tmp))
                self.assertTrue(saved.exists())

        asyncio.run(_run())


class TestDaemonIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        base = Path(self.tmp_dir.name)
        self.port = _free_port()
        self.token = "secret-test-token"
        self.settings = Settings(
            config_dir=base / "cfg",
            download_dir=base / "downloads",
            device_name="test-mint-pc",
            host="127.0.0.1",
            http_port=self.port,
            auth_token=self.token,
        )
        self.app = create_app(settings=self.settings, enable_background=False)
        self.config = uvicorn.Config(
            self.app,
            host="127.0.0.1",
            port=self.port,
            log_level="error",
        )
        self.server = uvicorn.Server(self.config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()

        deadline = time.time() + 5.0
        while not self.server.started and time.time() < deadline:
            time.sleep(0.05)
        if not self.server.started:
            raise RuntimeError("Uvicorn test server failed to start")

    def tearDown(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=3.0)
        self.tmp_dir.cleanup()

    def _url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def _request(self, method: str, path: str, data: bytes | None = None, headers: dict | None = None):
        hdrs = {"X-EcoSync-Token": self.token}
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(self._url(path), data=data, headers=hdrs, method=method)
        return urllib.request.urlopen(req, timeout=5.0)

    def test_info_and_auth_guard(self) -> None:
        # /api/info is public
        with urllib.request.urlopen(self._url("/api/info"), timeout=5.0) as resp:
            info = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(info["name"], "test-mint-pc")
        self.assertTrue(info["auth_required"])

        # /api/files without token must return 401
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(self._url("/api/files"), timeout=5.0)
        self.assertEqual(ctx.exception.code, 401)

    def test_clipboard_and_file_streaming_roundtrip(self) -> None:
        # 1. Clipboard POST + GET
        payload = json.dumps({"text": "Привет, EcoSync!", "source_name": "Android"}).encode("utf-8")
        with self._request("POST", "/api/clipboard", data=payload, headers={"Content-Type": "application/json"}) as resp:
            updated = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(updated["text"], "Привет, EcoSync!")

        with self._request("GET", "/api/clipboard") as resp:
            clip = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(clip["current"]["text"], "Привет, EcoSync!")

        # 2. Streaming file upload + download + SHA-256 check + delete
        blob = b"EcoSync binary payload " * 20000  # ~460 KB
        expected_hash = hashlib.sha256(blob).hexdigest()
        with self._request("POST", "/api/files/upload?filename=track.flac&sender=Phone", data=blob) as resp:
            rec = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(rec["name"], "track.flac")
        self.assertEqual(rec["size"], len(blob))
        self.assertEqual(rec["sha256"], expected_hash)

        with self._request("GET", f"/api/files/{rec['id']}/download") as resp:
            downloaded = resp.read()
        self.assertEqual(downloaded, blob)

        with self._request("DELETE", f"/api/files/{rec['id']}") as resp:
            deleted = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(deleted["deleted"])

    def test_image_clipboard_roundtrip(self) -> None:
        # 1x1 valid PNG pixel
        png_bytes = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
            b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
        )
        with self._request(
            "POST",
            "/api/clipboard/image?sender=Android",
            data=png_bytes,
            headers={"Content-Type": "image/png"},
        ) as resp:
            meta = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(meta["kind"], "image")
        self.assertEqual(meta["image_mime"], "image/png")
        self.assertTrue(meta["image_rev"])

        with self._request("GET", "/api/clipboard/image") as resp:
            fetched = resp.read()
        self.assertEqual(fetched, png_bytes)

    def test_websocket_hello_and_clipboard_broadcast(self) -> None:
        async def _ws_flow() -> None:
            uri = f"ws://127.0.0.1:{self.port}/ws?token={self.token}"
            async with websockets.connect(uri) as ws:
                hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=3.0))
                self.assertEqual(hello["type"], "hello")
                self.assertEqual(hello["payload"]["device"]["name"], "test-mint-pc")

                await ws.send(
                    json.dumps(
                        {
                            "type": "clipboard.update",
                            "payload": {"text": "Synced via WS", "source_name": "Laptop"},
                        }
                    )
                )
                update = json.loads(await asyncio.wait_for(ws.recv(), timeout=3.0))
                self.assertEqual(update["type"], "clipboard.update")
                self.assertEqual(update["payload"]["text"], "Synced via WS")

        asyncio.run(_ws_flow())

    def test_manual_peer_and_web_ui(self) -> None:
        body = json.dumps({"ip": "192.168.43.1", "http_port": 8765, "name": "Android Hotspot"}).encode("utf-8")
        with self._request("POST", "/api/peers/manual", data=body, headers={"Content-Type": "application/json"}) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(data["peer"]["ip"], "192.168.43.1")

        with urllib.request.urlopen(self._url("/"), timeout=5.0) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn("EcoSync", html)
        self.assertIn("YouTube", html)

    def test_media_seek_and_art_endpoints(self) -> None:
        # Seek commands should validate and return structured state even without active DBus players
        for action, val in [("seek_relative", 10.0), ("set_position", 30000.0)]:
            body = json.dumps({"action": action, "player_id": "", "value": val}).encode("utf-8")
            with self._request("POST", "/api/media/command", data=body, headers={"Content-Type": "application/json"}) as resp:
                res = json.loads(resp.read().decode("utf-8"))
            self.assertIn("state", res)

        # Missing art should return 404 cleanly
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._request("GET", "/api/media/art?player_id=nonexistent")
        self.assertEqual(ctx.exception.code, 404)

    def test_two_way_android_remote_relay(self) -> None:
        async def _relay_flow() -> None:
            uri = f"ws://127.0.0.1:{self.port}/ws?token={self.token}"
            async with websockets.connect(uri) as phone_ws:
                await asyncio.wait_for(phone_ws.recv(), timeout=3.0)  # hello

                await phone_ws.send(
                    json.dumps(
                        {
                            "type": "remote.register",
                            "payload": {
                                "device_id": "android-pixel",
                                "name": "Pixel",
                                "players": [{"name": "YouTube", "title": "Test Video", "status": "Playing"}],
                                "audio_devices": [{"mac": "AA:BB:CC:DD:EE:FF", "name": "Galaxy Buds2", "connected": True}],
                            },
                        }
                    )
                )
                state_evt = json.loads(await asyncio.wait_for(phone_ws.recv(), timeout=3.0))
                self.assertEqual(state_evt["type"], "remote.state")
                self.assertEqual(len(state_evt["payload"]["devices"]), 1)

                # Send a command from PC REST API -> should arrive on phone WebSocket
                cmd_body = json.dumps(
                    {"target_id": "android-pixel", "kind": "audio", "action": "disconnect", "mac": "AA:BB:CC:DD:EE:FF"}
                ).encode("utf-8")
                with self._request("POST", "/api/remote/command", data=cmd_body, headers={"Content-Type": "application/json"}) as resp:
                    res = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(res["ok"])

                cmd_evt = json.loads(await asyncio.wait_for(phone_ws.recv(), timeout=3.0))
                self.assertEqual(cmd_evt["type"], "remote.command")
                self.assertEqual(cmd_evt["payload"]["action"], "disconnect")

                # Push browser extension state (YouTube with exact second) -> call /api/handoff
                bs_body = json.dumps(
                    {
                        "source": "YouTube",
                        "title": "Test Clip",
                        "url": "https://www.youtube.com/watch?v=abc123",
                        "handoff_url": "https://www.youtube.com/watch?v=abc123&t=95s",
                        "position_sec": 95,
                        "playing": True,
                    }
                ).encode("utf-8")
                req = urllib.request.Request(
                    self._url("/api/media/browser_state"),
                    data=bs_body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5.0) as resp:
                    self.assertTrue(json.loads(resp.read().decode("utf-8"))["ok"])

                bs_evt = json.loads(await asyncio.wait_for(phone_ws.recv(), timeout=3.0))
                self.assertEqual(bs_evt["type"], "browser.state")

                ho_body = json.dumps({"target": "phone"}).encode("utf-8")
                with self._request("POST", "/api/handoff", data=ho_body, headers={"Content-Type": "application/json"}) as resp:
                    ho_res = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(ho_res["ok"])
                self.assertEqual(ho_res["opened_url"], "https://www.youtube.com/watch?v=abc123&t=95s")

                open_evt = json.loads(await asyncio.wait_for(phone_ws.recv(), timeout=3.0))
                self.assertEqual(open_evt["type"], "remote.command")
                self.assertEqual(open_evt["payload"]["kind"], "open_url")
                self.assertEqual(open_evt["payload"]["mac"], "https://www.youtube.com/watch?v=abc123&t=95s")

        asyncio.run(_relay_flow())


if __name__ == "__main__":
    unittest.main()
