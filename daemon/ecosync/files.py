from __future__ import annotations

import hashlib
import json
import mimetypes
import time
import uuid
from pathlib import Path
from typing import AsyncIterator

import aiofiles

from .models import FileRecord

CHUNK_SIZE = 256 * 1024  # 256 KB streaming chunks


def _sanitize_filename(name: str) -> str:
    clean = Path(name).name.strip()
    if not clean or clean in {".", ".."}:
        clean = f"file_{uuid.uuid4().hex[:8]}"
    return clean


class FileStore:
    """Streaming file store with SHA-256 verification and persistent manifest."""

    def __init__(self, download_dir: Path) -> None:
        self.download_dir = download_dir
        self.download_dir.mkdir(parents=True, exist_ok=True)
        self._manifest_path = self.download_dir / ".ecosync_manifest.json"
        self._records: dict[str, FileRecord] = {}
        self._load_manifest()

    def _load_manifest(self) -> None:
        if not self._manifest_path.exists():
            return
        try:
            raw = json.loads(self._manifest_path.read_text(encoding="utf-8"))
            for item in raw:
                rec = FileRecord(**item)
                if self.get_path(rec.id, rec.name).exists():
                    self._records[rec.id] = rec
        except Exception:
            self._records = {}

    def _save_manifest(self) -> None:
        data = [rec.model_dump() for rec in self.list_files()]
        self._manifest_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def get_path(self, file_id: str, filename: str) -> Path:
        return self.download_dir / f"{file_id}_{_sanitize_filename(filename)}"

    def list_files(self) -> list[FileRecord]:
        return sorted(self._records.values(), key=lambda r: r.created_at, reverse=True)

    def get_record(self, file_id: str) -> FileRecord | None:
        return self._records.get(file_id)

    async def save_stream(
        self,
        filename: str,
        chunks: AsyncIterator[bytes],
        sender: str,
    ) -> FileRecord:
        safe_name = _sanitize_filename(filename)
        file_id = uuid.uuid4().hex[:10]
        dest = self.get_path(file_id, safe_name)

        hasher = hashlib.sha256()
        total_bytes = 0

        async with aiofiles.open(dest, "wb") as out:
            async for chunk in chunks:
                if not chunk:
                    continue
                hasher.update(chunk)
                total_bytes += len(chunk)
                await out.write(chunk)

        mime_type, _ = mimetypes.guess_type(safe_name)
        record = FileRecord(
            id=file_id,
            name=safe_name,
            size=total_bytes,
            sha256=hasher.hexdigest(),
            sender=sender,
            created_at=time.time(),
            mime_type=mime_type or "application/octet-stream",
        )
        self._records[file_id] = record
        self._save_manifest()
        return record

    def delete_file(self, file_id: str) -> bool:
        rec = self._records.pop(file_id, None)
        if rec is None:
            return False
        path = self.get_path(rec.id, rec.name)
        if path.exists():
            path.unlink()
        self._save_manifest()
        return True
