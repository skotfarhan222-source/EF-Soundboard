"""Dedicated Settings page for EF-soundboard."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..audio_devices import AudioDeviceInfo
from ..config_manager import ConfigManager
from ..startup_manager import is_start_with_windows_enabled, set_start_with_windows
from ..voicemeeter_connector import ConnectionState, discover_voicemeeter_executable


class SettingsView(QWidget):
    """Settings page: Auto Connect VoiceMeeter, Minimize to Tray, Start with Windows, Output Device, VoiceMeeter EXE path."""

    auto_connect_changed = Signal(bool)
    minimize_to_tray_changed = Signal(bool)
    start_with_windows_changed = Signal(bool)
    output_device_selected = Signal(object)  # AudioDeviceInfo
    voicemeeter_exe_path_changed = Signal(str)
    connect_requested = Signal()
    reconnect_requested = Signal()
    disconnect_requested = Signal()
    refresh_devices_requested = Signal()

    def __init__(self, config_manager: ConfigManager, parent=None) -> None:
        super().__init__(parent)
        self._cfg_mgr = config_manager
        self._output_devices: list[AudioDeviceInfo] = []
        self._build_ui()
        self.sync_from_config()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)

        container = QWidget()
        container.setObjectName("DarkScrollContent")
        root = QVBoxLayout(container)
        root.setContentsMargins(18, 16, 18, 18)
        root.setSpacing(14)
        scroll.setWidget(container)

        title = QLabel("Pengaturan Aplikasi (Settings)")
        title.setStyleSheet("font-size: 18px; font-weight: 700;")
        root.addWidget(title)

        sub = QLabel(
            "Semua pengaturan disimpan otomatis ke data/config.json dan tidak pernah mengubah perangkat audio default Windows."
        )
        sub.setWordWrap(True)
        sub.setStyleSheet("color: #9aa5ba; font-size: 12px;")
        root.addWidget(sub)

        # --- Card 1: General & System Tray & Windows Startup ---
        gen_card = QFrame()
        gen_card.setObjectName("PanelCard")
        gen_lay = QVBoxLayout(gen_card)
        gen_lay.setContentsMargins(14, 12, 14, 12)
        gen_lay.setSpacing(10)

        gen_hdr = QLabel("Umum & System Tray")
        gen_hdr.setStyleSheet("font-size: 14px; font-weight: 700;")
        gen_lay.addWidget(gen_hdr)

        self._auto_connect_cb = QCheckBox(
            "Auto Connect VoiceMeeter on Startup (otomatis mendeteksi dan menjalankan VoiceMeeter Banana saat dibuka)"
        )
        self._auto_connect_cb.toggled.connect(self._on_auto_connect_toggled)
        gen_lay.addWidget(self._auto_connect_cb)

        self._tray_cb = QCheckBox(
            "Minimize to Tray (tombol Minimize '_' dan Close 'X' menyembunyikan aplikasi ke System Tray)"
        )
        self._tray_cb.toggled.connect(self._on_tray_toggled)
        gen_lay.addWidget(self._tray_cb)

        self._startup_cb = QCheckBox(
            "Start with Windows (jalankan otomatis di background saat Windows menyala — opsional)"
        )
        self._startup_cb.toggled.connect(self._on_startup_toggled)
        gen_lay.addWidget(self._startup_cb)

        root.addWidget(gen_card)

        # --- Card 2: Audio Output Device ---
        aud_card = QFrame()
        aud_card.setObjectName("PanelCard")
        aud_lay = QVBoxLayout(aud_card)
        aud_lay.setContentsMargins(14, 12, 14, 12)
        aud_lay.setSpacing(10)

        aud_hdr = QLabel("Perangkat Output Audio")
        aud_hdr.setStyleSheet("font-size: 14px; font-weight: 700;")
        aud_lay.addWidget(aud_hdr)

        out_row = QHBoxLayout()
        out_row.setSpacing(8)
        self._output_combo = QComboBox()
        self._output_combo.currentIndexChanged.connect(self._on_output_changed)
        out_row.addWidget(self._output_combo, 1)

        btn_ref = QPushButton("↻ Refresh Perangkat")
        btn_ref.clicked.connect(self.refresh_devices_requested.emit)
        out_row.addWidget(btn_ref)
        aud_lay.addLayout(out_row)

        aud_note = QLabel(
            "Pilih Voicemeeter Input untuk routing ke Discord/game, atau pilih headset/speaker biasa jika VoiceMeeter tidak digunakan."
        )
        aud_note.setWordWrap(True)
        aud_note.setStyleSheet("color: #8f9bb0; font-size: 12px;")
        aud_lay.addWidget(aud_note)

        root.addWidget(aud_card)

        # --- Card 3: VoiceMeeter Auto-Connect & Executable Path ---
        vm_card = QFrame()
        vm_card.setObjectName("PanelCard")
        vm_lay = QVBoxLayout(vm_card)
        vm_lay.setContentsMargins(14, 12, 14, 12)
        vm_lay.setSpacing(10)

        vm_hdr_row = QHBoxLayout()
        vm_hdr = QLabel("Koneksi VoiceMeeter Banana")
        vm_hdr.setStyleSheet("font-size: 14px; font-weight: 700;")
        vm_hdr_row.addWidget(vm_hdr)
        vm_hdr_row.addStretch()

        self._conn_pill = QLabel("● Disconnected")
        self._conn_pill.setObjectName("StatusPillError")
        vm_hdr_row.addWidget(self._conn_pill)
        vm_lay.addLayout(vm_hdr_row)

        self._conn_detail_lbl = QLabel("Belum terhubung ke VoiceMeeter.")
        self._conn_detail_lbl.setWordWrap(True)
        self._conn_detail_lbl.setStyleSheet("color: #9aa5ba; font-size: 12px;")
        vm_lay.addWidget(self._conn_detail_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self._btn_connect = QPushButton("Connect")
        self._btn_connect.setObjectName("PrimaryButton")
        self._btn_connect.clicked.connect(self.connect_requested.emit)
        self._btn_reconnect = QPushButton("Reconnect")
        self._btn_reconnect.clicked.connect(self.reconnect_requested.emit)
        self._btn_disconnect = QPushButton("Disconnect")
        self._btn_disconnect.clicked.connect(self.disconnect_requested.emit)
        btn_row.addWidget(self._btn_connect)
        btn_row.addWidget(self._btn_reconnect)
        btn_row.addWidget(self._btn_disconnect)
        btn_row.addStretch()
        vm_lay.addLayout(btn_row)

        # Manual VoiceMeeter executable path selector
        form = QFormLayout()
        form.setSpacing(8)
        exe_row = QHBoxLayout()
        exe_row.setSpacing(6)
        self._exe_edit = QLineEdit()
        self._exe_edit.setReadOnly(True)
        self._exe_edit.setPlaceholderText("Deteksi otomatis (Registry / Program Files / PATH)")
        exe_row.addWidget(self._exe_edit, 1)

        btn_browse = QPushButton("Pilih Executable...")
        btn_browse.clicked.connect(self._browse_voicemeeter_exe)
        exe_row.addWidget(btn_browse)

        btn_auto = QPushButton("Auto")
        btn_auto.setToolTip("Reset ke deteksi otomatis lokasi VoiceMeeter Banana")
        btn_auto.clicked.connect(self._reset_auto_exe)
        exe_row.addWidget(btn_auto)

        form.addRow("Lokasi VoiceMeeter EXE:", exe_row)
        vm_lay.addLayout(form)

        self._detected_exe_lbl = QLabel("")
        self._detected_exe_lbl.setWordWrap(True)
        self._detected_exe_lbl.setStyleSheet("color: #7d879b; font-size: 11px;")
        vm_lay.addWidget(self._detected_exe_lbl)

        root.addWidget(vm_card)
        root.addStretch()

    def sync_from_config(self) -> None:
        cfg = self._cfg_mgr.config
        self._auto_connect_cb.blockSignals(True)
        self._auto_connect_cb.setChecked(cfg.auto_connect_voicemeeter)
        self._auto_connect_cb.blockSignals(False)

        self._tray_cb.blockSignals(True)
        self._tray_cb.setChecked(cfg.minimize_to_tray)
        self._tray_cb.blockSignals(False)

        # Sync Start with Windows state with actual HKCU Run registry key
        reg_enabled = is_start_with_windows_enabled()
        if cfg.start_with_windows != reg_enabled:
            cfg.start_with_windows = reg_enabled
            self._cfg_mgr.save()
        self._startup_cb.blockSignals(True)
        self._startup_cb.setChecked(reg_enabled)
        self._startup_cb.blockSignals(False)

        self._exe_edit.setText(cfg.voicemeeter_exe_path)
        self._refresh_detected_exe_label()

    def update_output_devices(
        self,
        devices: list[AudioDeviceInfo],
        active_output: AudioDeviceInfo | None,
    ) -> None:
        self._output_devices = devices
        self._output_combo.blockSignals(True)
        self._output_combo.clear()
        sel_idx = 0
        for idx, dev in enumerate(devices):
            self._output_combo.addItem(f"{dev.display_label} ({dev.hostapi})", dev)
            if active_output and dev.name == active_output.name and dev.hostapi == active_output.hostapi:
                sel_idx = idx
        if devices:
            self._output_combo.setCurrentIndex(sel_idx)
        self._output_combo.blockSignals(False)

    def update_connection_state(self, state_str: str, detail: str) -> None:
        if state_str == ConnectionState.CONNECTED.value:
            self._set_pill("● Connected", "StatusPillOk")
            self._btn_connect.setEnabled(False)
            self._btn_reconnect.setEnabled(True)
            self._btn_disconnect.setEnabled(True)
        elif state_str == ConnectionState.CONNECTING.value:
            self._set_pill("● Connecting...", "StatusPillInfo")
            self._btn_connect.setEnabled(False)
            self._btn_reconnect.setEnabled(False)
            self._btn_disconnect.setEnabled(True)
        else:
            self._set_pill("● Disconnected", "StatusPillError")
            self._btn_connect.setEnabled(True)
            self._btn_reconnect.setEnabled(True)
            self._btn_disconnect.setEnabled(False)

        self._conn_detail_lbl.setText(detail)
        self._refresh_detected_exe_label()

    def _set_pill(self, text: str, style_id: str) -> None:
        self._conn_pill.setText(text)
        self._conn_pill.setObjectName(style_id)
        self._conn_pill.style().unpolish(self._conn_pill)
        self._conn_pill.style().polish(self._conn_pill)

    def _refresh_detected_exe_label(self) -> None:
        manual = self._cfg_mgr.config.voicemeeter_exe_path
        found = discover_voicemeeter_executable(manual)
        if found:
            src = "Manual" if manual else "Deteksi Otomatis"
            self._detected_exe_lbl.setText(f"Executable aktif ({src}): {found}")
        else:
            self._detected_exe_lbl.setText(
                "VoiceMeeter Banana belum terdeteksi di sistem ini. Anda dapat memilih file voicemeeterpro.exe secara manual jika terpasang di lokasi kustom."
            )

    def _on_auto_connect_toggled(self, checked: bool) -> None:
        self._cfg_mgr.config.auto_connect_voicemeeter = checked
        self._cfg_mgr.save()
        self.auto_connect_changed.emit(checked)

    def _on_tray_toggled(self, checked: bool) -> None:
        self._cfg_mgr.config.minimize_to_tray = checked
        self._cfg_mgr.save()
        self.minimize_to_tray_changed.emit(checked)

    def _on_startup_toggled(self, checked: bool) -> None:
        ok, msg = set_start_with_windows(checked)
        if not ok:
            self._startup_cb.blockSignals(True)
            self._startup_cb.setChecked(not checked)
            self._startup_cb.blockSignals(False)
            QMessageBox.warning(self, "Start with Windows Gagal", msg)
            return
        self._cfg_mgr.config.start_with_windows = checked
        self._cfg_mgr.save()
        self.start_with_windows_changed.emit(checked)

    def _on_output_changed(self, index: int) -> None:
        if 0 <= index < len(self._output_devices):
            self.output_device_selected.emit(self._output_devices[index])

    def _browse_voicemeeter_exe(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Pilih Executable VoiceMeeter Banana",
            "",
            "Executable Files (*.exe);;All Files (*.*)",
        )
        if not path:
            return
        p = Path(path)
        if not p.is_file():
            QMessageBox.warning(self, "File Tidak Valid", "File executable yang dipilih tidak ditemukan.")
            return
        self._cfg_mgr.config.voicemeeter_exe_path = str(p)
        self._cfg_mgr.save()
        self._exe_edit.setText(str(p))
        self._refresh_detected_exe_label()
        self.voicemeeter_exe_path_changed.emit(str(p))

    def _reset_auto_exe(self) -> None:
        self._cfg_mgr.config.voicemeeter_exe_path = ""
        self._cfg_mgr.save()
        self._exe_edit.setText("")
        self._refresh_detected_exe_label()
        self.voicemeeter_exe_path_changed.emit("")
