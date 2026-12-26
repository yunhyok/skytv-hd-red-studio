"""Persistent configuration, channel list, EPG cache, and recording schedule storage."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
import sys
from typing import Dict, List

from .psip import VirtualChannel, import_potplayer_channels


def get_app_root() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def get_data_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    path = os.path.join(base, "SkyTvHdRedStudio")
    os.makedirs(path, exist_ok=True)
    return path


def default_recording_dir() -> str:
    videos = os.path.join(os.path.expanduser("~"), "Videos", "SKYTV HD RED")
    os.makedirs(videos, exist_ok=True)
    return videos


def default_timeshift_dir() -> str:
    ts_dir = os.path.join(get_data_dir(), "Timeshift")
    os.makedirs(ts_dir, exist_ok=True)
    return ts_dir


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


class StorageManager:
    def __init__(self) -> None:
        self.data_dir = get_data_dir()
        self.settings_path = os.path.join(self.data_dir, "settings.json")
        self.channels_path = os.path.join(self.data_dir, "channels.json")
        self.schedules_path = os.path.join(self.data_dir, "schedules.json")
        self.settings = self._load_settings()
        self.channels: List[VirtualChannel] = self._load_channels()

    def _load_settings(self) -> AppSettings:
        if os.path.isfile(self.settings_path):
            try:
                raw = json.loads(open(self.settings_path, "r", encoding="utf-8").read())
                valid = {k: v for k, v in raw.items() if k in AppSettings.__dataclass_fields__}
                return AppSettings(**valid)
            except Exception:
                pass
        return AppSettings()

    def save_settings(self) -> None:
        os.makedirs(self.data_dir, exist_ok=True)
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(asdict(self.settings), f, ensure_ascii=False, indent=2)

    def _load_channels(self) -> List[VirtualChannel]:
        if os.path.isfile(self.channels_path):
            try:
                raw = json.loads(open(self.channels_path, "r", encoding="utf-8").read())
                return [VirtualChannel.from_dict(x) for x in raw]
            except Exception:
                pass
        imported = import_potplayer_channels()
        if imported:
            self.channels = imported
            self.save_channels()
            return imported
        return []

    def save_channels(self) -> None:
        os.makedirs(self.data_dir, exist_ok=True)
        with open(self.channels_path, "w", encoding="utf-8") as f:
            json.dump([c.to_dict() for c in self.channels], f, ensure_ascii=False, indent=2)

    def merge_discovered_channels(
        self,
        discovered: List[VirtualChannel],
        preserve_names: bool = True,
    ) -> bool:
        """Update or insert PSIP-discovered virtual channels (enriching Major-Minor, Source ID & Multi-Audio PIDs)."""
        by_key: Dict[str, VirtualChannel] = {c.key: c for c in self.channels}
        # Also match PotPlayer-imported entries where program_number differed before PSIP scan
        by_phys_vpid: Dict[tuple, VirtualChannel] = {
            (c.input_type, c.phys_channel, c.video_pid): c for c in self.channels
        }
        changed = False
        for d in discovered:
            existing = by_key.get(d.key) or by_phys_vpid.get((d.input_type, d.phys_channel, d.video_pid))
            if existing:
                old_dict = existing.to_dict()
                if d.major > 0:
                    existing.major = d.major
                    existing.minor = d.minor
                if d.source_id > 0:
                    existing.source_id = d.source_id
                existing.program_number = d.program_number
                existing.extended_name = d.extended_name or existing.extended_name
                existing.video_stream_type = d.video_stream_type or existing.video_stream_type
                if not preserve_names or existing.name.startswith("CH "):
                    existing.name = d.name
                if d.audio_tracks and len(d.audio_tracks) >= len(existing.audio_tracks):
                    existing.audio_tracks = d.audio_tracks
                if existing.to_dict() != old_dict:
                    changed = True
            else:
                self.channels.append(d)
                by_key[d.key] = d
                by_phys_vpid[(d.input_type, d.phys_channel, d.video_pid)] = d
                changed = True
        if changed:
            self.save_channels()
        return changed

    def load_schedules_raw(self) -> List[dict]:
        if os.path.isfile(self.schedules_path):
            try:
                return json.loads(open(self.schedules_path, "r", encoding="utf-8").read())
            except Exception:
                pass
        return []

    def save_schedules_raw(self, items: List[dict]) -> None:
        os.makedirs(self.data_dir, exist_ok=True)
        with open(self.schedules_path, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)
