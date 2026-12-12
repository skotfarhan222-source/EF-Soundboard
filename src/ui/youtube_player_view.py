"""Compact text-only YouTube Audio Player bar for the Soundboard Dashboard (no thumbnails, no video, no WebView)."""

from __future__ import annotations

import threading
from typing import Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSlider,
    QStyle,
    QStyleOptionSlider,
    QVBoxLayout,
)

from ..audio_engine import AudioEngine
from ..youtube_audio import (
    YouTubeAudioTrack,
    extract_url_start_seconds,
    format_duration,
    is_valid_youtube_url,
    parse_time_to_seconds,
    resolve_youtube_audio,
)


class _ClickableSeekSlider(QSlider):
    """QSlider where clicking anywhere on the track immediately seeks to that position."""

    seek_committed = Signal(int)

    def __init__(self, orientation: Qt.Orientation, parent=None) -> None:
        super().__init__(orientation, parent)
        self.sliderReleased.connect(lambda: self.seek_committed.emit(self.value()))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            opt = QStyleOptionSlider()
            self.initStyleOption(opt)
            groove = self.style().subControlRect(
                QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderGroove, self
            )
            handle = self.style().subControlRect(
                QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderHandle, self
            )
            span = max(1, groove.width() - handle.width())
            pos = event.position().x() - groove.x() - handle.width() / 2.0
            ratio = max(0.0, min(1.0, pos / float(span)))
            val = int(round(self.minimum() + ratio * (self.maximum() - self.minimum())))
            self.setValue(val)
            self.sliderMoved.emit(val)
            self.seek_committed.emit(val)
            event.accept()
            return
        super().mousePressEvent(event)


class YouTubeDashboardBar(QFrame):
    """Compact audio-only YouTube player card embedded directly on the Soundboard Dashboard."""

    _sig_resolved = Signal(int, object)  # (request_token, YouTubeAudioTrack)
    _sig_resolve_error = Signal(int, str)

    def __init__(self, audio_engine: AudioEngine, parent=None) -> None:
        super().__init__(parent)
        self._audio = audio_engine
        self._request_token = 0
        self._pending_start_sec = 0.0
        self._current_track: Optional[YouTubeAudioTrack] = None
        self._dragging_seek = False
        self._user_edited_start = False

        self.setObjectName("PanelCard")

        self._sig_resolved.connect(self._on_track_resolved)
        self._sig_resolve_error.connect(self._on_resolve_failed)

        # Lightweight UI timer active ONLY while playing YouTube audio
        self._progress_timer = QTimer(self)
        self._progress_timer.setInterval(400)
        self._progress_timer.timeout.connect(self._poll_playback_progress)

        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 9, 12, 9)
        root.setSpacing(6)

        # Row 1: Label + URL input + Start Time input + Putar button + Status pill
        top_row = QHBoxLayout()
        top_row.setSpacing(8)

        lbl = QLabel("🎵 YouTube Audio:")
        lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #eef1f6;")
        top_row.addWidget(lbl)

        self._url_edit = QLineEdit()
        self._url_edit.setPlaceholderText("Tempel link YouTube (audio-only, tanpa thumbnail/video)...")
        self._url_edit.setClearButtonEnabled(True)
        self._url_edit.textChanged.connect(self._on_url_text_changed)
        self._url_edit.returnPressed.connect(self._on_play_clicked)
        top_row.addWidget(self._url_edit, 1)

        start_lbl = QLabel("Mulai:")
        start_lbl.setStyleSheet("color: #9aa5ba; font-size: 12px;")
        top_row.addWidget(start_lbl)

        self._start_edit = QLineEdit()
        self._start_edit.setFixedWidth(68)
        self._start_edit.setPlaceholderText("0:00")
        self._start_edit.setToolTip("Mulai dari detik/menit manapun (contoh: 30, 1:15, 1m30s)")
        self._start_edit.textEdited.connect(self._on_start_text_edited)
        self._start_edit.returnPressed.connect(self._on_play_clicked)
        top_row.addWidget(self._start_edit)

        self._play_btn = QPushButton("▶ Putar")
        self._play_btn.setObjectName("PrimaryButton")
        self._play_btn.clicked.connect(self._on_play_clicked)
        top_row.addWidget(self._play_btn)

        self._status_pill = QLabel("Idle")
        self._status_pill.setObjectName("StatusPillNeutral")
        top_row.addWidget(self._status_pill)

        root.addLayout(top_row)

        # Row 2: Interactive Seek Bar + Live Time Display
        seek_row = QHBoxLayout()
        seek_row.setSpacing(8)

        self._seek_slider = _ClickableSeekSlider(Qt.Orientation.Horizontal)
        self._seek_slider.setRange(0, 0)
        self._seek_slider.setEnabled(False)
        self._seek_slider.setToolTip("Klik atau geser untuk melompat ke detik manapun")
        self._seek_slider.sliderPressed.connect(self._on_seek_pressed)
        self._seek_slider.sliderMoved.connect(self._on_seek_moved)
        self._seek_slider.seek_committed.connect(self._on_seek_committed)
        seek_row.addWidget(self._seek_slider, 1)

        self._time_lbl = QLabel("00:00 / 00:00")
        self._time_lbl.setStyleSheet("color: #c5cddb; font-size: 11px; font-weight: 600;")
        seek_row.addWidget(self._time_lbl)

        root.addLayout(seek_row)

        # Row 3: Simple text title + playback controls + volume
        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(6)

        self._title_lbl = QLabel("Siap memutar audio dari link YouTube (output mengikuti Soundboard / VoiceMeeter).")
        self._title_lbl.setStyleSheet("color: #9aa5ba; font-size: 12px;")
        self._title_lbl.setMinimumWidth(180)
        ctrl_row.addWidget(self._title_lbl, 1)

        self._pause_btn = QPushButton("⏸")
        self._pause_btn.setObjectName("SmallIconButton")
        self._pause_btn.setFixedSize(28, 24)
        self._pause_btn.setToolTip("Pause / Resume YouTube Audio")
        self._pause_btn.setEnabled(False)
        self._pause_btn.clicked.connect(self._on_pause_clicked)
        ctrl_row.addWidget(self._pause_btn)

        self._stop_btn = QPushButton("■")
        self._stop_btn.setObjectName("StopCardButton")
        self._stop_btn.setFixedSize(28, 24)
        self._stop_btn.setToolTip("Stop YouTube Audio")
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(self._on_stop_clicked)
        ctrl_row.addWidget(self._stop_btn)

        self._loop_btn = QPushButton("↻")
        self._loop_btn.setObjectName("LoopButton")
        self._loop_btn.setFixedSize(28, 24)
        self._loop_btn.setCheckable(True)
        self._loop_btn.setProperty("looping", False)
        self._loop_btn.setToolTip("Loop YouTube Audio")
        self._loop_btn.toggled.connect(self._on_loop_toggled)
        ctrl_row.addWidget(self._loop_btn)

        vol_lbl = QLabel("Vol:")
        vol_lbl.setStyleSheet("color: #8f9bb0; font-size: 11px;")
        ctrl_row.addWidget(vol_lbl)

        self._vol_slider = QSlider(Qt.Orientation.Horizontal)
        self._vol_slider.setRange(0, 150)
        self._vol_slider.setValue(85)
        self._vol_slider.setFixedWidth(95)
        self._vol_slider.setToolTip("Volume YouTube Audio (0% - 150%)")
        self._vol_slider.valueChanged.connect(self._on_volume_changed)
        ctrl_row.addWidget(self._vol_slider)

        self._vol_pct_lbl = QLabel("85%")
        self._vol_pct_lbl.setFixedWidth(34)
        self._vol_pct_lbl.setStyleSheet("color: #9aa5ba; font-size: 11px;")
        ctrl_row.addWidget(self._vol_pct_lbl)

        root.addLayout(ctrl_row)

    def stop_from_external(self) -> None:
        """Sync UI when global Stop All is pressed."""
        self._progress_timer.stop()
        if self._current_track is not None:
            self._set_pill("Stopped", "StatusPillNeutral")
            self._pause_btn.setEnabled(False)
            self._pause_btn.setText("⏸")
            self._stop_btn.setEnabled(False)
            self._stop_btn.setProperty("playing", False)
            self._stop_btn.style().unpolish(self._stop_btn)
            self._stop_btn.style().polish(self._stop_btn)

    def _on_url_text_changed(self, text: str) -> None:
        if not text.strip():
            self._user_edited_start = False
            return
        if not self._user_edited_start:
            url_start = extract_url_start_seconds(text)
            if url_start > 0.0:
                self._start_edit.setText(format_duration(url_start))

    def _on_start_text_edited(self, text: str) -> None:
        self._user_edited_start = bool(text.strip())

    def _on_play_clicked(self) -> None:
        url = self._url_edit.text().strip()
        if not is_valid_youtube_url(url):
            self._set_pill("Link Tidak Valid", "StatusPillWarn")
            self._title_lbl.setText("Masukkan link YouTube yang valid (contoh: https://youtu.be/...).")
            self._title_lbl.setStyleSheet("color: #f6c46d; font-size: 12px;")
            return

        start_text = self._start_edit.text().strip()
        try:
            start_sec = parse_time_to_seconds(start_text) if start_text else extract_url_start_seconds(url)
        except ValueError as exc:
            self._set_pill("Waktu Salah", "StatusPillWarn")
            self._title_lbl.setText(str(exc))
            self._title_lbl.setStyleSheet("color: #f6c46d; font-size: 12px;")
            return

        # Fast path: same URL already resolved -> seek / restart directly without re-fetching yt-dlp
        if self._current_track is not None and self._current_track.source_url == url:
            self._seek_to_seconds(start_sec)
            return

        self._request_token += 1
        token = self._request_token
        self._pending_start_sec = start_sec

        self._play_btn.setEnabled(False)
        self._set_pill("Memuat...", "StatusPillInfo")
        self._title_lbl.setText("Mengambil stream audio dari YouTube (tanpa video/thumbnail)...")
        self._title_lbl.setStyleSheet("color: #9ec0ff; font-size: 12px;")

        threading.Thread(
            target=self._resolve_worker,
            args=(token, url),
            name="YouTubeResolveWorker",
            daemon=True,
        ).start()

    def _resolve_worker(self, token: int, url: str) -> None:
        try:
            track = resolve_youtube_audio(url)
            if token == self._request_token:
                self._sig_resolved.emit(token, track)
        except Exception as exc:
            if token == self._request_token:
                self._sig_resolve_error.emit(token, str(exc))

    def _on_track_resolved(self, token: int, track: YouTubeAudioTrack) -> None:
        if token != self._request_token:
            return
        self._play_btn.setEnabled(True)
        self._current_track = track

        start_sec = self._pending_start_sec
        if track.is_live:
            start_sec = 0.0
        elif track.duration_sec > 0.0:
            start_sec = min(start_sec, max(0.0, track.duration_sec - 0.5))

        ok = self._audio.play_youtube_track(
            track,
            volume=self._vol_slider.value() / 100.0,
            loop=self._loop_btn.isChecked(),
            start_sec=start_sec,
        )
        if not ok:
            self._set_pill("Error Output", "StatusPillError")
            self._title_lbl.setText("Gagal memutar di perangkat output audio.")
            self._title_lbl.setStyleSheet("color: #ff99a0; font-size: 12px;")
            return

        self._apply_playing_ui(track, start_sec)

    def _apply_playing_ui(self, track: YouTubeAudioTrack, pos_sec: float) -> None:
        self._set_pill("● Playing", "StatusPillOk")
        info_suffix = f" ({track.channel})" if track.channel else ""
        self._title_lbl.setText(f"{track.title}{info_suffix}")
        self._title_lbl.setStyleSheet("color: #eef1f6; font-size: 12px; font-weight: 600;")

        if not track.is_live and track.duration_sec > 0.0:
            max_sec = max(1, int(track.duration_sec))
            self._seek_slider.blockSignals(True)
            self._seek_slider.setRange(0, max_sec)
            self._seek_slider.setValue(min(max_sec, int(pos_sec)))
            self._seek_slider.setEnabled(True)
            self._seek_slider.blockSignals(False)
        else:
            self._seek_slider.blockSignals(True)
            self._seek_slider.setRange(0, 0)
            self._seek_slider.setEnabled(False)
            self._seek_slider.blockSignals(False)

        total_str = "LIVE" if track.is_live else format_duration(track.duration_sec)
        self._time_lbl.setText(f"{format_duration(pos_sec)} / {total_str}")
        self._pause_btn.setEnabled(not track.is_live)
        self._pause_btn.setText("⏸")
        self._stop_btn.setEnabled(True)
        self._stop_btn.setProperty("playing", True)
        self._stop_btn.style().unpolish(self._stop_btn)
        self._stop_btn.style().polish(self._stop_btn)
        self._progress_timer.start()

    def _seek_to_seconds(self, target_sec: float) -> None:
        track = self._current_track
        if track is None or track.is_live:
            return
        t = max(0.0, float(target_sec))
        if track.duration_sec > 0.0:
            t = min(t, max(0.0, track.duration_sec - 0.5))

        if self._audio.seek_youtube(t):
            self._seek_slider.blockSignals(True)
            self._seek_slider.setValue(int(t))
            self._seek_slider.blockSignals(False)
            self._time_lbl.setText(f"{format_duration(t)} / {format_duration(track.duration_sec)}")
            if not self._progress_timer.isActive():
                self._progress_timer.start()
        else:
            # Restart stream directly from `t` if track had stopped/finished
            ok = self._audio.play_youtube_track(
                track,
                volume=self._vol_slider.value() / 100.0,
                loop=self._loop_btn.isChecked(),
                start_sec=t,
            )
            if ok:
                self._apply_playing_ui(track, t)

    def _on_seek_pressed(self) -> None:
        self._dragging_seek = True

    def _on_seek_moved(self, value: int) -> None:
        if self._current_track is not None and not self._current_track.is_live:
            self._time_lbl.setText(
                f"{format_duration(value)} / {format_duration(self._current_track.duration_sec)}"
            )

    def _on_seek_committed(self, value: int) -> None:
        self._dragging_seek = False
        self._seek_to_seconds(float(value))

    def _on_resolve_failed(self, token: int, error_msg: str) -> None:
        if token != self._request_token:
            return
        self._play_btn.setEnabled(True)
        self._set_pill("Gagal", "StatusPillError")
        self._title_lbl.setText(f"Gagal memuat audio: {error_msg}")
        self._title_lbl.setStyleSheet("color: #ff99a0; font-size: 12px;")

    def _on_pause_clicked(self) -> None:
        paused = self._audio.toggle_youtube_pause()
        if paused:
            self._pause_btn.setText("▶")
            self._set_pill("Paused", "StatusPillWarn")
        else:
            self._pause_btn.setText("⏸")
            self._set_pill("● Playing", "StatusPillOk")

    def _on_stop_clicked(self) -> None:
        self._request_token += 1
        self._play_btn.setEnabled(True)
        self._audio.stop_youtube()
        self._progress_timer.stop()
        self._set_pill("Stopped", "StatusPillNeutral")
        self._pause_btn.setEnabled(False)
        self._pause_btn.setText("⏸")
        self._stop_btn.setEnabled(False)
        self._stop_btn.setProperty("playing", False)
        self._stop_btn.style().unpolish(self._stop_btn)
        self._stop_btn.style().polish(self._stop_btn)

    def _on_loop_toggled(self, checked: bool) -> None:
        self._loop_btn.setProperty("looping", checked)
        self._loop_btn.style().unpolish(self._loop_btn)
        self._loop_btn.style().polish(self._loop_btn)
        self._audio.set_youtube_loop(checked)

    def _on_volume_changed(self, value: int) -> None:
        self._vol_pct_lbl.setText(f"{value}%")
        self._audio.set_youtube_volume(value / 100.0)

    def _poll_playback_progress(self) -> None:
        is_active, is_paused, played_sec = self._audio.get_youtube_status()
        if not is_active:
            self._progress_timer.stop()
            self._set_pill("Selesai", "StatusPillNeutral")
            self._pause_btn.setEnabled(False)
            self._pause_btn.setText("⏸")
            self._stop_btn.setEnabled(False)
            self._stop_btn.setProperty("playing", False)
            self._stop_btn.style().unpolish(self._stop_btn)
            self._stop_btn.style().polish(self._stop_btn)
            return

        if self._current_track is not None and not self._dragging_seek:
            total_str = (
                "LIVE"
                if self._current_track.is_live
                else format_duration(self._current_track.duration_sec)
            )
            self._time_lbl.setText(f"{format_duration(played_sec)} / {total_str}")
            if not self._current_track.is_live and self._current_track.duration_sec > 0.0:
                self._seek_slider.blockSignals(True)
                self._seek_slider.setValue(min(self._seek_slider.maximum(), int(played_sec)))
                self._seek_slider.blockSignals(False)
            if is_paused:
                self._set_pill("Paused", "StatusPillWarn")
            else:
                self._set_pill("● Playing", "StatusPillOk")

    def _set_pill(self, text: str, style_id: str) -> None:
        self._status_pill.setText(text)
        self._status_pill.setObjectName(style_id)
        self._status_pill.style().unpolish(self._status_pill)
        self._status_pill.style().polish(self._status_pill)
