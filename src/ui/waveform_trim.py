"""Interactive Discord-style audio waveform trimmer widget (pure QPainter, zero GPU/WebView)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import numpy as np
import soundfile as sf
from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QMouseEvent, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget


def extract_waveform_peaks(file_path: str | Path, num_bars: int = 96) -> tuple[list[float], float]:
    """Extract normalized [0..1] amplitude peaks and total duration in seconds."""
    bars = max(16, int(num_bars))
    with sf.SoundFile(str(file_path), mode="r") as f:
        total_frames = int(f.frames)
        sr = int(f.samplerate)
        if total_frames <= 0 or sr <= 0:
            return [0.1] * bars, 0.0
        duration = total_frames / float(sr)

        peaks = np.zeros(bars, dtype=np.float32)
        if total_frames <= sr * 20:
            data = f.read(dtype="float32", always_2d=True)
            mono = np.max(np.abs(data), axis=1) if data.size else np.zeros(1, dtype=np.float32)
            edges = np.linspace(0, len(mono), bars + 1, dtype=int)
            for i in range(bars):
                lo = int(edges[i])
                hi = max(lo + 1, int(edges[i + 1]))
                seg = mono[lo:hi]
                peaks[i] = float(np.max(seg)) if seg.size else 0.0
        else:
            step = total_frames / float(bars)
            win = max(256, min(2048, int(step)))
            for i in range(bars):
                pos = min(total_frames - 1, int(i * step))
                f.seek(pos)
                chunk = f.read(win, dtype="float32", always_2d=True)
                if chunk.size:
                    peaks[i] = float(np.max(np.abs(chunk)))

        mx = float(np.max(peaks))
        if mx > 1e-6:
            peaks /= mx
        return peaks.tolist(), duration


class WaveformTrimWidget(QWidget):
    """Discord-style interactive waveform display with draggable start/end trim handles."""

    range_changed = Signal(float, float)  # (start_sec, end_sec)

    _PAD_X = 10.0
    _PAD_Y = 6.0
    _HANDLE_HIT_PX = 10.0

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._peaks: list[float] = []
        self._duration: float = 0.0
        self._start_sec: float = 0.0
        self._end_sec: float = 0.0
        self._playhead_sec: Optional[float] = None
        self._trim_enabled: bool = True

        self._drag_mode: Optional[str] = None  # "start" | "end" | "window"
        self._drag_anchor_x: float = 0.0
        self._drag_init_start: float = 0.0
        self._drag_init_end: float = 0.0
        self._hover_part: Optional[str] = None

        self.setMouseTracking(True)
        self.setMinimumHeight(64)
        self.setMaximumHeight(74)

    @property
    def start_sec(self) -> float:
        return self._start_sec

    @property
    def end_sec(self) -> float:
        return self._end_sec

    @property
    def clip_duration(self) -> float:
        return max(0.0, self._end_sec - self._start_sec)

    @property
    def total_duration(self) -> float:
        return self._duration

    def set_waveform(
        self,
        peaks: list[float],
        duration: float,
        *,
        trim_enabled: bool = True,
    ) -> None:
        self._peaks = list(peaks)
        self._duration = max(0.0, float(duration))
        self._start_sec = 0.0
        self._end_sec = self._duration
        self._playhead_sec = None
        self._trim_enabled = bool(trim_enabled)
        self.update()

    def clear_waveform(self) -> None:
        self._peaks = []
        self._duration = 0.0
        self._start_sec = 0.0
        self._end_sec = 0.0
        self._playhead_sec = None
        self.update()

    def set_range(self, start_sec: float, end_sec: float, *, emit: bool = False) -> None:
        if self._duration <= 0.0:
            return
        min_gap = min(0.15, self._duration)
        s = max(0.0, min(float(start_sec), max(0.0, self._duration - min_gap)))
        e = max(s + min_gap, min(float(end_sec), self._duration))
        self._start_sec = s
        self._end_sec = e
        self.update()
        if emit:
            self.range_changed.emit(self._start_sec, self._end_sec)

    def set_playhead(self, sec: Optional[float]) -> None:
        self._playhead_sec = sec
        self.update()

    # --- Coordinate Helpers ---

    def _track_rect(self) -> QRectF:
        w = max(20.0, float(self.width()) - 2.0 * self._PAD_X)
        h = max(20.0, float(self.height()) - 2.0 * self._PAD_Y)
        return QRectF(self._PAD_X, self._PAD_Y, w, h)

    def _sec_to_x(self, sec: float) -> float:
        rect = self._track_rect()
        if self._duration <= 0.0:
            return rect.left()
        ratio = max(0.0, min(1.0, sec / self._duration))
        return rect.left() + ratio * rect.width()

    def _x_to_sec(self, x: float) -> float:
        rect = self._track_rect()
        if self._duration <= 0.0 or rect.width() <= 0.0:
            return 0.0
        ratio = max(0.0, min(1.0, (x - rect.left()) / rect.width()))
        return ratio * self._duration

    def _hit_test(self, x: float) -> Optional[str]:
        if not self._trim_enabled or self._duration <= 0.1:
            return None
        xs = self._sec_to_x(self._start_sec)
        xe = self._sec_to_x(self._end_sec)
        ds = abs(x - xs)
        de = abs(x - xe)
        if ds <= self._HANDLE_HIT_PX or de <= self._HANDLE_HIT_PX:
            return "start" if ds <= de else "end"
        if xs < x < xe:
            return "window"
        return None

    # --- Painting ---

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = self._track_rect()
        if not self._peaks or self._duration <= 0.0:
            # Subtle placeholder bars + hint
            n_ph = 72
            slot_w = rect.width() / n_ph
            bar_w = max(1.6, slot_w * 0.52)
            cy = rect.center().y()
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(QColor("#2c303c")))
            for i in range(n_ph):
                amp = 0.2 + 0.5 * abs(np.sin(i * 0.35))
                bh = max(4.0, amp * (rect.height() - 16.0))
                bx = rect.left() + i * slot_w + (slot_w - bar_w) * 0.5
                p.drawRoundedRect(QRectF(bx, cy - bh * 0.5, bar_w, bh), bar_w * 0.5, bar_w * 0.5)

            p.setPen(QColor("#80848e"))
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, "Pilih file audio untuk melihat waveform")
            p.end()
            return

        xs = self._sec_to_x(self._start_sec)
        xe = self._sec_to_x(self._end_sec)
        n = len(self._peaks)
        slot_w = rect.width() / n
        bar_w = max(1.6, min(4.0, slot_w * 0.56))
        cy = rect.center().y()
        max_h = rect.height() - 4.0

        active_brush = QBrush(QColor("#eef1f6"))
        dim_brush = QBrush(QColor("#4e5058"))
        p.setPen(Qt.PenStyle.NoPen)

        for i, amp in enumerate(self._peaks):
            bx = rect.left() + i * slot_w + (slot_w - bar_w) * 0.5
            cx = bx + bar_w * 0.5
            inside = (not self._trim_enabled) or (xs - 1.0 <= cx <= xe + 1.0)
            p.setBrush(active_brush if inside else dim_brush)
            bh = max(4.0, float(amp) * max_h)
            p.drawRoundedRect(QRectF(bx, cy - bh * 0.5, bar_w, bh), bar_w * 0.5, bar_w * 0.5)

        # Dark scrim over trimmed-out left/right regions
        if self._trim_enabled:
            scrim = QColor(15, 17, 23, 125)
            if xs > rect.left() + 1.0:
                p.fillRect(QRectF(rect.left(), rect.top(), xs - rect.left(), rect.height()), scrim)
            if xe < rect.right() - 1.0:
                p.fillRect(QRectF(xe, rect.top(), rect.right() - xe, rect.height()), scrim)

        # Live preview playhead
        if self._playhead_sec is not None:
            xp = self._sec_to_x(self._playhead_sec)
            p.setPen(QPen(QColor("#5865f2"), 2.0))
            p.drawLine(int(round(xp)), int(rect.top()), int(round(xp)), int(rect.bottom()))

        # Discord-style draggable start/end handles
        if self._trim_enabled:
            for part, hx in (("start", xs), ("end", xe)):
                is_hot = self._drag_mode == part or self._hover_part == part
                accent = QColor("#7983f5") if is_hot else QColor("#ffffff")

                # Subtle blurple halo on hover/drag
                if is_hot:
                    p.setPen(QPen(QColor(88, 101, 242, 160), 4.0))
                    p.drawLine(int(round(hx)), int(rect.top()), int(round(hx)), int(rect.bottom()))

                p.setPen(QPen(accent if not is_hot else QColor("#ffffff"), 2.0))
                p.drawLine(int(round(hx)), int(rect.top()), int(round(hx)), int(rect.bottom()))

                # Centered pill grip
                grip_w = 6.0
                grip_h = 20.0
                grip_rect = QRectF(hx - grip_w * 0.5, cy - grip_h * 0.5, grip_w, grip_h)
                path = QPainterPath()
                path.addRoundedRect(grip_rect, 3.0, 3.0)
                p.fillPath(path, QBrush(QColor("#ffffff")))
                if is_hot:
                    p.setPen(QPen(QColor("#5865f2"), 1.2))
                    p.drawPath(path)

        p.end()

    # --- Mouse Interaction ---

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._hit_test(event.position().x())
            if hit is not None:
                self._drag_mode = hit
                self._drag_anchor_x = event.position().x()
                self._drag_init_start = self._start_sec
                self._drag_init_end = self._end_sec
                if hit == "window":
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        x = event.position().x()
        if self._drag_mode is not None and self._duration > 0.1:
            min_gap = min(0.15, self._duration)
            if self._drag_mode == "start":
                sec = self._x_to_sec(x)
                self._start_sec = max(0.0, min(sec, self._end_sec - min_gap))
            elif self._drag_mode == "end":
                sec = self._x_to_sec(x)
                self._end_sec = max(self._start_sec + min_gap, min(sec, self._duration))
            elif self._drag_mode == "window":
                rect = self._track_rect()
                dx_sec = ((x - self._drag_anchor_x) / max(1.0, rect.width())) * self._duration
                span = self._drag_init_end - self._drag_init_start
                new_start = max(0.0, min(self._drag_init_start + dx_sec, self._duration - span))
                self._start_sec = new_start
                self._end_sec = new_start + span

            self.update()
            self.range_changed.emit(self._start_sec, self._end_sec)
            event.accept()
            return

        hit = self._hit_test(x)
        if hit != self._hover_part:
            self._hover_part = hit
            self.update()
        if hit in ("start", "end"):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif hit == "window":
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag_mode is not None:
            self._drag_mode = None
            hit = self._hit_test(event.position().x())
            if hit in ("start", "end"):
                self.setCursor(Qt.CursorShape.SizeHorCursor)
            elif hit == "window":
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor)
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:
        if self._hover_part is not None:
            self._hover_part = None
            self.update()
        if self._drag_mode is None:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        super().leaveEvent(event)
