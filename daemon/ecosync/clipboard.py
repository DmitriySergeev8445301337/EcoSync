from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import os
import shutil
import subprocess
import time
from collections import deque
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import unquote, urlparse

from .models import ClipboardPayload

logger = logging.getLogger("ecosync.clipboard")

MAX_CLIPBOARD_IMAGE_BYTES = 20 * 1024 * 1024  # 20 MB


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256(text: str) -> str:
    return _sha256_bytes(text.encode("utf-8"))


def _to_png_bytes(data: bytes, mime: str) -> tuple[bytes, str]:
    """Convert incoming JPEG/WebP/etc. to PNG so every Linux X11 app accepts Ctrl+V."""
    if mime == "image/png" or data.startswith(b"\x89PNG\r\n\x1a\n"):
        return data, "image/png"
    try:
        from PIL import Image  # type: ignore

        img = Image.open(io.BytesIO(data))
        out = io.BytesIO()
        img.save(out, format="PNG")
        return out.getvalue(), "image/png"
    except Exception:
        return data, mime or "image/png"


class ClipboardManager:
    """Watches and updates the X11 clipboard (text + PNG images via xclip)."""

    def __init__(
        self,
        device_name: str,
        on_change: Callable[[ClipboardPayload], Awaitable[None]] | None = None,
        poll_interval: float = 0.9,
    ) -> None:
        self.device_name = device_name
        self._on_change = on_change
        self._poll_interval = poll_interval
        self._xclip = shutil.which("xclip")
        self._current = ClipboardPayload(kind="text", text="", sha256="", source_name=device_name, timestamp=0.0)
        self._history: deque[ClipboardPayload] = deque(maxlen=20)
        self._image_bytes: bytes | None = None
        self._image_mime: str = "image/png"
        self._task: asyncio.Task | None = None
        self._running = False

    @property
    def current(self) -> ClipboardPayload:
        return self._current

    @property
    def image_bytes(self) -> bytes | None:
        return self._image_bytes

    @property
    def image_mime(self) -> str:
        return self._image_mime

    def history(self) -> list[ClipboardPayload]:
        return list(self._history)

    def _has_display(self) -> bool:
        return bool(self._xclip and os.environ.get("DISPLAY"))

    async def _read_targets(self) -> set[str]:
        if not self._has_display():
            return set()
        try:
            proc = await asyncio.create_subprocess_exec(
                self._xclip,
                "-o",
                "-selection",
                "clipboard",
                "-t",
                "TARGETS",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=1.2)
            if proc.returncode == 0:
                return {line.strip() for line in stdout.decode("utf-8", errors="ignore").splitlines() if line.strip()}
        except (OSError, asyncio.TimeoutError):
            pass
        return set()

    async def _read_system_image(self) -> bytes | None:
        if not self._has_display():
            return None
        try:
            proc = await asyncio.create_subprocess_exec(
                self._xclip,
                "-o",
                "-selection",
                "clipboard",
                "-t",
                "image/png",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=2.5)
            if proc.returncode == 0 and stdout and len(stdout) <= MAX_CLIPBOARD_IMAGE_BYTES:
                return stdout
        except (OSError, asyncio.TimeoutError):
            pass
        return None

    async def _read_system_clipboard(self) -> str | None:
        if not self._has_display():
            return None
        try:
            proc = await asyncio.create_subprocess_exec(
                self._xclip,
                "-o",
                "-selection",
                "clipboard",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=1.5)
            if proc.returncode == 0:
                return stdout.decode("utf-8", errors="replace")
        except (OSError, asyncio.TimeoutError):
            pass
        return None

    async def _write_system_clipboard(self, text: str) -> bool:
        if not self._has_display():
            return False

        def _write_sync() -> bool:
            try:
                proc = subprocess.Popen(
                    [self._xclip, "-i", "-selection", "clipboard"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                assert proc.stdin is not None
                proc.stdin.write(text.encode("utf-8"))
                proc.stdin.close()
                return True
            except OSError:
                return False

        return await asyncio.to_thread(_write_sync)

    async def _write_system_image(self, data: bytes, mime: str = "image/png") -> bool:
        if not self._has_display():
            return False

        def _write_sync() -> bool:
            try:
                proc = subprocess.Popen(
                    [self._xclip, "-i", "-selection", "clipboard", "-t", mime],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                assert proc.stdin is not None
                proc.stdin.write(data)
                proc.stdin.close()
                return True
            except OSError:
                return False

        return await asyncio.to_thread(_write_sync)

    async def copy_file_to_clipboard(self, file_path: Path) -> bool:
        """Put a local file onto the X11 clipboard (works in Nemo, Firefox, Telegram, EcoSync)."""
        if not self._has_display() or not file_path.exists():
            return False

        uri = file_path.resolve().as_uri()

        def _copy_sync() -> bool:
            # Prefer a detached GTK3 helper so BOTH x-special/gnome-copied-files (Nemo) and text/uri-list (browsers/Telegram) are served.
            gtk_script = (
                "import sys, gi\n"
                "gi.require_version('Gtk', '3.0')\n"
                "from gi.repository import Gtk, Gdk\n"
                "uri = sys.argv[1]\n"
                "cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)\n"
                "targets = [\n"
                "  Gtk.TargetEntry.new('x-special/gnome-copied-files', 0, 1),\n"
                "  Gtk.TargetEntry.new('text/uri-list', 0, 2),\n"
                "]\n"
                "def get_fn(clipboard, sel, info, data):\n"
                "  if info == 1:\n"
                "    sel.set(sel.get_target(), 8, ('copy\\n' + uri).encode('utf-8'))\n"
                "  else:\n"
                "    sel.set(sel.get_target(), 8, (uri + '\\r\\n').encode('utf-8'))\n"
                "def clear_fn(clipboard, data):\n"
                "  Gtk.main_quit()\n"
                "cb.set_with_data(targets, get_fn, clear_fn, None)\n"
                "cb.set_can_store(targets)\n"
                "cb.store()\n"
                "Gtk.main()\n"
            )
            try:
                proc = subprocess.Popen(
                    ["python3", "-c", gtk_script, uri],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return proc.pid > 0
            except OSError:
                pass

            # Fallback to xclip text/uri-list
            try:
                proc = subprocess.Popen(
                    [self._xclip, "-i", "-selection", "clipboard", "-t", "text/uri-list"],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                assert proc.stdin is not None
                proc.stdin.write(f"{uri}\r\n".encode("utf-8"))
                proc.stdin.close()
                return True
            except OSError:
                return False

        return await asyncio.to_thread(_copy_sync)

    async def read_system_file_paths(self) -> list[Path]:
        """Read copied file paths from X11 clipboard (text/uri-list or x-special/gnome-copied-files)."""
        if not self._has_display():
            return []
        targets = await self._read_targets()
        target = None
        if "text/uri-list" in targets:
            target = "text/uri-list"
        elif "x-special/gnome-copied-files" in targets:
            target = "x-special/gnome-copied-files"
        if not target:
            return []
        try:
            proc = await asyncio.create_subprocess_exec(
                self._xclip,
                "-o",
                "-selection",
                "clipboard",
                "-t",
                target,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=1.5)
            if proc.returncode != 0 or not stdout:
                return []
            paths: list[Path] = []
            for raw_line in stdout.decode("utf-8", errors="ignore").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or line in ("copy", "cut"):
                    continue
                if line.startswith("file://"):
                    parsed = urlparse(line)
                    p = Path(unquote(parsed.path))
                    if p.is_file():
                        paths.append(p)
            return paths
        except (OSError, asyncio.TimeoutError):
            return []

    async def set_clipboard(
        self,
        text: str,
        source_name: str | None = None,
        broadcast: bool = True,
    ) -> ClipboardPayload:
        digest = _sha256(text)
        payload = ClipboardPayload(
            kind="text",
            text=text,
            sha256=digest,
            source_name=source_name or self.device_name,
            timestamp=time.time(),
        )
        if digest != self._current.sha256 or self._current.kind != "text":
            self._current = payload
            if text:
                self._history.appendleft(payload)
            await self._write_system_clipboard(text)
            if broadcast and self._on_change is not None:
                await self._on_change(payload)
        return self._current

    async def set_image_clipboard(
        self,
        data: bytes,
        mime: str = "image/png",
        source_name: str | None = None,
        broadcast: bool = True,
    ) -> ClipboardPayload:
        png_bytes, out_mime = await asyncio.to_thread(_to_png_bytes, data, mime)
        digest = _sha256_bytes(png_bytes)
        payload = ClipboardPayload(
            kind="image",
            text="",
            sha256=digest,
            source_name=source_name or self.device_name,
            timestamp=time.time(),
            image_mime=out_mime,
            image_rev=digest[:12],
        )
        if digest != self._current.sha256 or self._current.kind != "image":
            self._image_bytes = png_bytes
            self._image_mime = out_mime
            self._current = payload
            await self._write_system_image(png_bytes, out_mime)
            if broadcast and self._on_change is not None:
                await self._on_change(payload)
        return self._current

    async def start(self) -> None:
        self._running = True
        initial = await self._read_system_clipboard()
        if initial:
            self._current = ClipboardPayload(
                kind="text",
                text=initial,
                sha256=_sha256(initial),
                source_name=self.device_name,
                timestamp=time.time(),
            )
            self._history.appendleft(self._current)
        self._task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _poll_loop(self) -> None:
        while self._running:
            await asyncio.sleep(self._poll_interval)
            if not self._has_display():
                continue

            targets = await self._read_targets()
            if "text/uri-list" in targets or "x-special/gnome-copied-files" in targets:
                continue
            if "image/png" in targets:
                img = await self._read_system_image()
                if img:
                    digest = _sha256_bytes(img)
                    if digest != self._current.sha256 or self._current.kind != "image":
                        self._image_bytes = img
                        self._image_mime = "image/png"
                        payload = ClipboardPayload(
                            kind="image",
                            text="",
                            sha256=digest,
                            source_name=self.device_name,
                            timestamp=time.time(),
                            image_mime="image/png",
                            image_rev=digest[:12],
                        )
                        self._current = payload
                        if self._on_change is not None:
                            try:
                                await self._on_change(payload)
                            except Exception as exc:
                                logger.debug("Clipboard image broadcast error: %s", exc)
                continue

            text = await self._read_system_clipboard()
            if text is None or not text:
                continue
            digest = _sha256(text)
            if digest != self._current.sha256 or self._current.kind != "text":
                payload = ClipboardPayload(
                    kind="text",
                    text=text,
                    sha256=digest,
                    source_name=self.device_name,
                    timestamp=time.time(),
                )
                self._current = payload
                self._history.appendleft(payload)
                if self._on_change is not None:
                    try:
                        await self._on_change(payload)
                    except Exception as exc:
                        logger.debug("Clipboard broadcast error: %s", exc)
