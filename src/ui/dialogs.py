"""Dialogs for adding/editing sounds, capturing hotkeys, and managing categories."""

from __future__ import annotations

from pathlib import Path
import threading
from typing import Callable, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ..hotkey_manager import qt_key_event_to_hotkey
from ..models import CategoryItem, SoundItem
from ..youtube_audio import format_duration
from .waveform_trim import WaveformTrimWidget, extract_waveform_peaks


class HotkeyCaptureWidget(QWidget):
    """Lightweight hotkey recorder widget with clear button and conflict check callback."""

    hotkey_changed = Signal(str)

    def __init__(
        self,
        initial_hotkey: str = "",
        *,
        on_suspend_hotkeys: Optional[Callable[[bool], None]] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._hotkey = initial_hotkey
        self._recording = False
        self._on_suspend = on_suspend_hotkeys

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self._display = QLineEdit(self._hotkey)
        self._display.setReadOnly(True)
        self._display.setPlaceholderText("Tidak ada hotkey")
        layout.addWidget(self._display, 1)

        self._rec_btn = QPushButton("Rekam Hotkey")
        self._rec_btn.setCheckable(True)
        self._rec_btn.toggled.connect(self._toggle_recording)
        layout.addWidget(self._rec_btn)

        self._clear_btn = QPushButton("Hapus")
        self._clear_btn.clicked.connect(self.clear_hotkey)
        layout.addWidget(self._clear_btn)

    @property
    def hotkey(self) -> str:
        return self._hotkey

    def set_hotkey(self, combo: str) -> None:
        self._hotkey = combo
        self._display.setText(combo)
        self.hotkey_changed.emit(combo)

    def clear_hotkey(self) -> None:
        self._stop_recording()
        self.set_hotkey("")

    def _toggle_recording(self, checked: bool) -> None:
        if checked:
            self._recording = True
            self._rec_btn.setText("Tekan Tombol...")
            self._display.setPlaceholderText("Tekan F1-F12 / Ctrl+Tombol (Esc batal)")
            self._display.setText("")
            if self._on_suspend:
                self._on_suspend(True)
            self.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
            self.grabKeyboard()
        else:
            self._stop_recording()

    def _stop_recording(self) -> None:
        if not self._recording:
            return
        self._recording = False
        try:
            self.releaseKeyboard()
        except Exception:
            pass
        self._rec_btn.blockSignals(True)
        self._rec_btn.setChecked(False)
        self._rec_btn.setText("Rekam Hotkey")
        self._rec_btn.blockSignals(False)
        self._display.setText(self._hotkey)
        self._display.setPlaceholderText("Tidak ada hotkey")
        if self._on_suspend:
            self._on_suspend(False)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not self._recording:
            super().keyPressEvent(event)
            return

        if event.key() == Qt.Key.Key_Escape and event.modifiers() == Qt.KeyboardModifier.NoModifier:
            self._stop_recording()
            event.accept()
            return

        combo = qt_key_event_to_hotkey(
            int(event.key()),
            event.modifiers(),
            int(event.nativeVirtualKey()),
        )
        if combo:
            self._hotkey = combo
            self._stop_recording()
            self.hotkey_changed.emit(combo)
        event.accept()

    def closeEvent(self, event) -> None:
        self._stop_recording()
        super().closeEvent(event)


class SoundEditorDialog(QDialog):
    """Discord-style 'Upload a Sound' / 'Edit Sound' modal with interactive waveform trimmer."""

    _sig_waveform_loaded = Signal(int, object, float)  # (token, peaks, duration)

    TRIM_PRESETS: tuple[tuple[str, Optional[float]], ...] = (
        ("Penuh", None),
        ("1 dtk", 1.0),
        ("3 dtk", 3.0),
        ("15 dtk", 15.0),
        ("30 dtk", 30.0),
        ("1 mnt", 60.0),
    )

    def __init__(
        self,
        categories: list[CategoryItem],
        *,
        existing: Optional[SoundItem] = None,
        initial_file_path: str = "",
        default_category_id: Optional[str] = None,
        conflict_checker: Optional[Callable[[str, Optional[str]], Optional[str]]] = None,
        on_suspend_hotkeys: Optional[Callable[[bool], None]] = None,
        on_preview_clip: Optional[Callable[[str, float, Optional[float], float], None]] = None,
        on_stop_preview: Optional[Callable[[], None]] = None,
        on_get_preview_pos: Optional[Callable[[], tuple[bool, float]]] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._existing = existing
        self._categories = categories
        self._conflict_checker = conflict_checker
        self._on_suspend = on_suspend_hotkeys
        self._on_preview_clip = on_preview_clip
        self._on_stop_preview = on_stop_preview
        self._on_get_preview_pos = on_get_preview_pos

        self._wave_token = 0
        self._total_duration: float = 0.0
        self._is_previewing = False
        self._preset_buttons: list[tuple[Optional[float], QPushButton]] = []

        self._sig_waveform_loaded.connect(self._on_waveform_ready)
        self._preview_timer = QTimer(self)
        self._preview_timer.setInterval(50)
        self._preview_timer.timeout.connect(self._poll_preview_playhead)

        is_add = existing is None
        self.setWindowTitle("Upload a Sound" if is_add else "Edit Sound")
        self.setMinimumWidth(500)
        self.setStyleSheet(
            "QDialog { background-color: #1e2028; color: #f2f3f5; }"
            "QLabel#ModalTitle { font-size: 18px; font-weight: 700; color: #ffffff; }"
            "QLabel#FieldLabel { font-size: 12px; font-weight: 700; color: #dbdee1; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        # Modal Header
        hdr = QLabel("Upload a Sound" if is_add else "Edit Sound")
        hdr.setObjectName("ModalTitle")
        root.addWidget(hdr)

        # --- Section 1: Preview + Waveform Trimmer ---
        lbl_prev = QLabel("Preview")
        lbl_prev.setObjectName("FieldLabel")
        root.addWidget(lbl_prev)

        prev_box = QFrame()
        prev_box.setStyleSheet(
            "QFrame { background-color: #14161d; border: 1px solid #2b2f3c; border-radius: 8px; }"
        )
        prev_lay = QHBoxLayout(prev_box)
        prev_lay.setContentsMargins(10, 8, 10, 8)
        prev_lay.setSpacing(10)

        left_ctrl = QVBoxLayout()
        left_ctrl.setContentsMargins(2, 2, 2, 0)
        left_ctrl.setSpacing(4)
        left_ctrl.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._prev_btn = QPushButton("▶")
        self._prev_btn.setFixedSize(36, 36)
        self._prev_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._prev_btn.setEnabled(False)
        self._prev_btn.setToolTip("Putar / Stop preview potongan audio")
        self._prev_btn.setStyleSheet(
            "QPushButton { background-color: #2b2e3b; border: none; border-radius: 18px; "
            "color: #f2f3f5; font-size: 13px; padding: 0; }"
            "QPushButton:hover { background-color: #3b4052; }"
            "QPushButton:disabled { background-color: #20222b; color: #5c606d; }"
        )
        self._prev_btn.clicked.connect(self._toggle_preview)
        left_ctrl.addWidget(self._prev_btn, 0, Qt.AlignmentFlag.AlignHCenter)

        self._dur_badge = QLabel("0.00s")
        self._dur_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._dur_badge.setStyleSheet(
            "color: #f0b232; font-size: 11px; font-weight: 700; border: none; background: transparent;"
        )
        left_ctrl.addWidget(self._dur_badge)
        prev_lay.addLayout(left_ctrl)

        self._waveform = WaveformTrimWidget()
        self._waveform.range_changed.connect(self._on_waveform_range_changed)
        prev_lay.addWidget(self._waveform, 1)
        root.addWidget(prev_box)

        # Quick Duration Presets + Range Readout (visible when adding/trimming)
        self._preset_bar = QWidget()
        p_lay = QHBoxLayout(self._preset_bar)
        p_lay.setContentsMargins(0, 0, 0, 0)
        p_lay.setSpacing(5)
        for label, secs in self.TRIM_PRESETS:
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setChecked(secs is None)
            btn.setFixedHeight(24)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, val=secs: self._apply_duration_preset(val))
            p_lay.addWidget(btn)
            self._preset_buttons.append((secs, btn))
        p_lay.addStretch()

        self._range_lbl = QLabel("")
        self._range_lbl.setStyleSheet("color: #949ba4; font-size: 11px;")
        p_lay.addWidget(self._range_lbl)
        self._preset_bar.setVisible(False)
        root.addWidget(self._preset_bar)

        # --- Section 2: File * (embedded Browse button) ---
        lbl_file = QLabel('File <span style="color:#f23f42;">*</span>')
        lbl_file.setObjectName("FieldLabel")
        root.addWidget(lbl_file)

        file_box = QFrame()
        file_box.setFixedHeight(38)
        file_box.setStyleSheet(
            "QFrame { background-color: #14161d; border: 1px solid #2b2f3c; border-radius: 6px; }"
        )
        file_lay = QHBoxLayout(file_box)
        file_lay.setContentsMargins(10, 4, 6, 4)
        file_lay.setSpacing(8)

        up_ico = QLabel("↑")
        up_ico.setStyleSheet("color: #949ba4; font-size: 14px; font-weight: 700; border: none; background: transparent;")
        file_lay.addWidget(up_ico)

        self._file_edit = QLineEdit(existing.file_path if existing else initial_file_path)
        self._file_edit.setReadOnly(True)
        self._file_edit.setPlaceholderText("Pilih file audio (.mp3, .wav, .ogg)")
        self._file_edit.setStyleSheet(
            "QLineEdit { background: transparent; border: none; padding: 0; color: #dbdee1; font-size: 13px; }"
        )
        file_lay.addWidget(self._file_edit, 1)

        if is_add:
            browse_btn = QPushButton("Browse")
            browse_btn.setFixedHeight(26)
            browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            browse_btn.setStyleSheet(
                "QPushButton { background-color: #2b2e3b; border: none; border-radius: 4px; "
                "padding: 0 12px; color: #f2f3f5; font-size: 12px; font-weight: 600; }"
                "QPushButton:hover { background-color: #3a3f50; }"
            )
            browse_btn.clicked.connect(self._browse_file)
            file_lay.addWidget(browse_btn)
        root.addWidget(file_box)

        # --- Section 3: Sound Name * ---
        lbl_name = QLabel('Sound Name <span style="color:#f23f42;">*</span>')
        lbl_name.setObjectName("FieldLabel")
        root.addWidget(lbl_name)

        initial_name = (
            existing.name
            if existing
            else (Path(initial_file_path).stem.replace("_", " ").strip() if initial_file_path else "")
        )
        self._name_edit = QLineEdit(initial_name)
        self._name_edit.setFixedHeight(36)
        self._name_edit.setPlaceholderText("Sound Name")
        self._name_edit.setStyleSheet(
            "QLineEdit { background-color: #14161d; border: 1px solid #2b2f3c; border-radius: 6px; padding: 0 10px; color: #f2f3f5; }"
            "QLineEdit:focus { border: 1px solid #5865f2; }"
        )
        self._name_edit.textChanged.connect(self._update_submit_state)
        root.addWidget(self._name_edit)

        # --- Section 4: Two-Column Row (Category | Global Hotkey) ---
        row_cat_hk = QHBoxLayout()
        row_cat_hk.setSpacing(10)

        col_cat = QVBoxLayout()
        col_cat.setSpacing(5)
        lbl_cat = QLabel("Category")
        lbl_cat.setObjectName("FieldLabel")
        col_cat.addWidget(lbl_cat)

        self._cat_combo = QComboBox()
        self._cat_combo.setFixedHeight(34)
        for cat in categories:
            self._cat_combo.addItem(cat.name, cat.id)
        target_cat = existing.category_id if existing else default_category_id
        if target_cat:
            idx = self._cat_combo.findData(target_cat)
            if idx >= 0:
                self._cat_combo.setCurrentIndex(idx)
        col_cat.addWidget(self._cat_combo)
        row_cat_hk.addLayout(col_cat, 1)

        col_hk = QVBoxLayout()
        col_hk.setSpacing(5)
        lbl_hk = QLabel("Global Hotkey")
        lbl_hk.setObjectName("FieldLabel")
        col_hk.addWidget(lbl_hk)

        self._hotkey_widget = HotkeyCaptureWidget(
            existing.hotkey if existing else "",
            on_suspend_hotkeys=on_suspend_hotkeys,
        )
        self._hotkey_widget.hotkey_changed.connect(self._check_conflict_label)
        col_hk.addWidget(self._hotkey_widget)
        row_cat_hk.addLayout(col_hk, 2)
        root.addLayout(row_cat_hk)

        self._conflict_lbl = QLabel("")
        self._conflict_lbl.setStyleSheet("color: #f0b232; font-size: 11px;")
        self._conflict_lbl.setVisible(False)
        root.addWidget(self._conflict_lbl)

        # --- Section 5: Sound Volume (Discord Blurple Slider) ---
        vol_hdr = QHBoxLayout()
        lbl_vol = QLabel("Sound Volume")
        lbl_vol.setObjectName("FieldLabel")
        vol_hdr.addWidget(lbl_vol)
        vol_hdr.addStretch()

        init_vol = int(round((existing.volume if existing else 1.0) * 100))
        self._vol_lbl = QLabel(f"{init_vol}%")
        self._vol_lbl.setStyleSheet("color: #949ba4; font-size: 12px; font-weight: 600;")
        vol_hdr.addWidget(self._vol_lbl)
        root.addLayout(vol_hdr)

        self._vol_slider = QSlider(Qt.Orientation.Horizontal)
        self._vol_slider.setRange(0, 150)
        self._vol_slider.setValue(init_vol)
        self._vol_slider.setStyleSheet(
            "QSlider::groove:horizontal { height: 6px; background: #2e3240; border-radius: 3px; }"
            "QSlider::sub-page:horizontal { background: #5865f2; border-radius: 3px; }"
            "QSlider::handle:horizontal { background: #ffffff; border: none; width: 16px; height: 16px; margin: -5px 0; border-radius: 8px; }"
        )
        self._vol_slider.valueChanged.connect(lambda v: self._vol_lbl.setText(f"{v}%"))
        root.addWidget(self._vol_slider)

        self._loop_check = QCheckBox("Putar berulang (Loop)")
        self._loop_check.setChecked(existing.loop if existing else False)
        self._loop_check.setStyleSheet("color: #b5bac1; font-size: 12px;")
        root.addWidget(self._loop_check)

        # --- Section 6: Equal-Width Discord Action Buttons ---
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self._cancel_btn = QPushButton("Never mind" if is_add else "Batal")
        self._cancel_btn.setFixedHeight(40)
        self._cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cancel_btn.setStyleSheet(
            "QPushButton { background-color: #2f3340; border: none; border-radius: 6px; "
            "color: #f2f3f5; font-size: 13px; font-weight: 600; }"
            "QPushButton:hover { background-color: #3c4152; }"
        )
        self._cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(self._cancel_btn, 1)

        self._submit_btn = QPushButton("Upload" if is_add else "Simpan")
        self._submit_btn.setFixedHeight(40)
        self._submit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._submit_btn.setStyleSheet(
            "QPushButton { background-color: #5865f2; border: none; border-radius: 6px; "
            "color: #ffffff; font-size: 13px; font-weight: 600; }"
            "QPushButton:hover { background-color: #4752c4; }"
            "QPushButton:disabled { background-color: #363c68; color: #8c93c9; }"
        )
        self._submit_btn.clicked.connect(self._on_accept)
        btn_row.addWidget(self._submit_btn, 1)
        root.addLayout(btn_row)

        self._update_submit_state()
        if initial_file_path:
            self._load_file_waveform(initial_file_path)

    # --- Waveform Loading & Trim Sync ---

    def _load_file_waveform(self, path_str: str) -> None:
        self._stop_preview()
        self._wave_token += 1
        token = self._wave_token
        self._prev_btn.setEnabled(False)
        self._dur_badge.setText("...")

        def _worker() -> None:
            try:
                peaks, dur = extract_waveform_peaks(path_str, num_bars=96)
            except Exception:
                peaks, dur = [], 0.0
            self._sig_waveform_loaded.emit(token, peaks, dur)

        threading.Thread(target=_worker, name="WaveformPeaksWorker", daemon=True).start()

    def _on_waveform_ready(self, token: int, peaks: list[float], duration: float) -> None:
        if token != self._wave_token:
            return
        self._total_duration = duration
        if not peaks or duration <= 0.05:
            self._waveform.clear_waveform()
            self._preset_bar.setVisible(False)
            self._prev_btn.setEnabled(False)
            self._dur_badge.setText("0.00s")
            return

        trim_enabled = self._existing is None
        self._waveform.set_waveform(peaks, duration, trim_enabled=trim_enabled)
        self._prev_btn.setEnabled(True)
        self._dur_badge.setText(f"{duration:.2f}s")

        if trim_enabled:
            self._preset_bar.setVisible(True)
            for secs, btn in self._preset_buttons:
                btn.setEnabled(True if secs is None else (secs <= duration + 0.05))
            self._set_active_preset_button(None)
            self._update_range_readout(0.0, duration)
        else:
            self._preset_bar.setVisible(False)

    def _set_active_preset_button(self, active_secs: Optional[float]) -> None:
        for secs, btn in self._preset_buttons:
            is_match = (secs is None and active_secs is None) or (
                secs is not None and active_secs is not None and abs(secs - active_secs) < 0.05
            )
            btn.blockSignals(True)
            btn.setChecked(is_match)
            btn.setStyleSheet(
                "QPushButton { background-color: #5865f2; border: none; border-radius: 4px; "
                "padding: 0 9px; color: #ffffff; font-size: 11px; font-weight: 600; }"
                if is_match
                else "QPushButton { background-color: #262934; border: 1px solid #323645; border-radius: 4px; "
                "padding: 0 9px; color: #b5bac1; font-size: 11px; }"
                "QPushButton:hover { background-color: #323645; color: #ffffff; }"
                "QPushButton:disabled { background-color: #1a1c23; border-color: #242733; color: #4e525f; }"
            )
            btn.blockSignals(False)

    def _apply_duration_preset(self, duration_secs: Optional[float]) -> None:
        if self._total_duration <= 0.1:
            return
        self._stop_preview()
        if duration_secs is None:
            start = 0.0
            end = self._total_duration
        else:
            dur = min(float(duration_secs), self._total_duration)
            start = self._waveform.start_sec
            if start + dur > self._total_duration:
                start = max(0.0, self._total_duration - dur)
            end = start + dur

        self._waveform.set_range(start, end, emit=False)
        self._set_active_preset_button(duration_secs)
        self._update_range_readout(start, end)

    def _on_waveform_range_changed(self, start_sec: float, end_sec: float) -> None:
        if self._is_previewing:
            self._stop_preview()
        dur = max(0.0, end_sec - start_sec)
        matched: Optional[float] = None
        is_full = start_sec <= 0.05 and end_sec >= (self._total_duration - 0.05)
        if not is_full:
            for secs, _ in self._preset_buttons:
                if secs is not None and abs(dur - secs) < 0.08:
                    matched = secs
                    break
            if matched is None:
                matched = -1.0  # Custom dragged span
        self._set_active_preset_button(matched)
        self._update_range_readout(start_sec, end_sec)

    def _update_range_readout(self, start_sec: float, end_sec: float) -> None:
        dur = max(0.0, end_sec - start_sec)
        self._dur_badge.setText(f"{dur:.2f}s")
        self._range_lbl.setText(f"{format_duration(start_sec)} – {format_duration(end_sec)}")

    # --- Preview Playback & Live Playhead ---

    def _toggle_preview(self) -> None:
        if self._is_previewing:
            self._stop_preview()
            return
        if not self._on_preview_clip:
            return
        path = self._file_edit.text().strip()
        if not path:
            return

        if self._existing is None and self._total_duration > 0.1:
            start = self._waveform.start_sec
            dur = self._waveform.clip_duration
            is_full = start <= 0.05 and dur >= (self._total_duration - 0.05)
            p_start = 0.0 if is_full else start
            p_dur = None if is_full else dur
        else:
            p_start = 0.0
            p_dur = None

        self._on_preview_clip(path, p_start, p_dur, self._vol_slider.value() / 100.0)
        self._is_previewing = True
        self._prev_btn.setText("■")
        self._waveform.set_playhead(p_start)
        if self._on_get_preview_pos is not None:
            self._preview_timer.start()

    def _stop_preview(self) -> None:
        self._preview_timer.stop()
        if self._is_previewing and self._on_stop_preview:
            try:
                self._on_stop_preview()
            except Exception:
                pass
        self._is_previewing = False
        self._prev_btn.setText("▶")
        self._waveform.set_playhead(None)

    def _poll_preview_playhead(self) -> None:
        if not self._on_get_preview_pos:
            return
        playing, pos_sec = self._on_get_preview_pos()
        if not playing:
            self._preview_timer.stop()
            self._is_previewing = False
            self._prev_btn.setText("▶")
            self._waveform.set_playhead(None)
            return
        self._waveform.set_playhead(pos_sec)

    # --- Form Events & Validation ---

    def _browse_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Pilih File Audio",
            "",
            "Audio Files (*.mp3 *.wav *.ogg);;MP3 Files (*.mp3);;WAV Files (*.wav);;OGG Files (*.ogg)",
        )
        if path:
            self._file_edit.setText(path)
            if not self._name_edit.text().strip():
                self._name_edit.setText(Path(path).stem.replace("_", " ").strip())
            self._update_submit_state()
            self._load_file_waveform(path)

    def _update_submit_state(self) -> None:
        has_file = True if self._existing is not None else bool(self._file_edit.text().strip())
        has_name = bool(self._name_edit.text().strip())
        self._submit_btn.setEnabled(has_file and has_name)

    def _check_conflict_label(self, combo: str) -> None:
        if not combo or not self._conflict_checker:
            self._conflict_lbl.setVisible(False)
            return
        exclude_id = self._existing.id if self._existing else None
        owner = self._conflict_checker(combo, exclude_id)
        if owner:
            self._conflict_lbl.setText(f"⚠ Konflik: '{combo}' sudah digunakan oleh '{owner}'.")
            self._conflict_lbl.setVisible(True)
        else:
            self._conflict_lbl.setVisible(False)

    def _on_accept(self) -> None:
        if self._existing is None and not self._file_edit.text().strip():
            QMessageBox.warning(self, "File Belum Dipilih", "Silakan pilih file audio (MP3, WAV, atau OGG).")
            return
        if not self._name_edit.text().strip():
            QMessageBox.warning(self, "Nama Kosong", "Nama suara tidak boleh kosong.")
            return

        hk = self._hotkey_widget.hotkey
        if hk and self._conflict_checker:
            exclude_id = self._existing.id if self._existing else None
            owner = self._conflict_checker(hk, exclude_id)
            if owner:
                QMessageBox.warning(
                    self,
                    "Konflik Hotkey",
                    f"Hotkey '{hk}' sudah digunakan oleh '{owner}'.\n"
                    "Pilih kombinasi tombol lain agar tidak bentrok.",
                )
                return

        self.accept()

    def get_result(self) -> dict:
        start_sec = 0.0
        duration_sec: Optional[float] = None
        if self._existing is None and self._total_duration > 0.1:
            start_val = self._waveform.start_sec
            dur_val = self._waveform.clip_duration
            is_full = start_val <= 0.05 and dur_val >= (self._total_duration - 0.05)
            if not is_full:
                start_sec = round(start_val, 3)
                duration_sec = round(max(0.15, dur_val), 3)

        return {
            "file_path": self._file_edit.text().strip(),
            "name": self._name_edit.text().strip(),
            "category_id": str(self._cat_combo.currentData()),
            "hotkey": self._hotkey_widget.hotkey,
            "volume": self._vol_slider.value() / 100.0,
            "loop": self._loop_check.isChecked(),
            "start_sec": start_sec,
            "duration_sec": duration_sec,
        }

    def done(self, result: int) -> None:
        self._stop_preview()
        self._hotkey_widget._stop_recording()
        super().done(result)


class AddCategoryDialog(QDialog):
    """Simple dialog to create a new soundboard category with custom color."""

    PRESET_COLORS = [
        "#ff6b6b", "#f7b731", "#4ecdc4", "#a55eea",
        "#45aaf2", "#26de81", "#fd9644", "#fc5c65",
    ]

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Tambah Kategori Baru")
        self.setMinimumWidth(340)
        self._color = self.PRESET_COLORS[0]

        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)

        self._name_edit = QLineEdit()
        self._name_edit.setPlaceholderText("Contoh: Anime, Horror, Discord...")
        form.addRow("Nama Kategori:", self._name_edit)

        color_row = QHBoxLayout()
        self._color_preview = QLabel("  ")
        self._color_preview.setFixedSize(28, 24)
        self._update_preview()
        color_row.addWidget(self._color_preview)

        pick_btn = QPushButton("Pilih Warna...")
        pick_btn.clicked.connect(self._pick_color)
        color_row.addWidget(pick_btn)
        color_row.addStretch()
        form.addRow("Warna:", color_row)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setObjectName("PrimaryButton")
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Tambah")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Batal")
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _update_preview(self) -> None:
        self._color_preview.setStyleSheet(
            f"background-color: {self._color}; border-radius: 5px; border: 1px solid #444;"
        )

    def _pick_color(self) -> None:
        chosen = QColorDialog.getColor(parent=self, title="Pilih Warna Kategori")
        if chosen.isValid():
            self._color = chosen.name()
            self._update_preview()

    def _validate_and_accept(self) -> None:
        if not self._name_edit.text().strip():
            QMessageBox.warning(self, "Nama Kosong", "Masukkan nama kategori.")
            return
        self.accept()

    def get_result(self) -> tuple[str, str]:
        return self._name_edit.text().strip(), self._color


class SingleHotkeyDialog(QDialog):
    """Focused dialog to record or change a single hotkey from the Hotkeys page."""

    def __init__(
        self,
        title: str,
        current_hotkey: str,
        *,
        conflict_checker: Optional[Callable[[str], Optional[str]]] = None,
        on_suspend_hotkeys: Optional[Callable[[bool], None]] = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Atur Hotkey - {title}")
        self.setMinimumWidth(400)
        self._conflict_checker = conflict_checker

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        info = QLabel(
            f"Atur hotkey global untuk <b>{title}</b>.<br>"
            "Contoh: <code>F1</code>, <code>F2</code>, <code>Ctrl+1</code>, <code>Alt+Numpad1</code>."
        )
        info.setWordWrap(True)
        layout.addWidget(info)

        self._capture = HotkeyCaptureWidget(
            current_hotkey,
            on_suspend_hotkeys=on_suspend_hotkeys,
        )
        self._capture.hotkey_changed.connect(self._update_conflict)
        layout.addWidget(self._capture)

        self._conflict_lbl = QLabel("")
        self._conflict_lbl.setStyleSheet("color: #f6c46d; font-size: 11px;")
        self._conflict_lbl.setVisible(False)
        layout.addWidget(self._conflict_lbl)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setObjectName("PrimaryButton")
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Simpan")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Batal")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _update_conflict(self, combo: str) -> None:
        if combo and self._conflict_checker:
            owner = self._conflict_checker(combo)
            if owner:
                self._conflict_lbl.setText(f"⚠ Konflik: '{combo}' sudah dipakai oleh '{owner}'.")
                self._conflict_lbl.setVisible(True)
                return
        self._conflict_lbl.setVisible(False)

    def _on_accept(self) -> None:
        hk = self._capture.hotkey
        if hk and self._conflict_checker:
            owner = self._conflict_checker(hk)
            if owner:
                QMessageBox.warning(
                    self,
                    "Konflik Hotkey",
                    f"Hotkey '{hk}' sudah digunakan oleh '{owner}'. Pilih tombol lain.",
                )
                return
        self.accept()

    @property
    def selected_hotkey(self) -> str:
        return self._capture.hotkey

    def done(self, result: int) -> None:
        self._capture._stop_recording()
        super().done(result)
