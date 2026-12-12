"""Lightweight audio-only YouTube resolver & streaming decoder (no thumbnails, no video, no WebView).

Design goals:
- Extract ONLY the audio stream URL and minimal text metadata (title, channel, duration).
- Never fetch, download, decode, or store thumbnails or video frames.
- Decode & resample audio in-process via PyAV (`libavformat`/`libavcodec`/`libswresample`)
  into a bounded ~2-second float32 PCM ring buffer (< 1 MB RAM) for zero-allocation,
  real-time playback through the existing `AudioEngine`.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import re
import threading
from typing import Callable, Optional
from urllib.parse import parse_qs, urlparse

import av
import numpy as np
import yt_dlp


YOUTUBE_URL_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
}


def is_valid_youtube_url(url: str) -> bool:
    """Validate that a string is a supported YouTube HTTP/HTTPS link."""
    raw = (url or "").strip()
    if not raw:
        return False
    if not re.match(r"^https?://", raw, re.IGNORECASE):
        return False
    try:
        parsed = urlparse(raw)
    except Exception:
        return False
    host = (parsed.hostname or "").lower()
    if host not in YOUTUBE_URL_HOSTS:
        return False
    if host.endswith("youtu.be"):
        return len(parsed.path.strip("/")) > 0
    return bool(parsed.query or parsed.path.strip("/"))


def format_duration(seconds: float) -> str:
    """Format seconds into MM:SS or HH:MM:SS."""
    total = max(0, int(seconds))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs:d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def parse_time_to_seconds(text: str) -> float:
    """Parse seconds, MM:SS, HH:MM:SS, or YouTube shorthand (1m30s, 45s) into seconds."""
    raw = (text or "").strip()
    if not raw:
        return 0.0

    # Plain number (seconds, int or float)
    if re.fullmatch(r"\d+(?:\.\d+)?", raw):
        return float(raw)

    # MM:SS or HH:MM:SS (optional fractional seconds)
    if ":" in raw:
        parts = raw.split(":")
        if len(parts) not in (2, 3):
            raise ValueError("Format waktu tidak valid. Contoh: 30, 1:30, atau 1m30s.")
        try:
            nums = [float(p) for p in parts]
        except ValueError as exc:
            raise ValueError("Format waktu tidak valid. Contoh: 30, 1:30, atau 1m30s.") from exc
        if any(n < 0 for n in nums):
            raise ValueError("Format waktu tidak valid. Contoh: 30, 1:30, atau 1m30s.")
        if len(nums) == 2:
            if nums[1] >= 60:
                raise ValueError("Format waktu tidak valid. Contoh: 30, 1:30, atau 1m30s.")
            return nums[0] * 60.0 + nums[1]
        if nums[1] >= 60 or nums[2] >= 60:
            raise ValueError("Format waktu tidak valid. Contoh: 30, 1:30, atau 1m30s.")
        return nums[0] * 3600.0 + nums[1] * 60.0 + nums[2]

    # YouTube shorthand: e.g. 1h2m3s, 1m30s, 2m, 45s
    m = re.fullmatch(
        r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?",
        raw,
        re.IGNORECASE,
    )
    if m and any(m.groups()):
        hrs = float(m.group(1) or 0.0)
        mins = float(m.group(2) or 0.0)
        secs = float(m.group(3) or 0.0)
        return hrs * 3600.0 + mins * 60.0 + secs

    raise ValueError("Format waktu tidak valid. Contoh: 30, 1:30, atau 1m30s.")


def extract_url_start_seconds(url: str) -> float:
    """Extract start timestamp from YouTube URL query (?t=, &start=) or fragment (#t=)."""
    raw = (url or "").strip()
    if not raw:
        return 0.0
    try:
        parsed = urlparse(raw)
        qs = parse_qs(parsed.query)
        for key in ("t", "start"):
            vals = qs.get(key)
            if vals and vals[0]:
                return parse_time_to_seconds(vals[0])
        if parsed.fragment:
            frag_qs = parse_qs(parsed.fragment)
            for key in ("t", "start"):
                vals = frag_qs.get(key)
                if vals and vals[0]:
                    return parse_time_to_seconds(vals[0])
    except Exception:
        pass
    return 0.0


@dataclass(frozen=True)
class YouTubeAudioTrack:
    """Text-only metadata + direct audio stream URL (zero thumbnail/video fields)."""

    source_url: str
    stream_url: str
    title: str
    channel: str = ""
    duration_sec: float = 0.0
    audio_codec: str = ""
    abr_kbps: float = 0.0
    is_live: bool = False
    http_headers: dict[str, str] = field(default_factory=dict)


def resolve_youtube_audio(url: str) -> YouTubeAudioTrack:
    """Resolve a YouTube link to its audio-only stream URL and basic text metadata.

    Explicitly disables thumbnails, video downloads, and playlists to minimize network & RAM.
    """
    cleaned_url = (url or "").strip()
    if not is_valid_youtube_url(cleaned_url):
        raise ValueError(
            "Link YouTube tidak valid. Contoh: https://www.youtube.com/watch?v=... atau https://youtu.be/..."
        )

    ydl_opts = {
        "format": "bestaudio[acodec^=opus]/bestaudio/best",
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "writethumbnail": False,
        "write_all_thumbnails": False,
        "writeinfojson": False,
        "extract_flat": False,
        "socket_timeout": 15,
        # Avoid spawning any thumbnail or post-processing checks
        "postprocessors": [],
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(cleaned_url, download=False)

    if not isinstance(info, dict):
        raise RuntimeError("Gagal membaca informasi audio dari link YouTube.")

    # Pick direct audio URL from top-level or selected format
    stream_url = info.get("url") or ""
    http_headers = dict(info.get("http_headers") or {})
    acodec = str(info.get("acodec") or "")
    abr = float(info.get("abr") or 0.0)

    if not stream_url and isinstance(info.get("formats"), list):
        audio_only = [
            f for f in info["formats"]
            if isinstance(f, dict)
            and f.get("url")
            and f.get("acodec") not in (None, "none")
            and f.get("vcodec") in (None, "none")
        ]
        if audio_only:
            audio_only.sort(key=lambda f: float(f.get("abr") or 0.0), reverse=True)
            best = audio_only[0]
            stream_url = str(best["url"])
            acodec = str(best.get("acodec") or acodec)
            abr = float(best.get("abr") or abr)
            if isinstance(best.get("http_headers"), dict):
                http_headers = dict(best["http_headers"])

    if not stream_url:
        raise RuntimeError("Stream audio tidak ditemukan untuk link YouTube tersebut.")

    title = str(info.get("title") or "YouTube Audio").strip()
    channel = str(info.get("uploader") or info.get("channel") or "").strip()
    duration_sec = float(info.get("duration") or 0.0)
    is_live = bool(info.get("is_live", False))

    return YouTubeAudioTrack(
        source_url=cleaned_url,
        stream_url=stream_url,
        title=title,
        channel=channel,
        duration_sec=duration_sec,
        audio_codec=acodec,
        abr_kbps=abr,
        is_live=is_live,
        http_headers=http_headers,
    )


class YouTubeStreamDecoder:
    """Bounded-memory streaming decoder for a YouTube audio URL (or local test audio file).

    Reads packets via PyAV on a background thread and keeps at most `max_buffer_seconds`
    of decoded stereo float32 PCM in RAM (~384 KB per second at 48 kHz).
    """

    def __init__(
        self,
        track: YouTubeAudioTrack,
        target_samplerate: int = 48000,
        *,
        max_buffer_seconds: float = 2.5,
        loop: bool = False,
        start_sec: float = 0.0,
        on_error: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.track = track
        self.target_samplerate = max(8000, int(target_samplerate))
        self.max_frames = int(self.target_samplerate * max_buffer_seconds)
        self.loop = bool(loop)
        self._on_error = on_error

        clamped_start = max(0.0, float(start_sec or 0.0))
        if track.is_live:
            clamped_start = 0.0
        elif track.duration_sec > 0.0:
            clamped_start = min(clamped_start, max(0.0, track.duration_sec - 0.5))
        self._start_sec = clamped_start

        self._cond = threading.Condition()
        self._chunks: deque[np.ndarray] = deque()
        self._head_offset = 0
        self._buffered_frames = 0
        self._played_frames = int(round(self._start_sec * self.target_samplerate))
        self._seek_request: Optional[float] = None
        self._eof = False
        self._stopped = False
        self._paused = False
        self._ready = False
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._decode_loop,
            name="YouTubeAudioDecoder",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        with self._cond:
            self._stopped = True
            self._chunks.clear()
            self._head_offset = 0
            self._buffered_frames = 0
            self._cond.notify_all()

    def set_paused(self, paused: bool) -> None:
        with self._cond:
            self._paused = bool(paused)
            self._cond.notify_all()

    def is_paused(self) -> bool:
        with self._cond:
            return self._paused

    def set_loop(self, loop: bool) -> None:
        with self._cond:
            self.loop = bool(loop)

    def seek(self, target_sec: float) -> bool:
        """Request an asynchronous seek to `target_sec` on the active stream."""
        if self.track.is_live:
            return False
        t = max(0.0, float(target_sec))
        if self.track.duration_sec > 0.0:
            t = min(t, max(0.0, self.track.duration_sec - 0.5))
        with self._cond:
            if self._stopped:
                return False
            self._seek_request = t
            self._chunks.clear()
            self._head_offset = 0
            self._buffered_frames = 0
            self._played_frames = int(round(t * self.target_samplerate))
            self._eof = False
            self._cond.notify_all()
            return True

    @property
    def played_seconds(self) -> float:
        return self._played_frames / float(self.target_samplerate)

    @property
    def is_finished(self) -> bool:
        with self._cond:
            return self._stopped or (self._eof and self._buffered_frames == 0)

    def read_frames(self, n_frames: int) -> tuple[np.ndarray, bool]:
        """Non-blocking read for the real-time audio callback.

        Returns `(stereo_float32_array, is_finished)`.
        """
        if n_frames <= 0:
            return np.empty((0, 2), dtype=np.float32), False

        with self._cond:
            if self._stopped:
                return np.zeros((n_frames, 2), dtype=np.float32), True

            if self._paused:
                return np.zeros((n_frames, 2), dtype=np.float32), False

            if self._buffered_frames == 0:
                if self._eof:
                    return np.zeros((n_frames, 2), dtype=np.float32), True
                # Brief underrun while buffering: output silence without blocking callback
                return np.zeros((n_frames, 2), dtype=np.float32), False

            out = np.zeros((n_frames, 2), dtype=np.float32)
            written = 0

            while written < n_frames and self._chunks:
                head = self._chunks[0]
                avail = head.shape[0] - self._head_offset
                take = min(n_frames - written, avail)
                out[written : written + take] = head[self._head_offset : self._head_offset + take]
                written += take
                self._head_offset += take
                self._buffered_frames -= take
                self._played_frames += take
                if self._head_offset >= head.shape[0]:
                    self._chunks.popleft()
                    self._head_offset = 0

            finished = self._eof and self._buffered_frames == 0
            self._cond.notify_all()
            return out, finished

    def _open_container(self) -> av.container.InputContainer:
        url = self.track.stream_url
        options: dict[str, str] = {}
        if url.startswith(("http://", "https://")):
            options = {
                "reconnect": "1",
                "reconnect_streamed": "1",
                "reconnect_delay_max": "5",
            }
            if self.track.http_headers:
                ua = self.track.http_headers.get("User-Agent")
                if ua:
                    options["user_agent"] = ua
                hdr_lines = [
                    f"{k}: {v}"
                    for k, v in self.track.http_headers.items()
                    if k.lower() != "user-agent"
                ]
                if hdr_lines:
                    options["headers"] = "\r\n".join(hdr_lines) + "\r\n"

        return av.open(url, mode="r", options=options or None, timeout=(10.0, 15.0))

    def _perform_seek(
        self,
        container: av.container.InputContainer,
        stream: av.audio.stream.AudioStream,
        target_sec: float,
    ) -> tuple[av.audio.resampler.AudioResampler, float]:
        """Seek container to `target_sec` (backward to nearest keyframe) and return fresh resampler."""
        if target_sec > 0.0:
            try:
                container.seek(int(target_sec * av.time_base), backward=True, any_frame=False)
            except Exception:
                if stream.time_base:
                    ts = int(target_sec / float(stream.time_base))
                    container.seek(ts, stream=stream, backward=True, any_frame=False)
                else:
                    raise
        else:
            container.seek(0, backward=True, any_frame=False)

        resampler = av.audio.resampler.AudioResampler(
            format="flt",
            layout="stereo",
            rate=self.target_samplerate,
        )
        return resampler, max(0.0, float(target_sec))

    def _decode_loop(self) -> None:
        container: Optional[av.container.InputContainer] = None
        try:
            next_start_sec = self._start_sec
            while not self._stopped:
                container = self._open_container()
                audio_streams = container.streams.audio
                if not audio_streams:
                    raise RuntimeError("Tidak ada stream audio pada sumber YouTube ini.")

                stream = audio_streams[0]
                resampler = av.audio.resampler.AudioResampler(
                    format="flt",
                    layout="stereo",
                    rate=self.target_samplerate,
                )
                skip_until_sec = 0.0
                if next_start_sec > 0.0 and not self.track.is_live:
                    resampler, skip_until_sec = self._perform_seek(container, stream, next_start_sec)

                reopen_for_seek = False
                while not self._stopped:
                    seek_triggered = False

                    for packet in container.demux(stream):
                        with self._cond:
                            if self._stopped:
                                break
                            req = self._seek_request
                            if req is not None:
                                self._seek_request = None
                                seek_triggered = True
                                seek_target = req
                                break
                        if self._stopped:
                            break

                        for frame in packet.decode():
                            with self._cond:
                                if self._stopped:
                                    break
                                req = self._seek_request
                                if req is not None:
                                    self._seek_request = None
                                    seek_triggered = True
                                    seek_target = req
                                    break
                            if self._stopped:
                                break

                            # Frame-accurate trimming after backward keyframe seek
                            trim_samples = 0
                            if skip_until_sec > 0.0:
                                pts_sec = (
                                    float(frame.pts * stream.time_base)
                                    if frame.pts is not None and stream.time_base
                                    else None
                                )
                                if pts_sec is not None:
                                    frame_sr = float(frame.sample_rate or self.target_samplerate)
                                    frame_dur = frame.samples / frame_sr
                                    if pts_sec + frame_dur <= skip_until_sec:
                                        continue
                                    if pts_sec < skip_until_sec:
                                        trim_samples = int(
                                            round((skip_until_sec - pts_sec) * self.target_samplerate)
                                        )
                                    skip_until_sec = 0.0
                                else:
                                    skip_until_sec = 0.0

                            for out_frame in resampler.resample(frame):
                                arr = out_frame.to_ndarray()
                                stereo = np.ascontiguousarray(arr.reshape(-1, 2), dtype=np.float32)
                                if trim_samples > 0:
                                    if trim_samples >= stereo.shape[0]:
                                        trim_samples -= stereo.shape[0]
                                        continue
                                    stereo = np.ascontiguousarray(stereo[trim_samples:], dtype=np.float32)
                                    trim_samples = 0
                                if stereo.shape[0] > 0:
                                    if not self._push_pcm(stereo):
                                        # Woken up by seek or stop
                                        with self._cond:
                                            req = self._seek_request
                                            if req is not None and not self._stopped:
                                                self._seek_request = None
                                                seek_triggered = True
                                                seek_target = req
                                        break
                                if self._stopped:
                                    break
                            if seek_triggered or self._stopped:
                                break
                        if seek_triggered or self._stopped:
                            break

                    if self._stopped:
                        break

                    if seek_triggered:
                        try:
                            resampler, skip_until_sec = self._perform_seek(
                                container, stream, seek_target
                            )
                            continue
                        except Exception:
                            # Fallback: reopen HTTP container cleanly if in-place seek fails
                            next_start_sec = seek_target
                            reopen_for_seek = True
                            break

                    # Flush resampler tail if demux reached natural EOF
                    for out_frame in resampler.resample(None):
                        if self._stopped:
                            break
                        arr = out_frame.to_ndarray()
                        stereo = np.ascontiguousarray(arr.reshape(-1, 2), dtype=np.float32)
                        if stereo.shape[0] > 0:
                            if not self._push_pcm(stereo):
                                break

                    # Check if a seek arrived right at EOF
                    with self._cond:
                        req = self._seek_request
                        if req is not None and not self._stopped:
                            self._seek_request = None
                            seek_triggered = True
                            seek_target = req
                    if seek_triggered:
                        try:
                            resampler, skip_until_sec = self._perform_seek(
                                container, stream, seek_target
                            )
                            continue
                        except Exception:
                            next_start_sec = seek_target
                            reopen_for_seek = True
                            break
                    break

                container.close()
                container = None

                if reopen_for_seek:
                    continue

                with self._cond:
                    # Wait briefly if EOF was reached and a seek request didn't come in
                    should_loop = self.loop and not self._stopped and not self.track.is_live
                    if not should_loop:
                        self._eof = True
                        self._cond.notify_all()
                        break
                    # Reset played frames counter on loop restart
                    next_start_sec = self._start_sec
                    self._played_frames = int(round(self._start_sec * self.target_samplerate))
        except Exception as exc:
            if not self._stopped and self._on_error is not None:
                try:
                    self._on_error(f"Gagal streaming audio YouTube: {exc}")
                except Exception:
                    pass
            with self._cond:
                self._eof = True
                self._cond.notify_all()
        finally:
            if container is not None:
                try:
                    container.close()
                except Exception:
                    pass

    def _push_pcm(self, stereo: np.ndarray) -> bool:
        """Push decoded PCM chunk into ring buffer. Returns False if interrupted by stop or seek."""
        with self._cond:
            while (
                self._buffered_frames >= self.max_frames
                and not self._stopped
                and self._seek_request is None
            ):
                self._cond.wait(timeout=0.1)
            if self._stopped or self._seek_request is not None:
                return False
            self._chunks.append(stereo)
            self._buffered_frames += stereo.shape[0]
            self._ready = True
            self._cond.notify_all()
            return True
