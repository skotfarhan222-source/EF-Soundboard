"""JSON configuration persistence, local sound file management, and backup/restore."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import zipfile
from typing import Optional

import soundfile as sf

from .models import AppConfig, CategoryItem, SoundItem, default_categories, new_id
from .paths import get_app_data_dir, get_bundle_dir, get_config_path, get_sounds_dir, resolve_sound_path

SUPPORTED_EXTENSIONS = {".mp3", ".wav", ".ogg"}


def sanitize_filename(name: str) -> str:
    stem = re.sub(r"[^a-zA-Z0-9_\- ]+", "_", name).strip()
    stem = re.sub(r"\s+", "_", stem)
    return stem[:60] or "sound"


class ConfigManager:
    """Manages loading, saving, mutating, and backing up AppConfig."""

    def __init__(self, config_path: Optional[Path] = None, sounds_dir: Optional[Path] = None) -> None:
        self.config_path = config_path or get_config_path()
        self.sounds_dir = sounds_dir or get_sounds_dir()
        self.data_dir = self.config_path.parent
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.sounds_dir.mkdir(parents=True, exist_ok=True)
        self.config: AppConfig = self._load_or_init()

    def _load_or_init(self) -> AppConfig:
        if self.config_path.exists():
            try:
                raw = json.loads(self.config_path.read_text(encoding="utf-8"))
                cfg = AppConfig.from_dict(raw)
                self._ensure_valid_categories(cfg)
                return cfg
            except (OSError, json.JSONDecodeError, ValueError):
                # Keep a backup of the corrupt file and initialize clean defaults
                corrupt = self.config_path.with_suffix(".corrupt.json")
                try:
                    shutil.copy2(self.config_path, corrupt)
                except OSError:
                    pass

        cfg = AppConfig()
        self._seed_bundled_samples_if_available(cfg)
        self.config = cfg
        self.save()
        return cfg

    def _seed_bundled_samples_if_available(self, cfg: AppConfig) -> None:
        """Seed bundled sample sounds on first launch if present."""
        bundled_samples = get_bundle_dir() / "assets" / "samples"
        if not bundled_samples.exists():
            return

        preset_meta = {
            "airhorn_fanfare.wav": ("Fanfare Horn", "meme", "F1"),
            "game_alert.wav": ("Game Alert", "gaming", "F2"),
            "pop_click.wav": ("Pop Click", "sfx", "F3"),
            "victory_chime.ogg": ("Victory Chime", "music", "F4"),
        }
        for filename, (display_name, cat_id, hotkey) in preset_meta.items():
            src = bundled_samples / filename
            if not src.exists():
                continue
            dst = self.sounds_dir / filename
            if not dst.exists():
                try:
                    shutil.copy2(src, dst)
                except OSError:
                    continue
            cfg.sounds.append(
                SoundItem(
                    id=new_id(),
                    name=display_name,
                    file_path=f"sounds/{filename}",
                    category_id=cat_id,
                    hotkey=hotkey,
                    volume=0.85,
                    loop=False,
                )
            )

    def _ensure_valid_categories(self, cfg: AppConfig) -> None:
        if not cfg.categories:
            cfg.categories = default_categories()
        valid_ids = {c.id for c in cfg.categories}
        fallback_id = cfg.categories[0].id
        for s in cfg.sounds:
            if s.category_id not in valid_ids:
                s.category_id = fallback_id

    def save(self) -> None:
        """Atomically persist config.json."""
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self.config.to_dict(), indent=2, ensure_ascii=False)
        tmp_path = self.config_path.with_suffix(".json.tmp")
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, self.config_path)

    # --- Sound management ---

    def validate_audio_file(self, path: Path) -> sf._SoundFileInfo:
        ext = path.suffix.lower()
        if ext not in SUPPORTED_EXTENSIONS:
            raise ValueError(
                f"Format '{ext}' tidak didukung. Gunakan file MP3, WAV, atau OGG."
            )
        if not path.exists():
            raise FileNotFoundError(f"File tidak ditemukan: {path}")
        try:
            info = sf.info(str(path))
        except Exception as exc:
            raise ValueError(f"File audio tidak dapat dibaca ({path.name}): {exc}") from exc
        if info.frames <= 0 or info.samplerate <= 0:
            raise ValueError(f"File audio kosong atau rusak: {path.name}")
        return info

    def import_audio_file(
        self,
        source_path: str | Path,
        *,
        start_sec: float = 0.0,
        duration_sec: Optional[float] = None,
    ) -> str:
        """Copy or trim an external audio file into local `data/sounds/` and return relative path."""
        src = Path(source_path).resolve()
        info = self.validate_audio_file(src)

        self.sounds_dir.mkdir(parents=True, exist_ok=True)
        total_dur = info.frames / float(info.samplerate)
        start = max(0.0, min(float(start_sec or 0.0), max(0.0, total_dur - 0.1)))
        is_trimmed = (start > 0.01) or (
            duration_sec is not None and float(duration_sec) < total_dur - 0.05
        )

        if not is_trimmed:
            # If already inside sounds_dir, just keep relative path
            try:
                rel = src.relative_to(self.data_dir.resolve())
                return rel.as_posix()
            except ValueError:
                pass

            clean_stem = sanitize_filename(src.stem)
            ext = src.suffix.lower()
            candidate = self.sounds_dir / f"{clean_stem}{ext}"
            counter = 1
            while candidate.exists():
                candidate = self.sounds_dir / f"{clean_stem}_{counter}{ext}"
                counter += 1

            shutil.copy2(src, candidate)
            try:
                return candidate.resolve().relative_to(self.data_dir.resolve()).as_posix()
            except ValueError:
                return str(candidate)

        dur = max(
            0.1,
            min(
                float(duration_sec) if duration_sec is not None else (total_dur - start),
                total_dur - start,
            ),
        )
        start_frame = min(
            max(0, int(round(start * info.samplerate))),
            max(0, info.frames - 1),
        )
        frames_to_read = max(
            1,
            min(int(round(dur * info.samplerate)), info.frames - start_frame),
        )

        clean_stem = sanitize_filename(src.stem)
        ext = src.suffix.lower()
        format_map = {
            ".wav": ("WAV", "PCM_16"),
            ".ogg": ("OGG", "VORBIS"),
            ".mp3": ("MP3", "MPEG_LAYER_III"),
        }
        fmt, subtype = format_map.get(ext, ("WAV", "PCM_16"))
        target_ext = ext if ext in format_map else ".wav"

        def _unique_trim_path(suffix_ext: str) -> Path:
            cand = self.sounds_dir / f"{clean_stem}_trim{suffix_ext}"
            cnt = 1
            while cand.exists():
                cand = self.sounds_dir / f"{clean_stem}_trim_{cnt}{suffix_ext}"
                cnt += 1
            return cand

        def _write_trimmed(dest: Path, out_fmt: str, out_subtype: str) -> None:
            out_channels = min(info.channels, 2)
            with sf.SoundFile(str(src), mode="r") as src_f:
                src_f.seek(start_frame)
                with sf.SoundFile(
                    str(dest),
                    mode="w",
                    samplerate=info.samplerate,
                    channels=out_channels,
                    format=out_fmt,
                    subtype=out_subtype,
                ) as dst_f:
                    remaining = frames_to_read
                    while remaining > 0:
                        block = min(65536, remaining)
                        chunk = src_f.read(block, dtype="float32", always_2d=True)
                        if chunk.shape[0] == 0:
                            break
                        if chunk.shape[1] > out_channels:
                            chunk = chunk[:, :out_channels]
                        dst_f.write(chunk)
                        remaining -= chunk.shape[0]

        candidate = _unique_trim_path(target_ext)
        try:
            _write_trimmed(candidate, fmt, subtype)
        except Exception:
            candidate.unlink(missing_ok=True)
            if target_ext != ".wav":
                candidate = _unique_trim_path(".wav")
                try:
                    _write_trimmed(candidate, "WAV", "PCM_16")
                except Exception:
                    candidate.unlink(missing_ok=True)
                    raise
            else:
                raise

        try:
            return candidate.resolve().relative_to(self.data_dir.resolve()).as_posix()
        except ValueError:
            return str(candidate)

    def resolve_sound_file(self, sound: SoundItem) -> Path:
        p = Path(sound.file_path)
        if p.is_absolute():
            return p
        return self.data_dir / p

    def add_sound(
        self,
        source_path: str | Path,
        name: str,
        category_id: str,
        hotkey: str = "",
        volume: float = 1.0,
        loop: bool = False,
        *,
        emoji: str = "",
        start_sec: float = 0.0,
        duration_sec: Optional[float] = None,
    ) -> SoundItem:
        if hotkey:
            conflict = self.find_hotkey_conflict(hotkey)
            if conflict:
                raise ValueError(f"Hotkey '{hotkey}' sudah dipakai oleh: {conflict}")

        rel_path = self.import_audio_file(
            source_path,
            start_sec=start_sec,
            duration_sec=duration_sec,
        )
        item = SoundItem(
            id=new_id(),
            name=name.strip() or Path(source_path).stem,
            file_path=rel_path,
            category_id=category_id,
            hotkey=hotkey,
            volume=max(0.0, min(1.5, float(volume))),
            loop=bool(loop),
            emoji=emoji.strip(),
        )
        self.config.sounds.append(item)
        self.save()
        return item

    def get_sound(self, sound_id: str) -> Optional[SoundItem]:
        for s in self.config.sounds:
            if s.id == sound_id:
                return s
        return None

    def update_sound(
        self,
        sound_id: str,
        *,
        name: Optional[str] = None,
        category_id: Optional[str] = None,
        hotkey: Optional[str] = None,
        volume: Optional[float] = None,
        loop: Optional[bool] = None,
        emoji: Optional[str] = None,
    ) -> SoundItem:
        sound = self.get_sound(sound_id)
        if not sound:
            raise KeyError(f"Sound not found: {sound_id}")

        if hotkey is not None and hotkey != "":
            conflict = self.find_hotkey_conflict(hotkey, exclude_sound_id=sound_id)
            if conflict:
                raise ValueError(f"Hotkey '{hotkey}' sudah dipakai oleh: {conflict}")

        if name is not None:
            cleaned = name.strip()
            if cleaned:
                sound.name = cleaned
        if category_id is not None:
            sound.category_id = category_id
        if hotkey is not None:
            sound.hotkey = hotkey
        if volume is not None:
            sound.volume = max(0.0, min(1.5, float(volume)))
        if loop is not None:
            sound.loop = bool(loop)
        if emoji is not None:
            sound.emoji = emoji.strip()

        self.save()
        return sound

    def delete_sound(self, sound_id: str, remove_local_file: bool = True) -> bool:
        sound = self.get_sound(sound_id)
        if not sound:
            return False

        self.config.sounds = [s for s in self.config.sounds if s.id != sound_id]
        self.save()

        if remove_local_file and sound.file_path:
            still_referenced = any(s.file_path == sound.file_path for s in self.config.sounds)
            if not still_referenced:
                target = self.resolve_sound_file(sound)
                try:
                    # Only delete if inside our local sounds_dir
                    target.resolve().relative_to(self.sounds_dir.resolve())
                    target.unlink(missing_ok=True)
                except (ValueError, OSError):
                    pass
        return True

    # --- Category management ---

    def get_category(self, category_id: str) -> Optional[CategoryItem]:
        for c in self.config.categories:
            if c.id == category_id:
                return c
        return None

    def add_category(self, name: str, color: str) -> CategoryItem:
        cleaned = name.strip()
        if not cleaned:
            raise ValueError("Nama kategori tidak boleh kosong.")
        if any(c.name.lower() == cleaned.lower() for c in self.config.categories):
            raise ValueError(f"Kategori '{cleaned}' sudah ada.")
        cat = CategoryItem(id=new_id(), name=cleaned, color=color or "#6c8cff")
        self.config.categories.append(cat)
        self.save()
        return cat

    def delete_category(self, category_id: str) -> bool:
        if len(self.config.categories) <= 1:
            raise ValueError("Minimal harus ada satu kategori.")
        remaining = [c for c in self.config.categories if c.id != category_id]
        if len(remaining) == len(self.config.categories):
            return False
        fallback_id = remaining[0].id
        for s in self.config.sounds:
            if s.category_id == category_id:
                s.category_id = fallback_id
        self.config.categories = remaining
        self.save()
        return True

    # --- Hotkey conflict checks ---

    def find_hotkey_conflict(
        self,
        hotkey: str,
        *,
        exclude_sound_id: Optional[str] = None,
        exclude_stop_all: bool = False,
    ) -> Optional[str]:
        if not hotkey:
            return None
        key_lower = hotkey.lower()
        if (
            not exclude_stop_all
            and self.config.stop_all_hotkey
            and self.config.stop_all_hotkey.lower() == key_lower
        ):
            return "Stop All"
        for s in self.config.sounds:
            if s.id == exclude_sound_id:
                continue
            if s.hotkey and s.hotkey.lower() == key_lower:
                return s.name
        return None

    def set_stop_all_hotkey(self, hotkey: str) -> None:
        if hotkey:
            conflict = self.find_hotkey_conflict(hotkey, exclude_stop_all=True)
            if conflict:
                raise ValueError(f"Hotkey '{hotkey}' sudah dipakai oleh: {conflict}")
        self.config.stop_all_hotkey = hotkey
        self.save()

    # --- Backup & Restore ---

    def backup_to_file(self, dest_path: str | Path) -> Path:
        """Backup configuration.

        - If `dest_path` ends with `.zip`, exports full bundle (config.json + sounds/).
        - Otherwise exports standalone `config.json`.
        """
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        self.save()

        if dest.suffix.lower() == ".zip":
            with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.write(self.config_path, arcname="config.json")
                if self.sounds_dir.exists():
                    for file in self.sounds_dir.iterdir():
                        if file.is_file():
                            zf.write(file, arcname=f"sounds/{file.name}")
        else:
            shutil.copy2(self.config_path, dest)
        return dest

    def restore_from_file(self, src_path: str | Path) -> AppConfig:
        """Restore configuration from a `.zip` full backup or `.json` config file."""
        src = Path(src_path)
        if not src.exists():
            raise FileNotFoundError(f"File backup tidak ditemukan: {src}")

        if src.suffix.lower() == ".zip":
            with zipfile.ZipFile(src, "r") as zf:
                names = zf.namelist()
                if "config.json" not in names:
                    raise ValueError("Archive backup tidak valid: config.json tidak ditemukan.")
                raw_bytes = zf.read("config.json")
                new_cfg = AppConfig.from_dict(json.loads(raw_bytes.decode("utf-8")))
                self._ensure_valid_categories(new_cfg)

                # Extract sound files safely (prevent zip-slip)
                self.sounds_dir.mkdir(parents=True, exist_ok=True)
                for member in names:
                    if not member.startswith("sounds/") or member.endswith("/"):
                        continue
                    filename = Path(member).name
                    if not filename:
                        continue
                    target = self.sounds_dir / filename
                    with zf.open(member) as src_f, open(target, "wb") as dst_f:
                        shutil.copyfileobj(src_f, dst_f)
        else:
            raw = json.loads(src.read_text(encoding="utf-8"))
            new_cfg = AppConfig.from_dict(raw)
            self._ensure_valid_categories(new_cfg)

        self.config = new_cfg
        self.save()
        return self.config
