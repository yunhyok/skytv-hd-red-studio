"""Persistent configuration, channel list, EPG cache, and recording schedule storage."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
import json
import os
import sys
import threading
import time
from typing import Callable, Dict, List, Optional

from .psip import VirtualChannel, import_potplayer_channels


def get_app_root() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def get_data_dir() -> str:
    """Per-user data folder. SKYTV_DATA_DIR overrides it (portable use and automated tests)."""
    override = os.environ.get("SKYTV_DATA_DIR")
    if override:
        path = override
    else:
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        path = os.path.join(base, "SkyTvHdRedStudio")
    os.makedirs(path, exist_ok=True)
    return path


def _ensure_dir(preferred: str, fallback_name: str) -> str:
    """Create `preferred`; if that is impossible (redirected/offline folder) fall back to the data dir."""
    try:
        os.makedirs(preferred, exist_ok=True)
        return preferred
    except OSError:
        alt = os.path.join(get_data_dir(), fallback_name)
        os.makedirs(alt, exist_ok=True)
        return alt


def default_recording_dir() -> str:
    if os.environ.get("SKYTV_DATA_DIR"):
        return _ensure_dir(os.path.join(get_data_dir(), "Recordings"), "Recordings")
    return _ensure_dir(os.path.join(os.path.expanduser("~"), "Videos", "SKYTV HD RED"), "Recordings")


def default_timeshift_dir() -> str:
    return _ensure_dir(os.path.join(get_data_dir(), "Timeshift"), "Timeshift")


@dataclass
class AppSettings:
    recording_dir: str = field(default_factory=default_recording_dir)
    timeshift_dir: str = field(default_factory=default_timeshift_dir)
    timeshift_minutes: int = 30
    last_channel_key: str = ""
    volume: int = 85
    muted: bool = False
    deinterlace: bool = True
    aspect_ratio: str = "16:9"  # "16:9", "4:3", "16:10", "auto", "stretch"
    always_on_top: bool = False
    captions_enabled: bool = True
    caption_service: int = 1
    caption_font_size: int = 22
    caption_offset_x: int = 0
    caption_offset_y: int = 0
    caption_bg_opacity: int = 175
    save_caption_sidecar: bool = True
    remux_format: str = "ts"  # "ts" (lossless original), "mp4", "mkv"
    audio_channel_mode: str = "stereo"  # "stereo", "left" (듀얼모노 주음성), "right" (듀얼모노 부음성)
    show_paid_channels: bool = False
    favorites_only: bool = False
    minimize_to_tray: bool = True
    pre_padding_sec: int = 30
    post_padding_sec: int = 60
    snapshot_format: str = "png"  # "png", "jpg"
    side_panel_width: int = 0  # width the user dragged the right panel to (0: default layout)
    # Channels the user deleted by hand; live PSIP discovery must not silently re-add them.
    deleted_channel_keys: List[str] = field(default_factory=list)


_INT_LIMITS = {
    "timeshift_minutes": (5, 240),
    "volume": (0, 200),
    "caption_service": (1, 63),
    "caption_font_size": (12, 48),
    "caption_offset_x": (-300, 300),
    "caption_offset_y": (-300, 300),
    "caption_bg_opacity": (0, 255),
    "pre_padding_sec": (0, 600),
    "post_padding_sec": (0, 900),
    "side_panel_width": (0, 10000),
}
_CHOICES = {
    "aspect_ratio": ("16:9", "4:3", "16:10", "auto", "stretch"),
    "remux_format": ("ts", "mp4", "mkv"),
    "audio_channel_mode": ("stereo", "left", "right"),
    "snapshot_format": ("png", "jpg"),
}


def settings_from_raw(raw: object) -> AppSettings:
    """Build settings from untrusted JSON: wrong types and out-of-range values fall back to defaults."""
    out = AppSettings()
    if not isinstance(raw, dict):
        return out
    for f in fields(AppSettings):
        if f.name not in raw:
            continue
        val = raw[f.name]
        cur = getattr(out, f.name)
        if isinstance(cur, bool):
            if isinstance(val, bool):
                setattr(out, f.name, val)
        elif isinstance(cur, int):
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                lo, hi = _INT_LIMITS.get(f.name, (-(2**31), 2**31 - 1))
                setattr(out, f.name, max(lo, min(hi, int(val))))
        elif isinstance(cur, str):
            if isinstance(val, str):
                allowed = _CHOICES.get(f.name)
                if allowed is None or val in allowed:
                    setattr(out, f.name, val)
        elif isinstance(cur, list):
            if isinstance(val, list):
                setattr(out, f.name, [str(x) for x in val if isinstance(x, str)])
    if not out.recording_dir.strip():
        out.recording_dir = default_recording_dir()
    if not out.timeshift_dir.strip():
        out.timeshift_dir = default_timeshift_dir()
    return out


def write_json_atomic(path: str, payload: object) -> None:
    """Write JSON through a temp file + os.replace so a crash or power loss never leaves a half file."""
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def read_json(path: str) -> object:
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


class StorageManager:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.data_dir = get_data_dir()
        self.settings_path = os.path.join(self.data_dir, "settings.json")
        self.channels_path = os.path.join(self.data_dir, "channels.json")
        self.schedules_path = os.path.join(self.data_dir, "schedules.json")
        # Called with {old_key: new_key} when PSIP discovery changes a stored channel's key.
        self.key_remap_listeners: List[Callable[[Dict[str, str]], None]] = []
        self.load_warnings: List[str] = []
        self.settings = self._load_settings()
        self.channels: List[VirtualChannel] = self._load_channels()

    # --- helpers ---
    def _quarantine(self, path: str, what: str) -> None:
        """Keep an unreadable data file as *.corrupt-<time> instead of overwriting the user's data."""
        dst = f"{path}.corrupt-{time.strftime('%Y%m%d_%H%M%S')}"
        try:
            os.replace(path, dst)
            self.load_warnings.append(f"{what} 파일을 읽을 수 없어 백업했습니다: {os.path.basename(dst)}")
        except OSError:
            self.load_warnings.append(f"{what} 파일을 읽을 수 없습니다: {os.path.basename(path)}")

    # --- settings ---
    def _load_settings(self) -> AppSettings:
        if os.path.isfile(self.settings_path):
            try:
                return settings_from_raw(read_json(self.settings_path))
            except (OSError, ValueError):
                self._quarantine(self.settings_path, "설정")
        return AppSettings()

    def save_settings(self) -> None:
        with self._lock:
            try:
                write_json_atomic(self.settings_path, asdict(self.settings))
            except OSError:
                pass

    # --- channels ---
    def _load_channels(self) -> List[VirtualChannel]:
        if os.path.isfile(self.channels_path):
            try:
                raw = read_json(self.channels_path)
                if not isinstance(raw, list):
                    raise ValueError("channels.json is not a list")
            except (OSError, ValueError):
                self._quarantine(self.channels_path, "채널 목록")
                return []
            out: List[VirtualChannel] = []
            skipped = 0
            for item in raw:
                try:
                    out.append(VirtualChannel.from_dict(item))
                except (KeyError, TypeError, ValueError, AttributeError):
                    skipped += 1
            if skipped:
                self.load_warnings.append(f"채널 목록에서 손상된 항목 {skipped}개를 건너뛰었습니다.")
            return out
        imported = import_potplayer_channels()
        if imported:
            self.channels = imported
            self.save_channels()
            return imported
        return []

    def save_channels(self) -> None:
        with self._lock:
            try:
                write_json_atomic(self.channels_path, [c.to_dict() for c in self.channels])
            except OSError:
                pass

    def find_channel(self, key: str) -> Optional[VirtualChannel]:
        with self._lock:
            return next((c for c in self.channels if c.key == key), None)

    def delete_channel(self, key: str) -> None:
        """Remove a channel and remember the deletion so live discovery does not bring it back."""
        with self._lock:
            self.channels = [c for c in self.channels if c.key != key]
            if key not in self.settings.deleted_channel_keys:
                self.settings.deleted_channel_keys.append(key)
                del self.settings.deleted_channel_keys[:-500]
            self.save_channels()
            self.save_settings()

    def notify_key_remap(self, remap: Dict[str, str]) -> None:
        remap = {old: new for old, new in remap.items() if old != new}
        if not remap:
            return
        with self._lock:
            if self.settings.last_channel_key in remap:
                self.settings.last_channel_key = remap[self.settings.last_channel_key]
                self.save_settings()
        for cb in list(self.key_remap_listeners):
            try:
                cb(remap)
            except Exception:
                pass

    def merge_discovered_channels(
        self,
        discovered: List[VirtualChannel],
        preserve_names: bool = True,
        respect_deleted: bool = False,
    ) -> bool:
        """
        Update or insert PSIP-discovered virtual channels (Major-Minor, Source ID, Multi-Audio PIDs).

        respect_deleted=True is the live-viewing path: channels the user deleted stay deleted.
        An explicit channel scan passes False, which also clears the deletion mark of found channels.
        """
        remap: Dict[str, str] = {}
        with self._lock:
            by_key: Dict[str, VirtualChannel] = {c.key: c for c in self.channels}
            # Also match PotPlayer-imported / hand-made entries whose program_number was only a guess
            by_phys_vpid: Dict[tuple, VirtualChannel] = {}
            for c in self.channels:
                by_phys_vpid.setdefault((c.input_type, c.phys_channel, c.video_pid), c)
            deleted = set(self.settings.deleted_channel_keys)
            changed = False
            settings_changed = False
            for d in discovered:
                existing = by_key.get(d.key) or by_phys_vpid.get((d.input_type, d.phys_channel, d.video_pid))
                if existing:
                    old_dict = existing.to_dict()
                    old_key = existing.key
                    if d.psip_named:
                        # Only a real VCT entry may overwrite the numbers; PAT/PMT-only data is a guess.
                        if d.major > 0:
                            existing.major = d.major
                            existing.minor = d.minor
                        existing.source_id = d.source_id
                        existing.extended_name = d.extended_name or existing.extended_name
                        existing.access_controlled = d.access_controlled
                        if not preserve_names or existing.name.startswith("CH "):
                            existing.name = d.name
                    elif not preserve_names and existing.name.startswith("CH "):
                        existing.name = d.name
                    existing.program_number = d.program_number
                    existing.video_stream_type = d.video_stream_type or existing.video_stream_type
                    existing.pcr_pid = d.pcr_pid or existing.pcr_pid
                    if d.audio_tracks and len(d.audio_tracks) >= len(existing.audio_tracks):
                        existing.audio_tracks = d.audio_tracks
                    if existing.key != old_key:
                        remap[old_key] = existing.key
                        by_key.pop(old_key, None)
                        by_key[existing.key] = existing
                    if existing.to_dict() != old_dict:
                        changed = True
                else:
                    if d.key in deleted:
                        if respect_deleted:
                            continue
                        deleted.discard(d.key)
                        settings_changed = True
                    self.channels.append(d)
                    by_key[d.key] = d
                    by_phys_vpid.setdefault((d.input_type, d.phys_channel, d.video_pid), d)
                    changed = True
            if settings_changed:
                self.settings.deleted_channel_keys = [k for k in self.settings.deleted_channel_keys if k in deleted]
                self.save_settings()
            if changed:
                self.save_channels()
        if remap:
            self.notify_key_remap(remap)
        return changed

    def prune_channels(self, input_type: str, keep_keys: set) -> int:
        """Drop channels of one input type that a full scan did not find. Returns the number removed."""
        with self._lock:
            before = len(self.channels)
            self.channels = [c for c in self.channels if c.input_type != input_type or c.key in keep_keys]
            removed = before - len(self.channels)
            if removed:
                self.save_channels()
            return removed

    # --- schedules ---
    def load_schedules_raw(self) -> List[dict]:
        if os.path.isfile(self.schedules_path):
            try:
                raw = read_json(self.schedules_path)
                if isinstance(raw, list):
                    return [x for x in raw if isinstance(x, dict)]
                raise ValueError("schedules.json is not a list")
            except (OSError, ValueError):
                self._quarantine(self.schedules_path, "예약 목록")
        return []

    def save_schedules_raw(self, items: List[dict]) -> None:
        with self._lock:
            try:
                write_json_atomic(self.schedules_path, items)
            except OSError:
                pass
