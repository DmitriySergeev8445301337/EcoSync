from __future__ import annotations

import hashlib
import os
import platform
import socket
import uuid
from dataclasses import dataclass, field
from pathlib import Path


def _load_or_create_device_id(config_dir: Path) -> str:
    id_file = config_dir / "device_id"
    if id_file.exists():
        stored = id_file.read_text(encoding="utf-8").strip()
        if stored:
            return stored
    config_dir.mkdir(parents=True, exist_ok=True)
    raw = f"{socket.gethostname()}-{uuid.getnode()}-{uuid.uuid4().hex[:8]}"
    device_id = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    id_file.write_text(device_id, encoding="utf-8")
    return device_id


def get_local_ips() -> list[str]:
    import subprocess

    lan_ips: list[str] = []
    other_ips: list[str] = []

    # Read all global IPv4 addresses from Linux iproute2 (prioritize Wi-Fi/Ethernet over VPN/Docker)
    try:
        out = subprocess.check_output(
            ["ip", "-4", "-o", "addr", "show", "scope", "global"],
            text=True,
            timeout=2.0,
        )
        for line in out.splitlines():
            parts = line.split()
            if len(parts) < 4:
                continue
            iface = parts[1]
            ip = parts[3].split("/")[0]
            if ip.startswith("127."):
                continue
            if iface.startswith(("wl", "en", "eth", "usb")):
                if ip not in lan_ips:
                    lan_ips.append(ip)
            elif not iface.startswith(("docker", "br-", "veth")):
                if ip not in other_ips:
                    other_ips.append(ip)
    except Exception:
        pass

    # Fallback via UDP outbound socket
    if not lan_ips and not other_ips:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("8.8.8.8", 80))
                ip = s.getsockname()[0]
                if ip and not ip.startswith("127."):
                    lan_ips.append(ip)
        except OSError:
            pass

    result = lan_ips + [ip for ip in other_ips if ip not in lan_ips]
    return result if result else ["127.0.0.1"]


@dataclass
class Settings:
    config_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("ECOSYNC_CONFIG_DIR", Path.home() / ".config" / "ecosync")
        )
    )
    download_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("ECOSYNC_DOWNLOAD_DIR", Path.home() / "Downloads" / "EcoSync")
        )
    )
    device_name: str = field(
        default_factory=lambda: os.environ.get("ECOSYNC_NAME", socket.gethostname())
    )
    host: str = field(default_factory=lambda: os.environ.get("ECOSYNC_HOST", "0.0.0.0"))
    http_port: int = field(
        default_factory=lambda: int(os.environ.get("ECOSYNC_PORT", "8765"))
    )
    discovery_port: int = field(
        default_factory=lambda: int(os.environ.get("ECOSYNC_DISCOVERY_PORT", "8766"))
    )
    auth_token: str = field(default_factory=lambda: os.environ.get("ECOSYNC_TOKEN", ""))
    os_name: str = field(default_factory=lambda: platform.system().lower())
    device_id: str = field(default="")

    def __post_init__(self) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.download_dir.mkdir(parents=True, exist_ok=True)
        if not self.device_id:
            self.device_id = _load_or_create_device_id(self.config_dir)
