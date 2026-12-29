from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field


class EcoBaseModel(BaseModel):
    """Pydantic v1/v2 compatibility base model."""

    if not hasattr(BaseModel, "model_dump"):
        def model_dump(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            return self.dict(*args, **kwargs)

    if not hasattr(BaseModel, "model_dump_json"):
        def model_dump_json(self, *args: Any, **kwargs: Any) -> str:
            return self.json(*args, **kwargs)


class DeviceInfo(EcoBaseModel):
    device_id: str
    name: str
    os: str
    http_port: int
    ips: list[str]
    auth_required: bool = False
    version: str = "0.1.0"


class PeerInfo(EcoBaseModel):
    device_id: str
    name: str
    os: str
    ip: str
    http_port: int
    last_seen: float
    manual: bool = False

    @property
    def base_url(self) -> str:
        return f"http://{self.ip}:{self.http_port}"


class ManualPeerRequest(EcoBaseModel):
    ip: str
    http_port: int = 8765
    name: str | None = None


class ClipboardPayload(EcoBaseModel):
    kind: Literal["text", "image"] = "text"
    text: str = ""
    sha256: str = ""
    source_name: str = ""
    timestamp: float = 0.0
    image_mime: str = ""
    image_rev: str = ""


class FileRecord(EcoBaseModel):
    id: str
    name: str
    size: int
    sha256: str
    sender: str
    created_at: float
    mime_type: str = "application/octet-stream"


class MediaPlayerState(EcoBaseModel):
    player_id: str
    name: str
    identity: str = ""
    status: str  # Playing, Paused, Stopped
    title: str = ""
    artist: str = ""
    album: str = ""
    length_ms: int = 0
    position_ms: int = 0
    volume: float | None = None
    art_url: str = ""
    has_local_art: bool = False
    art_rev: str = ""
    track_id: str = ""
    url: str = ""
    can_seek: bool = False
    can_go_next: bool = True
    can_go_previous: bool = True
    is_browser: bool = False


class MediaState(EcoBaseModel):
    players: list[MediaPlayerState] = Field(default_factory=list)
    system_volume: int | None = None
    muted: bool = False


class MediaCommand(EcoBaseModel):
    player_id: str = ""
    action: Literal[
        "play_pause",
        "play",
        "pause",
        "next",
        "previous",
        "seek_relative",
        "set_position",
        "volume",
        "system_volume",
        "mute",
    ]
    value: float | None = None


class AudioDevice(EcoBaseModel):
    mac: str
    name: str
    connected: bool = False
    paired: bool = True
    battery: int | None = None
    kind: Literal["galaxy_buds2", "jbl_770nc", "headphones", "generic"] = "generic"


class AudioState(EcoBaseModel):
    devices: list[AudioDevice] = Field(default_factory=list)
    bluetooth_available: bool = True


class AudioCommand(EcoBaseModel):
    action: Literal["connect", "disconnect", "handoff"]
    mac: str
    from_peer_url: str | None = None


class WSMessage(EcoBaseModel):
    type: str
    source: str
    timestamp: float
    payload: dict[str, Any] = Field(default_factory=dict)
