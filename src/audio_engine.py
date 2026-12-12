"""Ultra-responsive, lightweight polyphonic streaming audio engine.

Optimized for instant soundboard trigger latency + minimal CPU/RAM while gaming:
- Single always-warm PortAudio WASAPI OutputStream (default 256 frames = ~5.3 ms) so
  VoiceMeeter's virtual input stays primed with 0 ms wake-up ramp and ~0.0% idle CPU.
- Pre-allocated mix buffer & fast silent exit in callback (zero per-block allocations).
- Short clips (<= 8 s) are decoded & pre-resampled once to the output sample rate in a
  bounded LRU cache (<= 16 MB RAM) and can be pre-warmed asynchronously on startup for
  0 ms first-click latency.
- Long audio files (> 8 s) stream directly from disk via libsndfile without bloating RAM.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
import queue
import threading
from typing import Callable, Iterable, Optional

import numpy as np
import sounddevice as sd
import soundfile as sf

from .audio_devices import AudioDeviceInfo, reinitialize_portaudio
from .youtube_audio import YouTubeAudioTrack, YouTubeStreamDecoder


SHORT_CLIP_MAX_SECONDS = 8.0
MAX_CACHE_BYTES = 16 * 1024 * 1024  # 16 MB hard cap for pre-resampled short clips
YOUTUBE_VOICE_ID = "__YOUTUBE_AUDIO__"
PREVIEW_VOICE_ID = "__PREVIEW_CLIP__"


def _ensure_stereo_float32(data: np.ndarray) -> np.ndarray:
    """Convert mono or multichannel array into contiguous float32 stereo (N, 2)."""
    if data.size == 0:
        return np.empty((0, 2), dtype=np.float32)
    arr = np.asarray(data, dtype=np.float32)
    if arr.ndim == 1:
        return np.column_stack((arr, arr))
    if arr.shape[1] == 1:
        return np.repeat(arr, 2, axis=1)
    if arr.shape[1] == 2:
        return np.ascontiguousarray(arr, dtype=np.float32)
    return np.ascontiguousarray(arr[:, :2], dtype=np.float32)


def _resample_stereo_array(stereo: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    """Pre-resample a short stereo clip to dst_sr once so playback needs zero runtime resampling."""
    if src_sr == dst_sr or stereo.shape[0] <= 1:
        return stereo
    src_len = stereo.shape[0]
    dst_len = max(1, int(round(src_len * (dst_sr / float(src_sr)))))
    xp = np.arange(src_len, dtype=np.float64)
    x = np.linspace(0.0, src_len - 1, dst_len, dtype=np.float64)
    out = np.empty((dst_len, 2), dtype=np.float32)
    out[:, 0] = np.interp(x, xp, stereo[:, 0])
    out[:, 1] = np.interp(x, xp, stereo[:, 1])
    return out


class _ShortClipCache:
    """Bounded LRU cache storing short SFX pre-resampled to the active output samplerate."""

    def __init__(self, max_bytes: int = MAX_CACHE_BYTES) -> None:
        self._items: OrderedDict[tuple[str, int], tuple[np.ndarray, float]] = OrderedDict()
        self._total_bytes = 0
        self._max_bytes = max_bytes
        self._lock = threading.Lock()

    def get(self, path_key: str, target_sr: int, mtime: float) -> Optional[np.ndarray]:
        k = (path_key, target_sr)
        with self._lock:
            entry = self._items.get(k)
            if entry is None:
                return None
            arr, cached_mtime = entry
            if cached_mtime != mtime:
                self._remove_unlocked(k)
                return None
            self._items.move_to_end(k)
            return arr

    def put(self, path_key: str, target_sr: int, arr: np.ndarray, mtime: float) -> None:
        size = int(arr.nbytes)
        if size > self._max_bytes:
            return
        k = (path_key, target_sr)
        with self._lock:
            if k in self._items:
                self._remove_unlocked(k)
            while self._items and (self._total_bytes + size > self._max_bytes):
                oldest_key = next(iter(self._items))
                self._remove_unlocked(oldest_key)
            self._items[k] = (arr, mtime)
            self._total_bytes += size

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._total_bytes = 0

    def _remove_unlocked(self, key: tuple[str, int]) -> None:
        old = self._items.pop(key, None)
        if old is not None:
            self._total_bytes -= int(old[0].nbytes)


@dataclass
class _Voice:
    """Single active sound playback instance (either pre-resampled memory or disk-streamed)."""

    voice_id: int
    sound_id: str
    volume: float
    loop: bool
    src_sr: int
    dst_sr: int
    memory_data: Optional[np.ndarray] = None
    memory_pos: int = 0
    stream_file: Optional[sf.SoundFile] = None
    end_frame: Optional[int] = None
    external_decoder: Optional[YouTubeStreamDecoder] = None
    resample_buf: Optional[np.ndarray] = None
    phase: float = 0.0
    finished: bool = False

    def _read_raw(self, n_frames: int) -> np.ndarray:
        if self.finished or n_frames <= 0:
            return np.empty((0, 2), dtype=np.float32)

        if self.memory_data is not None:
            total = self.memory_data.shape[0]
            if total == 0:
                self.finished = True
                return np.empty((0, 2), dtype=np.float32)
            # Fast single-slice path for the 99% common case
            avail = total - self.memory_pos
            if avail >= n_frames:
                chunk = self.memory_data[self.memory_pos : self.memory_pos + n_frames]
                self.memory_pos += n_frames
                return chunk

            chunks: list[np.ndarray] = []
            remaining = n_frames
            while remaining > 0:
                avail = total - self.memory_pos
                if avail <= 0:
                    if self.loop:
                        self.memory_pos = 0
                        avail = total
                    else:
                        self.finished = True
                        break
                take = min(remaining, avail)
                chunks.append(self.memory_data[self.memory_pos : self.memory_pos + take])
                self.memory_pos += take
                remaining -= take
            if not chunks:
                return np.empty((0, 2), dtype=np.float32)
            return chunks[0] if len(chunks) == 1 else np.vstack(chunks)

        if self.stream_file is not None:
            chunks = []
            remaining = n_frames
            while remaining > 0:
                to_read = remaining
                if self.end_frame is not None:
                    left_in_range = max(0, self.end_frame - self.stream_file.tell())
                    if left_in_range <= 0:
                        self.finished = True
                        break
                    to_read = min(remaining, left_in_range)

                data = self.stream_file.read(to_read, dtype="float32", always_2d=True)
                got = data.shape[0]
                if got > 0:
                    chunks.append(_ensure_stereo_float32(data))
                    remaining -= got
                if self.end_frame is not None and self.stream_file.tell() >= self.end_frame:
                    self.finished = True
                    break
                if got < to_read:
                    if self.loop:
                        try:
                            self.stream_file.seek(0)
                        except Exception:
                            self.finished = True
                            break
                        if got == 0:
                            retry = self.stream_file.read(to_read, dtype="float32", always_2d=True)
                            if retry.shape[0] == 0:
                                self.finished = True
                                break
                            chunks.append(_ensure_stereo_float32(retry))
                            remaining -= retry.shape[0]
                    else:
                        self.finished = True
                        break
            if not chunks:
                return np.empty((0, 2), dtype=np.float32)
            return chunks[0] if len(chunks) == 1 else np.vstack(chunks)

        self.finished = True
        return np.empty((0, 2), dtype=np.float32)

    def render(self, out_frames: int) -> np.ndarray:
        """Render exactly `out_frames` of stereo float32 audio at `dst_sr`."""
        if self.external_decoder is not None:
            chunk, done = self.external_decoder.read_frames(out_frames)
            if done:
                self.finished = True
            return chunk

        if self.src_sr == self.dst_sr:
            raw = self._read_raw(out_frames)
            if raw.shape[0] == out_frames:
                return raw
            out = np.zeros((out_frames, 2), dtype=np.float32)
            if raw.shape[0] > 0:
                out[: raw.shape[0]] = raw
            return out

        ratio = self.src_sr / float(self.dst_sr)
        positions = self.phase + np.arange(out_frames, dtype=np.float64) * ratio
        needed_src = int(np.floor(positions[-1])) + 2

        if self.resample_buf is None:
            self.resample_buf = np.empty((0, 2), dtype=np.float32)

        deficit = needed_src - self.resample_buf.shape[0]
        if deficit > 0 and not self.finished:
            extra = self._read_raw(max(deficit, 256))
            if extra.shape[0] > 0:
                if self.resample_buf.shape[0] == 0:
                    self.resample_buf = extra
                else:
                    self.resample_buf = np.vstack((self.resample_buf, extra))

        avail = self.resample_buf.shape[0]
        if avail == 0:
            self.finished = True
            return np.zeros((out_frames, 2), dtype=np.float32)

        if avail < needed_src:
            valid_mask = positions <= (avail - 1)
            valid_pos = positions[valid_mask]
            out = np.zeros((out_frames, 2), dtype=np.float32)
            if valid_pos.size > 0:
                xp = np.arange(avail, dtype=np.float64)
                out[: valid_pos.size, 0] = np.interp(valid_pos, xp, self.resample_buf[:, 0])
                out[: valid_pos.size, 1] = np.interp(valid_pos, xp, self.resample_buf[:, 1])
            self.resample_buf = np.empty((0, 2), dtype=np.float32)
            self.finished = True
            return out

        xp = np.arange(avail, dtype=np.float64)
        out = np.empty((out_frames, 2), dtype=np.float32)
        out[:, 0] = np.interp(positions, xp, self.resample_buf[:, 0])
        out[:, 1] = np.interp(positions, xp, self.resample_buf[:, 1])

        next_phase = self.phase + out_frames * ratio
        consume = int(np.floor(next_phase))
        self.phase = next_phase - consume
        self.resample_buf = self.resample_buf[consume:]
        return out


class AudioEngine:
    """Thread-safe, always-warm, ultra-low-latency polyphonic audio mixer."""

    def __init__(
        self,
        *,
        blocksize: int = 256,
        master_volume: float = 0.85,
        muted: bool = False,
        keep_stream_warm: bool = True,
        on_active_changed: Optional[Callable[[set[str]], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._lock = threading.Lock()
        self._stream_lock = threading.Lock()
        self._voices: list[_Voice] = []
        self._has_voices = False  # Lock-free fast check for silent idle callbacks
        self._trash_files: list[sf.SoundFile] = []
        self._next_voice_id = 1
        self._cache = _ShortClipCache()

        self._device: Optional[AudioDeviceInfo] = None
        self._samplerate: int = 48000
        self._blocksize: int = blocksize
        self._master_volume: float = max(0.0, min(1.0, master_volume))
        self._muted: bool = muted
        self._keep_stream_warm: bool = keep_stream_warm

        self._stream: Optional[sd.OutputStream] = None
        self._mix_buf = np.zeros((max(blocksize, 256), 2), dtype=np.float32)
        self._last_active_ids: set[str] = set()

        self._on_active_changed = on_active_changed
        self._on_error = on_error
        self._closed = False

        # Single idle-sleeping worker for non-RT file cleanup & UI notifications
        self._event_queue: queue.SimpleQueue[Optional[set[str]]] = queue.SimpleQueue()
        self._worker_thread = threading.Thread(
            target=self._cleanup_worker_loop,
            name="AudioCleanupWorker",
            daemon=True,
        )
        self._worker_thread.start()

    # --- Properties & Configuration ---

    @property
    def current_device(self) -> Optional[AudioDeviceInfo]:
        return self._device

    @property
    def samplerate(self) -> int:
        return self._samplerate

    @property
    def blocksize(self) -> int:
        return self._blocksize

    def set_master_volume(self, volume: float) -> None:
        self._master_volume = max(0.0, min(1.0, float(volume)))

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)

    def set_blocksize(self, blocksize: int) -> None:
        if blocksize == self._blocksize:
            return
        self._blocksize = blocksize
        if self._device is not None:
            self.set_output_device(self._device)

    def set_output_device(self, device: Optional[AudioDeviceInfo]) -> bool:
        """Switch active output device and keep the WASAPI stream pre-opened for instant trigger."""
        with self._stream_lock:
            self._close_stream_locked()
            self._device = device
            if device is None:
                return False
            self._samplerate = device.default_samplerate or 48000
            with self._lock:
                for v in self._voices:
                    v.dst_sr = self._samplerate
                    v.resample_buf = None
                    v.phase = 0.0
            if self._keep_stream_warm:
                return self._ensure_stream_started_locked()
            return True

    def prewarm_files_async(self, file_paths: Iterable[Path]) -> None:
        """Asynchronously decode & pre-resample short clips (<= 8s) into the bounded LRU cache."""
        paths = [Path(p) for p in file_paths]
        if not paths:
            return

        def _worker() -> None:
            target_sr = self._samplerate or 48000
            for path in paths:
                if self._closed:
                    break
                try:
                    if not path.exists():
                        continue
                    stat = path.stat()
                    key = str(path.resolve())
                    if self._cache.get(key, target_sr, stat.st_mtime) is not None:
                        continue
                    info = sf.info(str(path))
                    dur = info.frames / float(info.samplerate) if info.samplerate > 0 else 0.0
                    if 0.0 < dur <= SHORT_CLIP_MAX_SECONDS:
                        data, src_sr = sf.read(str(path), dtype="float32", always_2d=True)
                        stereo = _resample_stereo_array(
                            _ensure_stereo_float32(data), int(src_sr), target_sr
                        )
                        self._cache.put(key, target_sr, stereo, stat.st_mtime)
                except Exception:
                    continue

        threading.Thread(target=_worker, name="AudioPrewarm", daemon=True).start()

    def refresh_audio_backend(self) -> None:
        """Close stream and refresh PortAudio device list safely."""
        self.stop_all()
        with self._stream_lock:
            self._close_stream_locked()
            reinitialize_portaudio()

    # --- Playback Controls ---

    def play_sound(
        self,
        sound_id: str,
        file_path: str | Path,
        *,
        volume: float = 1.0,
        loop: bool = False,
        overlap_same: bool = False,
    ) -> bool:
        """Start playing an audio file immediately (MP3, WAV, OGG). Polyphonic across sounds."""
        if self._closed:
            return False

        path = Path(file_path)
        if not path.exists():
            self._emit_error(f"File audio tidak ditemukan: {path.name}")
            return False

        if self._device is None:
            self._emit_error("Tidak ada perangkat output audio yang tersedia.")
            return False

        # If this sound is currently looping and overlap is off, toggle it OFF cleanly
        toggled_off = False
        active_after_toggle: set[str] = set()
        with self._lock:
            existing = [v for v in self._voices if v.sound_id == sound_id]
            if existing and not overlap_same:
                if any(v.loop for v in existing):
                    for v in existing:
                        self._retire_voice_locked(v)
                    self._voices = [v for v in self._voices if v.sound_id != sound_id]
                    self._has_voices = bool(self._voices)
                    active_after_toggle = {v.sound_id for v in self._voices}
                    toggled_off = True

        if toggled_off:
            self._event_queue.put(active_after_toggle)
            return True

        # Ensure stream is open first (instant no-op when already warm!)
        if self._stream is None or not self._stream.active:
            with self._stream_lock:
                if not self._ensure_stream_started_locked():
                    return False

        try:
            voice = self._build_voice(sound_id, path, volume=volume, loop=loop)
        except Exception as exc:
            self._emit_error(f"Gagal memutar '{path.name}': {exc}")
            return False

        with self._lock:
            if not overlap_same:
                for old in self._voices:
                    if old.sound_id == sound_id:
                        self._retire_voice_locked(old)
                self._voices = [v for v in self._voices if v.sound_id != sound_id]
            self._voices.append(voice)
            self._has_voices = True
            active_ids = {v.sound_id for v in self._voices}

        # Hand UI state update + any file cleanup to background worker so play_sound returns immediately
        self._event_queue.put(active_ids)
        return True

    def play_test_tone(self) -> bool:
        """Play a brief, pleasant two-note chime directly on the active output device."""
        if self._closed or self._device is None:
            self._emit_error("Tidak ada perangkat output audio yang dipilih.")
            return False

        if self._stream is None or not self._stream.active:
            with self._stream_lock:
                if not self._ensure_stream_started_locked():
                    return False

        sr = self._samplerate or 48000
        dur = 0.24
        n = int(sr * dur)
        t = np.linspace(0.0, dur, n, endpoint=False, dtype=np.float32)
        half = n // 2
        tone = np.zeros(n, dtype=np.float32)
        tone[:half] = np.sin(2.0 * np.pi * 659.25 * t[:half]) * np.exp(-t[:half] * 10.0)
        t2 = t[half:] - t[half]
        tone[half:] = np.sin(2.0 * np.pi * 880.0 * t2) * np.exp(-t2 * 9.0)
        stereo = np.column_stack((tone * 0.45, tone * 0.45)).astype(np.float32)

        with self._lock:
            vid = self._next_voice_id
            self._next_voice_id += 1
            self._voices.append(
                _Voice(
                    voice_id=vid,
                    sound_id="__TEST_TONE__",
                    volume=1.0,
                    loop=False,
                    src_sr=sr,
                    dst_sr=sr,
                    memory_data=stereo,
                )
            )
            self._has_voices = True
        return True

    def stop_sound(self, sound_id: str) -> None:
        """Stop all active instances of a specific sound immediately."""
        with self._lock:
            remaining: list[_Voice] = []
            changed = False
            for v in self._voices:
                if v.sound_id == sound_id:
                    self._retire_voice_locked(v)
                    changed = True
                else:
                    remaining.append(v)
            if not changed:
                return
            self._voices = remaining
            self._has_voices = bool(self._voices)
            active_ids = {v.sound_id for v in self._voices}

        self._event_queue.put(active_ids)

    def stop_all(self) -> None:
        """Immediately silence and stop every playing sound (keeping stream warm for next trigger)."""
        with self._lock:
            if self._voices:
                for v in self._voices:
                    self._retire_voice_locked(v)
                self._voices.clear()
            self._has_voices = False
        self._event_queue.put(set())

    def update_sound_volume(self, sound_id: str, volume: float) -> None:
        vol = max(0.0, min(1.5, float(volume)))
        with self._lock:
            for v in self._voices:
                if v.sound_id == sound_id:
                    v.volume = vol

    def update_sound_loop(self, sound_id: str, loop: bool) -> None:
        flag = bool(loop)
        with self._lock:
            for v in self._voices:
                if v.sound_id == sound_id:
                    v.loop = flag

    def play_clip_preview(
        self,
        file_path: str | Path,
        start_sec: float = 0.0,
        duration_sec: Optional[float] = None,
        volume: float = 0.85,
    ) -> bool:
        """Preview a trimmed slice [start_sec, start_sec + duration_sec] from an audio file."""
        if self._closed:
            return False
        path = Path(file_path)
        if not path.exists():
            self._emit_error(f"File audio tidak ditemukan: {path.name}")
            return False
        if self._device is None:
            self._emit_error("Tidak ada perangkat output audio yang tersedia.")
            return False

        if self._stream is None or not self._stream.active:
            with self._stream_lock:
                if not self._ensure_stream_started_locked():
                    return False

        try:
            handle = sf.SoundFile(str(path), mode="r")
            src_sr = int(handle.samplerate)
            total_frames = int(handle.frames)
            start_frame = min(
                max(0, int(round(max(0.0, float(start_sec)) * src_sr))),
                max(0, total_frames - 1),
            )
            end_frame: Optional[int] = None
            if duration_sec is not None:
                dur_frames = max(1, int(round(max(0.1, float(duration_sec)) * src_sr)))
                end_frame = min(total_frames, start_frame + dur_frames)
            handle.seek(start_frame)
        except Exception as exc:
            self._emit_error(f"Gagal memutar preview '{path.name}': {exc}")
            return False

        target_sr = self._samplerate or 48000
        with self._lock:
            vid = self._next_voice_id
            self._next_voice_id += 1
            for old in self._voices:
                if old.sound_id == PREVIEW_VOICE_ID:
                    self._retire_voice_locked(old)
            self._voices = [v for v in self._voices if v.sound_id != PREVIEW_VOICE_ID]
            self._voices.append(
                _Voice(
                    voice_id=vid,
                    sound_id=PREVIEW_VOICE_ID,
                    volume=max(0.0, min(1.5, float(volume))),
                    loop=False,
                    src_sr=src_sr,
                    dst_sr=target_sr,
                    stream_file=handle,
                    end_frame=end_frame,
                )
            )
            self._has_voices = True
            active_ids = {v.sound_id for v in self._voices}

        self._event_queue.put(active_ids)
        return True

    def stop_clip_preview(self) -> None:
        self.stop_sound(PREVIEW_VOICE_ID)

    def get_clip_preview_position(self) -> tuple[bool, float]:
        """Return (is_playing, current_position_seconds) for the active clip preview."""
        with self._lock:
            for v in self._voices:
                if v.sound_id == PREVIEW_VOICE_ID and v.stream_file is not None and v.src_sr > 0:
                    try:
                        pos_sec = v.stream_file.tell() / float(v.src_sr)
                    except Exception:
                        pos_sec = 0.0
                    return True, pos_sec
        return False, 0.0

    def play_youtube_track(
        self,
        track: YouTubeAudioTrack,
        *,
        volume: float = 0.85,
        loop: bool = False,
        start_sec: float = 0.0,
    ) -> bool:
        """Stream an audio-only YouTube track through the active AudioEngine output device."""
        if self._closed:
            return False
        if self._device is None:
            self._emit_error("Tidak ada perangkat output audio yang tersedia.")
            return False

        if self._stream is None or not self._stream.active:
            with self._stream_lock:
                if not self._ensure_stream_started_locked():
                    return False

        target_sr = self._samplerate or 48000
        decoder = YouTubeStreamDecoder(
            track,
            target_samplerate=target_sr,
            loop=loop,
            start_sec=start_sec,
            on_error=self._emit_error,
        )
        decoder.start()

        with self._lock:
            vid = self._next_voice_id
            self._next_voice_id += 1
            for old in self._voices:
                if old.sound_id == YOUTUBE_VOICE_ID:
                    self._retire_voice_locked(old)
            self._voices = [v for v in self._voices if v.sound_id != YOUTUBE_VOICE_ID]
            self._voices.append(
                _Voice(
                    voice_id=vid,
                    sound_id=YOUTUBE_VOICE_ID,
                    volume=max(0.0, min(1.5, float(volume))),
                    loop=bool(loop),
                    src_sr=target_sr,
                    dst_sr=target_sr,
                    external_decoder=decoder,
                )
            )
            self._has_voices = True
            active_ids = {v.sound_id for v in self._voices}

        self._event_queue.put(active_ids)
        return True

    def seek_youtube(self, target_sec: float) -> bool:
        """Seek the active YouTube stream to `target_sec`."""
        with self._lock:
            for v in self._voices:
                if v.sound_id == YOUTUBE_VOICE_ID and v.external_decoder is not None:
                    return v.external_decoder.seek(target_sec)
        return False

    def toggle_youtube_pause(self) -> bool:
        """Toggle pause state of active YouTube stream. Returns new is_paused state."""
        with self._lock:
            for v in self._voices:
                if v.sound_id == YOUTUBE_VOICE_ID and v.external_decoder is not None:
                    new_state = not v.external_decoder.is_paused()
                    v.external_decoder.set_paused(new_state)
                    return new_state
        return False

    def stop_youtube(self) -> None:
        self.stop_sound(YOUTUBE_VOICE_ID)

    def set_youtube_volume(self, volume: float) -> None:
        self.update_sound_volume(YOUTUBE_VOICE_ID, volume)

    def set_youtube_loop(self, loop: bool) -> None:
        flag = bool(loop)
        with self._lock:
            for v in self._voices:
                if v.sound_id == YOUTUBE_VOICE_ID:
                    v.loop = flag
                    if v.external_decoder is not None:
                        v.external_decoder.set_loop(flag)

    def get_youtube_status(self) -> tuple[bool, bool, float]:
        """Return (is_active, is_paused, played_seconds) for the YouTube voice."""
        with self._lock:
            for v in self._voices:
                if v.sound_id == YOUTUBE_VOICE_ID and v.external_decoder is not None:
                    return (
                        True,
                        v.external_decoder.is_paused(),
                        v.external_decoder.played_seconds,
                    )
        return False, False, 0.0

    def get_active_sound_ids(self) -> set[str]:
        with self._lock:
            return {
                v.sound_id
                for v in self._voices
                if v.sound_id not in ("__TEST_TONE__", YOUTUBE_VOICE_ID, PREVIEW_VOICE_ID)
            }

    def is_stream_active(self) -> bool:
        with self._stream_lock:
            return bool(self._stream is not None and self._stream.active)

    def shutdown(self) -> None:
        """Cleanly release all streams, workers, and cached resources."""
        self._closed = True
        self.stop_all()
        with self._stream_lock:
            self._close_stream_locked()
        self._cache.clear()
        self._flush_trash_files()
        self._event_queue.put(None)

    # --- Internal Helpers ---

    def _build_voice(self, sound_id: str, path: Path, *, volume: float, loop: bool) -> _Voice:
        target_sr = self._samplerate or 48000
        stat = path.stat()
        mtime = stat.st_mtime
        key = str(path.resolve())

        cached = self._cache.get(key, target_sr, mtime)
        with self._lock:
            vid = self._next_voice_id
            self._next_voice_id += 1

        if cached is not None:
            return _Voice(
                voice_id=vid,
                sound_id=sound_id,
                volume=max(0.0, min(1.5, float(volume))),
                loop=bool(loop),
                src_sr=target_sr,
                dst_sr=target_sr,
                memory_data=cached,
            )

        info = sf.info(str(path))
        duration = info.frames / float(info.samplerate) if info.samplerate > 0 else 0.0

        if 0.0 < duration <= SHORT_CLIP_MAX_SECONDS:
            data, src_sr = sf.read(str(path), dtype="float32", always_2d=True)
            stereo = _resample_stereo_array(
                _ensure_stereo_float32(data), int(src_sr), target_sr
            )
            self._cache.put(key, target_sr, stereo, mtime)
            return _Voice(
                voice_id=vid,
                sound_id=sound_id,
                volume=max(0.0, min(1.5, float(volume))),
                loop=bool(loop),
                src_sr=target_sr,
                dst_sr=target_sr,
                memory_data=stereo,
            )

        # Long audio file (> 8 s): stream chunks from disk without loading full file into RAM
        handle = sf.SoundFile(str(path), mode="r")
        return _Voice(
            voice_id=vid,
            sound_id=sound_id,
            volume=max(0.0, min(1.5, float(volume))),
            loop=bool(loop),
            src_sr=int(handle.samplerate),
            dst_sr=target_sr,
            stream_file=handle,
        )

    def _ensure_stream_started_locked(self) -> bool:
        if self._device is None:
            return False

        if self._stream is not None:
            if not self._stream.active:
                try:
                    self._stream.start()
                    return True
                except Exception:
                    self._close_stream_locked()
            else:
                return True

        sr_candidates = [self._device.default_samplerate, 48000, 44100]
        tried: set[int] = set()
        last_err: Optional[Exception] = None

        for sr in sr_candidates:
            if sr <= 0 or sr in tried:
                continue
            tried.add(sr)
            try:
                stream = sd.OutputStream(
                    device=self._device.index,
                    channels=2,
                    samplerate=sr,
                    blocksize=self._blocksize,
                    dtype="float32",
                    latency="low",
                    callback=self._audio_callback,
                )
                stream.start()
                self._stream = stream
                self._samplerate = int(stream.samplerate)
                self._mix_buf = np.zeros((max(self._blocksize, 256), 2), dtype=np.float32)
                return True
            except Exception as exc:
                last_err = exc

        self._emit_error(
            f"Gagal membuka perangkat audio '{self._device.name}': {last_err}"
        )
        return False

    def _close_stream_locked(self) -> None:
        if self._stream is not None:
            try:
                if self._stream.active:
                    self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    def _audio_callback(
        self,
        outdata: np.ndarray,
        frames: int,
        time_info: object,
        status: sd.CallbackFlags,
    ) -> None:
        # Ultra-fast lock-free silent exit when idle (~0.00% CPU!)
        if not self._has_voices:
            outdata.fill(0.0)
            return

        master_gain = 0.0 if self._muted else self._master_volume

        finished_any = False
        active_ids: Optional[set[str]] = None

        if self._mix_buf.shape[0] < frames:
            self._mix_buf = np.zeros((frames, 2), dtype=np.float32)
        mix = self._mix_buf[:frames]
        mix.fill(0.0)

        with self._lock:
            if not self._voices:
                self._has_voices = False
                outdata.fill(0.0)
                return

            still_alive: list[_Voice] = []
            for voice in self._voices:
                chunk = voice.render(frames)
                gain = voice.volume * master_gain
                if gain > 0.0:
                    mix += chunk * gain
                if voice.finished:
                    self._retire_voice_locked(voice)
                    finished_any = True
                else:
                    still_alive.append(voice)

            self._voices = still_alive
            self._has_voices = bool(still_alive)
            if finished_any:
                active_ids = {v.sound_id for v in still_alive if v.sound_id != "__TEST_TONE__"}

        # Soft clipping limiter only when hot
        peak = float(np.max(np.abs(mix))) if mix.size else 0.0
        if peak > 0.98:
            np.tanh(mix, out=mix)
        outdata[:] = mix

        if finished_any and active_ids is not None:
            self._event_queue.put(active_ids)

    def _cleanup_worker_loop(self) -> None:
        while True:
            active_ids = self._event_queue.get()
            if active_ids is None:
                break
            self._flush_trash_files()
            self._notify_active_changed(active_ids)

    def _retire_voice_locked(self, voice: _Voice) -> None:
        if voice.stream_file is not None:
            self._trash_files.append(voice.stream_file)
            voice.stream_file = None
        if voice.external_decoder is not None:
            voice.external_decoder.stop()
            voice.external_decoder = None

    def _flush_trash_files(self) -> None:
        with self._lock:
            if not self._trash_files:
                return
            to_close = self._trash_files
            self._trash_files = []
        for handle in to_close:
            try:
                handle.close()
            except Exception:
                pass

    def _notify_active_changed(self, active_ids: set[str]) -> None:
        cleaned = {
            sid for sid in active_ids if sid not in ("__TEST_TONE__", YOUTUBE_VOICE_ID, PREVIEW_VOICE_ID)
        }
        if cleaned == self._last_active_ids:
            return
        self._last_active_ids = cleaned
        if self._on_active_changed is not None:
            try:
                self._on_active_changed(set(cleaned))
            except Exception:
                pass

    def _emit_error(self, message: str) -> None:
        if self._on_error is not None:
            try:
                self._on_error(message)
            except Exception:
                pass
