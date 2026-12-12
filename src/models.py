"""Data models for EF-soundboard."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any
import uuid


def new_id() -> str:
    return uuid.uuid4().hex[:10]


@dataclass
class CategoryItem:
    id: str
    name: str
    color: str = "#6c8cff"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CategoryItem":
        return cls(
            id=str(data.get("id") or new_id()),
            name=str(data.get("name") or "General"),
            color=str(data.get("color") or "#6c8cff"),
        )


@dataclass
class SoundItem:
    id: str
    name: str
    file_path: str
    category_id: str = "meme"
    hotkey: str = ""
    volume: float = 1.0
    loop: bool = False
    emoji: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "file_path": self.file_path,
            "category_id": self.category_id,
            "hotkey": self.hotkey,
            "volume": round(float(self.volume), 3),
            "loop": bool(self.loop),
            "emoji": self.emoji,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SoundItem":
        vol = float(data.get("volume", 1.0))
        vol = max(0.0, min(1.5, vol))
        return cls(
            id=str(data.get("id") or new_id()),
            name=str(data.get("name") or "Untitled Sound"),
            file_path=str(data.get("file_path") or ""),
            category_id=str(data.get("category_id") or "meme"),
            hotkey=str(data.get("hotkey") or ""),
            volume=vol,
            loop=bool(data.get("loop", False)),
            emoji=str(data.get("emoji") or ""),
        )


def default_categories() -> list[CategoryItem]:
    return [
        CategoryItem(id="meme", name="Meme", color="#ff6b6b"),
        CategoryItem(id="sfx", name="SFX", color="#f7b731"),
        CategoryItem(id="gaming", name="Gaming", color="#4ecdc4"),
        CategoryItem(id="voice", name="Voice", color="#a55eea"),
        CategoryItem(id="music", name="Music", color="#45aaf2"),
    ]


@dataclass
class AppConfig:
    version: int = 1
    master_volume: float = 0.85
    muted: bool = False
    mic_volume: float = 1.0
    mic_muted: bool = False
    output_device_name: str = ""
    output_hostapi: str = "Windows WASAPI"
    input_device_name: str = ""
    input_hostapi: str = "Windows WASAPI"
    auto_connect_voicemeeter: bool = True
    voicemeeter_exe_path: str = ""
    minimize_to_tray: bool = True
    start_with_windows: bool = False
    stop_all_hotkey: str = "Ctrl+Shift+S"
    overlap_same_sound: bool = False
    buffer_blocksize: int = 256
    categories: list[CategoryItem] = field(default_factory=default_categories)
    sounds: list[SoundItem] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "master_volume": round(float(self.master_volume), 3),
            "muted": bool(self.muted),
            "mic_volume": round(float(self.mic_volume), 3),
            "mic_muted": bool(self.mic_muted),
            "output_device_name": self.output_device_name,
            "output_hostapi": self.output_hostapi,
            "input_device_name": self.input_device_name,
            "input_hostapi": self.input_hostapi,
            "auto_connect_voicemeeter": bool(self.auto_connect_voicemeeter),
            "voicemeeter_exe_path": self.voicemeeter_exe_path,
            "minimize_to_tray": bool(self.minimize_to_tray),
            "start_with_windows": bool(self.start_with_windows),
            "stop_all_hotkey": self.stop_all_hotkey,
            "overlap_same_sound": bool(self.overlap_same_sound),
            "buffer_blocksize": int(self.buffer_blocksize),
            "categories": [c.to_dict() for c in self.categories],
            "sounds": [s.to_dict() for s in self.sounds],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppConfig":
        raw_cats = data.get("categories")
        categories = (
            [CategoryItem.from_dict(c) for c in raw_cats if isinstance(c, dict)]
            if isinstance(raw_cats, list) and raw_cats
            else default_categories()
        )
        raw_sounds = data.get("sounds", [])
        sounds = (
            [SoundItem.from_dict(s) for s in raw_sounds if isinstance(s, dict)]
            if isinstance(raw_sounds, list)
            else []
        )
        blocksize = int(data.get("buffer_blocksize", 256))
        if blocksize not in (128, 256, 512, 1024, 2048, 4096):
            blocksize = 256
        master_vol = max(0.0, min(1.0, float(data.get("master_volume", 0.85))))
        mic_vol = max(0.0, min(1.5, float(data.get("mic_volume", 1.0))))
        return cls(
            version=int(data.get("version", 1)),
            master_volume=master_vol,
            muted=bool(data.get("muted", False)),
            mic_volume=mic_vol,
            mic_muted=bool(data.get("mic_muted", False)),
            output_device_name=str(data.get("output_device_name", "")),
            output_hostapi=str(data.get("output_hostapi", "Windows WASAPI")),
            input_device_name=str(data.get("input_device_name", "")),
            input_hostapi=str(data.get("input_hostapi", "Windows WASAPI")),
            auto_connect_voicemeeter=bool(data.get("auto_connect_voicemeeter", True)),
            voicemeeter_exe_path=str(data.get("voicemeeter_exe_path", "")),
            minimize_to_tray=bool(data.get("minimize_to_tray", True)),
            start_with_windows=bool(data.get("start_with_windows", False)),
            stop_all_hotkey=str(data.get("stop_all_hotkey", "Ctrl+Shift+S")),
            overlap_same_sound=bool(data.get("overlap_same_sound", False)),
            buffer_blocksize=blocksize,
            categories=categories,
            sounds=sounds,
        )
