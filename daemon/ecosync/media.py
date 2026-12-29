from __future__ import annotations

import asyncio
import logging
import re
import shutil
from pathlib import Path
from urllib.parse import unquote, urlparse

from .models import MediaCommand, MediaPlayerState, MediaState

logger = logging.getLogger("ecosync.media")

MPRIS_PREFIX = "org.mpris.MediaPlayer2."
MPRIS_PATH = "/org/mpris/MediaPlayer2"
ROOT_IFACE = "org.mpris.MediaPlayer2"
PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
PROPS_IFACE = "org.freedesktop.DBus.Properties"

BROWSER_HINTS = ("chromium", "chrome", "firefox", "brave", "vivaldi", "opera", "edge", "zen", "floorp")


def _extract_local_art_path(art_url: str) -> Path | None:
    if not art_url.startswith("file://"):
        return None
    parsed = urlparse(art_url)
    path = Path(unquote(parsed.path))
    if path.exists() and path.is_file():
        return path
    return None


class MediaController:
    """Controls Linux Mint media players (YouTube/browsers, Spotify, VLC) via D-Bus MPRIS."""

    def __init__(self) -> None:
        self._pactl = shutil.which("pactl")
        self._local_art_paths: dict[str, Path] = {}
        self._cached_lengths: dict[tuple[str, str], int] = {}

    def get_local_art_path(self, player_id: str) -> Path | None:
        path = self._local_art_paths.get(player_id)
        if path and path.exists() and path.is_file():
            return path
        return None

    def _query_mpris_sync(self) -> list[MediaPlayerState]:
        try:
            import dbus  # type: ignore
        except ImportError:
            return []

        players: list[MediaPlayerState] = []
        try:
            bus = dbus.SessionBus()
            names = [str(n) for n in bus.list_names() if str(n).startswith(MPRIS_PREFIX)]
        except Exception:
            return []

        new_art_map: dict[str, Path] = {}

        for bus_name in names:
            try:
                proxy = bus.get_object(bus_name, MPRIS_PATH)
                props = dbus.Interface(proxy, PROPS_IFACE)

                try:
                    all_player = props.GetAll(PLAYER_IFACE)
                except Exception:
                    all_player = {}

                try:
                    identity = str(props.Get(ROOT_IFACE, "Identity"))
                except Exception:
                    identity = ""

                metadata = all_player.get("Metadata") or {}
                status = str(all_player.get("PlaybackStatus") or "Stopped")

                # Always fetch live Position directly (GetAll can return stale/missing Position in browsers)
                try:
                    position_us = int(props.Get(PLAYER_IFACE, "Position"))
                except Exception:
                    position_us = int(all_player.get("Position") or 0)

                try:
                    vol_raw = all_player.get("Volume")
                    volume = float(vol_raw) if vol_raw is not None else None
                except Exception:
                    volume = None

                title = str(metadata.get("xesam:title", "")).strip()
                raw_artists = metadata.get("xesam:artist", [])
                if isinstance(raw_artists, (list, tuple)):
                    artist = ", ".join(str(a) for a in raw_artists if str(a).strip())
                else:
                    artist = str(raw_artists).strip()
                album = str(metadata.get("xesam:album", "")).strip()
                length_us = int(metadata.get("mpris:length", 0) or 0)
                art_url = str(metadata.get("mpris:artUrl", "")).strip()
                track_id = str(metadata.get("mpris:trackid", "")).strip()
                url = str(metadata.get("xesam:url", "")).strip()

                can_seek = bool(all_player.get("CanSeek", True))
                can_go_next = bool(all_player.get("CanGoNext", True))
                can_go_previous = bool(all_player.get("CanGoPrevious", True))

                short_base = bus_name.removeprefix(MPRIS_PREFIX).split(".")[0]
                is_browser = any(h in bus_name.lower() or h in identity.lower() for h in BROWSER_HINTS)

                display_name = identity or short_base.capitalize()
                low_url = url.lower()
                low_title = title.lower()
                low_album = album.lower()
                low_art = art_url.lower()
                if (
                    "music.yandex" in low_url
                    or "avatars.yandex" in low_art
                    or "яндекс" in low_title
                    or "yandex" in low_title
                    or "yandex" in bus_name.lower()
                    or "yandex" in identity.lower()
                ):
                    display_name = "Яндекс Музыка"
                    is_browser = False
                elif "music.youtube" in low_url:
                    display_name = "YouTube Music"
                elif "youtube" in low_url or "youtu.be" in low_url or (is_browser and low_album == "youtube"):
                    display_name = "YouTube"
                elif "vk.com" in low_url or "vkvideo" in low_url:
                    display_name = "VK"

                local_art = _extract_local_art_path(art_url)
                art_rev = ""
                if local_art is not None:
                    new_art_map[bus_name] = local_art
                    try:
                        st = local_art.stat()
                        art_rev = f"{st.st_mtime_ns}_{st.st_size}"
                    except OSError:
                        art_rev = title

                length_ms = max(0, length_us // 1000)
                cache_key = (bus_name, title)
                if length_ms > 0:
                    self._cached_lengths[cache_key] = length_ms
                elif title and cache_key in self._cached_lengths:
                    # Keep last known duration so Firefox YouTube seek bar never flickers/vanishes
                    length_ms = self._cached_lengths[cache_key]

                players.append(
                    MediaPlayerState(
                        player_id=bus_name,
                        name=display_name,
                        identity=identity,
                        status=status,
                        title=title or "Без названия",
                        artist=artist,
                        album=album,
                        length_ms=length_ms,
                        position_ms=max(0, position_us // 1000),
                        volume=round(volume, 2) if volume is not None else None,
                        art_url="" if local_art is not None else art_url,
                        has_local_art=local_art is not None,
                        art_rev=art_rev,
                        track_id=track_id,
                        url=url,
                        can_seek=can_seek,
                        can_go_next=can_go_next,
                        can_go_previous=can_go_previous,
                        is_browser=is_browser,
                    )
                )
            except Exception as exc:
                logger.debug("Failed reading MPRIS player %s: %s", bus_name, exc)

        self._local_art_paths = new_art_map
        # Keep player order completely static (never jump on Play/Pause)
        players.sort(key=lambda p: (p.name.lower(), p.player_id))
        return players

    def _run_mpris_command_sync(self, cmd: MediaCommand) -> bool:
        try:
            import dbus  # type: ignore
        except ImportError:
            return False

        try:
            bus = dbus.SessionBus()
            target = cmd.player_id
            if not target:
                names = [str(n) for n in bus.list_names() if str(n).startswith(MPRIS_PREFIX)]
                if not names:
                    return False
                target = names[0]

            proxy = bus.get_object(target, MPRIS_PATH)
            player = dbus.Interface(proxy, PLAYER_IFACE)
            props = dbus.Interface(proxy, PROPS_IFACE)

            if cmd.action == "play_pause":
                # Firefox/Gecko handles PlayPause() most reliably (even on background YouTube tabs);
                # Chromium/Electron prefers explicit Pause()/Play().
                if any(g in target.lower() for g in ("firefox", "zen", "floorp")):
                    try:
                        player.PlayPause()
                    except Exception:
                        status = str(props.Get(PLAYER_IFACE, "PlaybackStatus"))
                        if status == "Playing":
                            player.Pause()
                        else:
                            player.Play()
                else:
                    try:
                        status = str(props.Get(PLAYER_IFACE, "PlaybackStatus"))
                        if status == "Playing":
                            player.Pause()
                        else:
                            player.Play()
                    except Exception:
                        player.PlayPause()
            elif cmd.action == "play":
                player.Play()
            elif cmd.action == "pause":
                player.Pause()
            elif cmd.action == "next":
                player.Next()
            elif cmd.action == "previous":
                player.Previous()
            elif cmd.action == "seek_relative" and cmd.value is not None:
                # value is in seconds (e.g. -10 or +10)
                offset_us = int(float(cmd.value) * 1_000_000)
                player.Seek(dbus.Int64(offset_us))
            elif cmd.action == "set_position" and cmd.value is not None:
                # value is target position in milliseconds
                target_us = max(0, int(float(cmd.value) * 1000))
                metadata = props.Get(PLAYER_IFACE, "Metadata") or {}
                track_id = str(metadata.get("mpris:trackid", "")).strip()
                if track_id.startswith("/"):
                    try:
                        player.SetPosition(dbus.ObjectPath(track_id), dbus.Int64(target_us))
                        return True
                    except Exception:
                        pass
                # Fallback to relative Seek if browser rejects SetPosition
                current_us = int(props.Get(PLAYER_IFACE, "Position") or 0)
                player.Seek(dbus.Int64(target_us - current_us))
            elif cmd.action == "volume" and cmd.value is not None:
                val = max(0.0, min(1.0, float(cmd.value)))
                props.Set(PLAYER_IFACE, "Volume", dbus.Double(val))
            else:
                return False
            return True
        except Exception as exc:
            logger.debug("MPRIS command failed (%s): %s", cmd.action, exc)
            return False

    async def _get_system_volume(self) -> tuple[int | None, bool]:
        if not self._pactl:
            return None, False
        vol: int | None = None
        muted = False
        try:
            proc = await asyncio.create_subprocess_exec(
                self._pactl,
                "get-sink-volume",
                "@DEFAULT_SINK@",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=1.5)
            match = re.search(r"(\d+)%", out.decode("utf-8", errors="replace"))
            if match:
                vol = int(match.group(1))

            proc_m = await asyncio.create_subprocess_exec(
                self._pactl,
                "get-sink-mute",
                "@DEFAULT_SINK@",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            out_m, _ = await asyncio.wait_for(proc_m.communicate(), timeout=1.5)
            muted = "yes" in out_m.decode("utf-8", errors="replace").lower()
        except (OSError, asyncio.TimeoutError):
            pass
        return vol, muted

    async def _set_system_volume(self, percent: int) -> bool:
        if not self._pactl:
            return False
        clamped = max(0, min(150, int(percent)))
        try:
            proc = await asyncio.create_subprocess_exec(
                self._pactl,
                "set-sink-volume",
                "@DEFAULT_SINK@",
                f"{clamped}%",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.communicate(), timeout=1.5)
            return proc.returncode == 0
        except (OSError, asyncio.TimeoutError):
            return False

    async def _toggle_mute(self) -> bool:
        if not self._pactl:
            return False
        try:
            proc = await asyncio.create_subprocess_exec(
                self._pactl,
                "set-sink-mute",
                "@DEFAULT_SINK@",
                "toggle",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.communicate(), timeout=1.5)
            return proc.returncode == 0
        except (OSError, asyncio.TimeoutError):
            return False

    async def get_state(self) -> MediaState:
        players = await asyncio.to_thread(self._query_mpris_sync)
        sys_vol, muted = await self._get_system_volume()
        return MediaState(players=players, system_volume=sys_vol, muted=muted)

    async def execute(self, cmd: MediaCommand) -> bool:
        if cmd.action == "system_volume" and cmd.value is not None:
            return await self._set_system_volume(int(cmd.value))
        if cmd.action == "mute":
            return await self._toggle_mute()
        return await asyncio.to_thread(self._run_mpris_command_sync, cmd)
