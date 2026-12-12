"""Minimalist Audio Settings view: Output & Input device selection, VoiceMeeter Banana routing, and backup/restore."""

from __future__ import annotations

from pathlib import Path
import subprocess

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ..audio_devices import (
    AudioDeviceInfo,
    AudioEnvironmentStatus,
    apply_voicemeeter_banana_routing,
    find_voicemeeter_remote_dll,
)
from ..config_manager import ConfigManager
from ..voicemeeter_connector import ConnectionState


def _build_setup_guide_html(discord_input_name: str, vm_primary_name: str) -> str:
    return f"""
<style>
  body {{ color: #dce3f0; font-family: "Segoe UI", Arial, sans-serif; font-size: 13px; line-height: 1.5; }}
  h3 {{ color: #87a3ff; margin-top: 12px; margin-bottom: 6px; }}
  pre {{ background-color: #10131b; border: 1px solid #283044; border-radius: 6px; padding: 10px; color: #9ee7c5; font-family: Consolas, monospace; font-size: 12px; }}
  code {{ background-color: #202636; padding: 1px 5px; border-radius: 4px; color: #b7c8ff; }}
  ol, ul {{ margin-top: 4px; margin-bottom: 8px; }}
</style>

<h3>Alur Audio Minimalis (Langsung via VoiceMeeter Banana — Tanpa VB-CABLE)</h3>
<pre>
EF-soundboard ──▶ {vm_primary_name} (Virtual Input)
                                            │
Mikrofon Asli ──────────────────────▶ VoiceMeeter Banana (Mixer)
                                         ├── A1 ──▶ Headset / Speaker Anda (Monitor)
                                         └── B1 ──▶ {discord_input_name}
                                                            │
                                                            ▼
                                                 Discord / Game Voice Chat
</pre>

<h3>Langkah 1: Pilih Perangkat di EF-soundboard</h3>
<ol>
  <li>Pada <b>Perangkat Output Soundboard</b> di atas, pilih <code>{vm_primary_name}</code> (atau <code>Voicemeeter AUX Input</code> jika ingin memisahkan dari audio desktop).</li>
  <li>Jika VoiceMeeter belum terpasang, cukup pilih headset/speaker biasa — soundboard tetap berjalan normal secara lokal.</li>
  <li>Aplikasi <b>tidak pernah</b> mengubah perangkat audio default Windows Anda secara otomatis.</li>
</ol>

<h3>Langkah 2: Pengaturan VoiceMeeter Banana</h3>
<ol>
  <li>Buka <b>VoiceMeeter Banana</b> (atau klik tombol <b>Terapkan ke VoiceMeeter Banana</b> di atas).</li>
  <li><b>Hardware Out (kanan atas) → A1</b>: Pilih headset atau speaker utama Anda dengan mode <b>MME:</b> (penting: hindari <code>WDM:</code> agar tidak mengunci audio desktop/browser YouTube).</li>
  <li><b>Hardware Input 1 (Mikrofon Asli)</b>: Pilih mikrofon fisik Anda (mode <code>MME:</code>) → aktifkan <b>B1</b> (kirim ke Discord), matikan <b>A1</b> (agar suara Anda sendiri tidak echo).</li>
  <li><b>Virtual Input (Voicemeeter VAIO / AUX)</b>: Aktifkan <b>A1</b> (agar Anda mendengar soundboard) DAN <b>B1</b> (agar teman di Discord/game mendengar soundboard bersamaan dengan mikrofon Anda).</li>
</ol>

<h3>Langkah 3: Pengaturan Discord &amp; Game Voice Chat</h3>
<ol>
  <li>Buka <b>Discord → User Settings → Voice &amp; Video</b>.</li>
  <li><b>Input Device</b>: Pilih <code>{discord_input_name}</code> (gabungan mikrofon asli + soundboard dari bus <b>B1</b>).</li>
  <li><b>Output Device</b>: Pilih headset/speaker Anda (atau <code>Voicemeeter Input</code> bila ingin mengatur volume Discord dari VoiceMeeter).</li>
  <li>Jika suara soundboard/musik terpotong di Discord, turunkan <i>Input Sensitivity</i> secara manual atau matikan <i>Krisp / Noise Suppression</i> yang terlalu agresif.</li>
</ol>
"""


class AudioSetupView(QWidget):
    """Audio settings page for Output & Input selection, VoiceMeeter routing, and backup/restore."""

    output_device_selected = Signal(object)  # AudioDeviceInfo
    input_device_selected = Signal(object)   # AudioDeviceInfo
    test_output_requested = Signal()
    connect_requested = Signal()
    reconnect_requested = Signal()
    disconnect_requested = Signal()
    buffer_size_changed = Signal(int)
    overlap_changed = Signal(bool)
    refresh_requested = Signal()
    config_restored = Signal()

    def __init__(self, config_manager: ConfigManager, parent=None) -> None:
        super().__init__(parent)
        self._cfg_mgr = config_manager
        self._output_devices: list[AudioDeviceInfo] = []
        self._input_devices: list[AudioDeviceInfo] = []
        self._vm_primary_out: AudioDeviceInfo | None = None
        self._env_status: AudioEnvironmentStatus | None = None
        self._build_ui()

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

        title = QLabel("Pengaturan Audio & Routing VoiceMeeter")
        title.setStyleSheet("font-size: 18px; font-weight: 700;")
        root.addWidget(title)

        # --- Card 0: VoiceMeeter Connection Control ---
        conn_card = QFrame()
        conn_card.setObjectName("PanelCard")
        conn_lay = QVBoxLayout(conn_card)
        conn_lay.setContentsMargins(14, 12, 14, 12)
        conn_lay.setSpacing(8)

        conn_top = QHBoxLayout()
        conn_hdr = QLabel("Status Koneksi VoiceMeeter Banana")
        conn_hdr.setStyleSheet("font-size: 14px; font-weight: 700;")
        conn_top.addWidget(conn_hdr)
        conn_top.addStretch()

        self._conn_state_pill = QLabel("● Disconnected")
        self._conn_state_pill.setObjectName("StatusPillError")
        conn_top.addWidget(self._conn_state_pill)
        conn_lay.addLayout(conn_top)

        self._conn_detail_lbl = QLabel("Belum terhubung ke VoiceMeeter.")
        self._conn_detail_lbl.setWordWrap(True)
        self._conn_detail_lbl.setStyleSheet("color: #9aa5ba; font-size: 12px;")
        conn_lay.addWidget(self._conn_detail_lbl)

        conn_btn_row = QHBoxLayout()
        conn_btn_row.setSpacing(8)
        self._btn_connect = QPushButton("Connect")
        self._btn_connect.setObjectName("PrimaryButton")
        self._btn_connect.clicked.connect(self.connect_requested.emit)
        self._btn_reconnect = QPushButton("Reconnect")
        self._btn_reconnect.clicked.connect(self.reconnect_requested.emit)
        self._btn_disconnect = QPushButton("Disconnect")
        self._btn_disconnect.clicked.connect(self.disconnect_requested.emit)
        conn_btn_row.addWidget(self._btn_connect)
        conn_btn_row.addWidget(self._btn_reconnect)
        conn_btn_row.addWidget(self._btn_disconnect)
        conn_btn_row.addStretch()
        conn_lay.addLayout(conn_btn_row)

        root.addWidget(conn_card)

        # --- Card 1: Audio Output & Input Selection ---
        dev_card = QFrame()
        dev_card.setObjectName("PanelCard")
        dev_lay = QVBoxLayout(dev_card)
        dev_lay.setContentsMargins(14, 12, 14, 12)
        dev_lay.setSpacing(10)

        dev_hdr = QLabel("Pemilihan Perangkat Output & Input Audio")
        dev_hdr.setStyleSheet("font-size: 14px; font-weight: 700;")
        dev_lay.addWidget(dev_hdr)

        form = QFormLayout()
        form.setSpacing(9)

        # Output selector row
        out_row = QHBoxLayout()
        out_row.setSpacing(8)
        self._output_combo = QComboBox()
        self._output_combo.currentIndexChanged.connect(self._on_output_combo_changed)
        out_row.addWidget(self._output_combo, 1)

        self._use_vm_btn = QPushButton("Pilih VoiceMeeter Input")
        self._use_vm_btn.setObjectName("PrimaryButton")
        self._use_vm_btn.setToolTip("Arahkan output soundboard langsung ke VoiceMeeter Input (tanpa perlu VB-CABLE)")
        self._use_vm_btn.clicked.connect(self._select_voicemeeter_input)
        out_row.addWidget(self._use_vm_btn)

        self._test_out_btn = QPushButton("▶ Test Output")
        self._test_out_btn.setToolTip("Putar nada singkat ke perangkat output terpilih")
        self._test_out_btn.clicked.connect(self.test_output_requested.emit)
        out_row.addWidget(self._test_out_btn)
        form.addRow("Output Soundboard:", out_row)

        # Input / Microphone selector row
        in_row = QHBoxLayout()
        in_row.setSpacing(8)
        self._input_combo = QComboBox()
        self._input_combo.currentIndexChanged.connect(self._on_input_combo_changed)
        in_row.addWidget(self._input_combo, 1)

        refresh_btn = QPushButton("↻ Refresh Perangkat")
        refresh_btn.clicked.connect(self.refresh_requested.emit)
        in_row.addWidget(refresh_btn)
        form.addRow("Input / Mikrofon:", in_row)

        dev_lay.addLayout(form)

        # Status pills row (VoiceMeeter-first; no mandatory VB-CABLE warning)
        status_row = QHBoxLayout()
        status_row.setSpacing(8)
        self._vm_pill = QLabel("VoiceMeeter: Memeriksa...")
        self._vm_pill.setObjectName("StatusPillNeutral")
        self._route_pill = QLabel("Routing: -")
        self._route_pill.setObjectName("StatusPillNeutral")
        self._mic_pill = QLabel("Mikrofon: Memeriksa...")
        self._mic_pill.setObjectName("StatusPillNeutral")
        status_row.addWidget(self._vm_pill)
        status_row.addWidget(self._route_pill)
        status_row.addWidget(self._mic_pill)
        status_row.addStretch()
        dev_lay.addLayout(status_row)

        # Optional 1-click VoiceMeeter routing sync + VAIO latency panel shortcut
        vm_action_row = QHBoxLayout()
        vm_action_row.setSpacing(8)
        self._apply_vm_btn = QPushButton("Terapkan Routing ke VoiceMeeter Banana")
        self._apply_vm_btn.setToolTip(
            "Opsional: atur A1 (Headset), Hardware Input 1 (Mikrofon -> B1), dan Virtual Input (Soundboard -> A1+B1) di VoiceMeeter Banana tanpa mengubah default audio Windows."
        )
        self._apply_vm_btn.clicked.connect(self._on_apply_voicemeeter_routing)
        vm_action_row.addWidget(self._apply_vm_btn)

        self._vaio_cp_btn = QPushButton("⚡ Atur Latensi VAIO VoiceMeeter")
        self._vaio_cp_btn.setToolTip(
            "Buka VBVoicemeeterVAIO Control Panel untuk menurunkan Internal Latency VAIO dari 7168 ke 1024/2048 samples agar delay minimal"
        )
        self._vaio_cp_btn.clicked.connect(self._open_vaio_control_panel)
        vm_action_row.addWidget(self._vaio_cp_btn)

        vm_action_row.addStretch()
        dev_lay.addLayout(vm_action_row)

        self._status_detail_lbl = QLabel("")
        self._status_detail_lbl.setWordWrap(True)
        self._status_detail_lbl.setStyleSheet("color: #9aa5ba; font-size: 12px;")
        dev_lay.addWidget(self._status_detail_lbl)

        root.addWidget(dev_card)

        # --- Card 2: Performance & Playback Options ---
        perf_card = QFrame()
        perf_card.setObjectName("PanelCard")
        perf_lay = QVBoxLayout(perf_card)
        perf_lay.setContentsMargins(14, 12, 14, 12)
        perf_lay.setSpacing(10)

        perf_hdr = QLabel("Optimasi Performa & Playback")
        perf_hdr.setStyleSheet("font-size: 14px; font-weight: 700;")
        perf_lay.addWidget(perf_hdr)

        buf_row = QHBoxLayout()
        buf_lbl = QLabel("Ukuran Buffer Audio:")
        self._buffer_combo = QComboBox()
        self._buffer_combo.addItem("128 frames (~2.7 ms — Latensi paling minimal)", 128)
        self._buffer_combo.addItem("256 frames (~5.3 ms — Ultra responsif & ringan, Rekomendasi)", 256)
        self._buffer_combo.addItem("512 frames (~10.7 ms — Responsif & stabil)", 512)
        self._buffer_combo.addItem("1024 frames (~21.3 ms — Stabil saat game berat)", 1024)
        self._buffer_combo.addItem("2048 frames (~42.7 ms — Buffer ekstra besar)", 2048)
        idx = self._buffer_combo.findData(self._cfg_mgr.config.buffer_blocksize)
        if idx >= 0:
            self._buffer_combo.setCurrentIndex(idx)
        self._buffer_combo.currentIndexChanged.connect(self._on_buffer_changed)
        buf_row.addWidget(buf_lbl)
        buf_row.addWidget(self._buffer_combo, 1)
        perf_lay.addLayout(buf_row)

        self._overlap_check = QCheckBox(
            "Izinkan suara yang sama bertumpuk (Overlap) saat ditekan berkali-kali"
        )
        self._overlap_check.setChecked(self._cfg_mgr.config.overlap_same_sound)
        self._overlap_check.toggled.connect(self.overlap_changed.emit)
        perf_lay.addWidget(self._overlap_check)

        root.addWidget(perf_card)

        # --- Card 3: Backup & Restore Configuration ---
        bak_card = QFrame()
        bak_card.setObjectName("PanelCard")
        bak_lay = QVBoxLayout(bak_card)
        bak_lay.setContentsMargins(14, 12, 14, 12)
        bak_lay.setSpacing(10)

        bak_hdr = QLabel("Backup & Restore Konfigurasi")
        bak_hdr.setStyleSheet("font-size: 14px; font-weight: 700;")
        bak_lay.addWidget(bak_hdr)

        bak_desc = QLabel(
            "Simpan cadangan seluruh pengaturan + file audio (.zip) atau hanya konfigurasi (.json), "
            "dan pulihkan kapan saja."
        )
        bak_desc.setWordWrap(True)
        bak_desc.setStyleSheet("color: #9aa5ba; font-size: 12px;")
        bak_lay.addWidget(bak_desc)

        bak_row = QHBoxLayout()
        bak_row.setSpacing(8)
        btn_bak_zip = QPushButton("Backup Lengkap (.zip)")
        btn_bak_zip.clicked.connect(lambda: self._do_backup(full_zip=True))
        btn_bak_json = QPushButton("Backup Config (.json)")
        btn_bak_json.clicked.connect(lambda: self._do_backup(full_zip=False))
        btn_restore = QPushButton("Restore Backup...")
        btn_restore.clicked.connect(self._do_restore)
        bak_row.addWidget(btn_bak_zip)
        bak_row.addWidget(btn_bak_json)
        bak_row.addWidget(btn_restore)
        bak_row.addStretch()
        bak_lay.addLayout(bak_row)

        root.addWidget(bak_card)

        # --- Card 4: Minimalist Routing Guide ---
        guide_card = QFrame()
        guide_card.setObjectName("PanelCard")
        guide_lay = QVBoxLayout(guide_card)
        guide_lay.setContentsMargins(14, 12, 14, 12)
        guide_lay.setSpacing(8)

        guide_hdr = QLabel("Panduan Routing Minimalis (VoiceMeeter Banana & Discord)")
        guide_hdr.setStyleSheet("font-size: 14px; font-weight: 700;")
        guide_lay.addWidget(guide_hdr)

        self._guide_browser = QTextBrowser()
        self._guide_browser.setMinimumHeight(390)
        self._guide_browser.setHtml(
            _build_setup_guide_html(
                "Voicemeeter Out B1 (VB-Audio Voicemeeter VAIO)",
                "Voicemeeter Input (VB-Audio Voicemeeter VAIO)",
            )
        )
        guide_lay.addWidget(self._guide_browser)

        root.addWidget(guide_card)

    def update_environment(
        self,
        status: AudioEnvironmentStatus,
        active_output: AudioDeviceInfo | None,
        active_input: AudioDeviceInfo | None,
    ) -> None:
        self._env_status = status
        self._output_devices = status.output_devices
        self._input_devices = status.input_devices
        self._vm_primary_out = status.voicemeeter_primary_output or status.voicemeeter_aux_output

        # Populate Output selector
        self._output_combo.blockSignals(True)
        self._output_combo.clear()
        sel_out_idx = 0
        for idx, dev in enumerate(self._output_devices):
            self._output_combo.addItem(f"{dev.display_label} ({dev.hostapi})", dev)
            if active_output and dev.name == active_output.name and dev.hostapi == active_output.hostapi:
                sel_out_idx = idx
        if self._output_devices:
            self._output_combo.setCurrentIndex(sel_out_idx)
        self._output_combo.blockSignals(False)

        # Populate Input selector
        self._input_combo.blockSignals(True)
        self._input_combo.clear()
        sel_in_idx = 0
        for idx, dev in enumerate(self._input_devices):
            self._input_combo.addItem(f"{dev.display_label} ({dev.hostapi})", dev)
            if active_input and dev.name == active_input.name and dev.hostapi == active_input.hostapi:
                sel_in_idx = idx
        if self._input_devices:
            self._input_combo.setCurrentIndex(sel_in_idx)
        self._input_combo.blockSignals(False)

        self._use_vm_btn.setEnabled(self._vm_primary_out is not None)
        self._apply_vm_btn.setEnabled(
            status.voicemeeter_installed and find_voicemeeter_remote_dll() is not None
        )
        self._vaio_cp_btn.setEnabled(self._find_vaio_control_panel() is not None)

        # Update dynamic guide with exact detected device names
        vm_in_name = (
            self._vm_primary_out.name
            if self._vm_primary_out
            else "Voicemeeter Input (VB-Audio Voicemeeter VAIO)"
        )
        discord_in_name = (
            status.voicemeeter_discord_input.name
            if status.voicemeeter_discord_input
            else "Voicemeeter Out B1 (VB-Audio Voicemeeter VAIO)"
        )
        self._guide_browser.setHtml(_build_setup_guide_html(discord_in_name, vm_in_name))

        # Status pills
        if status.voicemeeter_running:
            self._set_pill(self._vm_pill, "VoiceMeeter: Aktif", "StatusPillOk")
        elif status.voicemeeter_installed:
            self._set_pill(self._vm_pill, "VoiceMeeter: Terpasang (Belum Jalan)", "StatusPillWarn")
        else:
            self._set_pill(self._vm_pill, "VoiceMeeter: Opsional (Belum Terpasang)", "StatusPillNeutral")

        if active_output and active_output.is_recommended_soundboard_output:
            self._set_pill(self._route_pill, "Mode: VoiceMeeter Virtual Input", "StatusPillOk")
        elif active_output and active_output.is_voicemeeter:
            self._set_pill(self._route_pill, "Mode: VoiceMeeter", "StatusPillOk")
        elif active_output and active_output.is_vbcable:
            self._set_pill(self._route_pill, "Mode: VB-CABLE (Opsional)", "StatusPillOk")
        elif active_output:
            self._set_pill(self._route_pill, "Mode: Headset / Speaker Langsung", "StatusPillNeutral")
        else:
            self._set_pill(self._route_pill, "Mode: Tidak ada output", "StatusPillWarn")

        if status.microphone_names:
            self._set_pill(
                self._mic_pill,
                f"Mikrofon Asli: {len(status.microphone_names)} Aktif (Aman)",
                "StatusPillOk",
            )
        else:
            self._set_pill(self._mic_pill, "Mikrofon Asli: Tidak Terdeteksi", "StatusPillWarn")

        details: list[str] = []
        if active_output and active_output.is_recommended_soundboard_output:
            if status.voicemeeter_running:
                details.append(
                    f"Audio soundboard diarahkan ke '{active_output.name}' → masuk ke VoiceMeeter Banana tanpa perlu VB-CABLE."
                )
            else:
                details.append(
                    f"Output sudah diarahkan ke '{active_output.name}', tetapi aplikasi VoiceMeeter Banana belum dijalankan. "
                    "Buka VoiceMeeter Banana (atau klik 'Terapkan Routing ke VoiceMeeter Banana') agar suara terdengar."
                )
        elif status.voicemeeter_installed:
            details.append(
                "VoiceMeeter Banana terdeteksi! Klik 'Pilih VoiceMeeter Input' untuk mengirim soundboard ke VoiceMeeter & Discord (tanpa perlu VB-CABLE), "
                "atau tetap gunakan headset/speaker saat ini untuk pemutaran lokal."
            )
        else:
            details.append(
                "VoiceMeeter tidak terpasang — soundboard tetap berjalan normal menggunakan headset/speaker biasa. "
                "Jika ingin mengirim suara ke Discord bersamaan dengan mikrofon, cukup pasang VoiceMeeter Banana (VB-CABLE tidak wajib)."
            )
        details.append(
            "Keamanan Audio Windows: EF-soundboard tidak pernah mengubah perangkat audio default Windows maupun mematikan mikrofon asli Anda."
        )
        self._status_detail_lbl.setText("\n".join(details))

    def _set_pill(self, label: QLabel, text: str, style_id: str) -> None:
        label.setText(text)
        label.setObjectName(style_id)
        label.style().unpolish(label)
        label.style().polish(label)

    def update_connection_state(self, state_str: str, detail: str) -> None:
        if state_str == ConnectionState.CONNECTED.value:
            self._set_pill(self._conn_state_pill, "● Connected", "StatusPillOk")
            self._btn_connect.setEnabled(False)
            self._btn_reconnect.setEnabled(True)
            self._btn_disconnect.setEnabled(True)
        elif state_str == ConnectionState.CONNECTING.value:
            self._set_pill(self._conn_state_pill, "● Connecting...", "StatusPillInfo")
            self._btn_connect.setEnabled(False)
            self._btn_reconnect.setEnabled(False)
            self._btn_disconnect.setEnabled(True)
        else:
            self._set_pill(self._conn_state_pill, "● Disconnected", "StatusPillError")
            self._btn_connect.setEnabled(True)
            self._btn_reconnect.setEnabled(True)
            self._btn_disconnect.setEnabled(False)
        self._conn_detail_lbl.setText(detail)

    def _on_output_combo_changed(self, index: int) -> None:
        if 0 <= index < len(self._output_devices):
            self.output_device_selected.emit(self._output_devices[index])

    def _on_input_combo_changed(self, index: int) -> None:
        if 0 <= index < len(self._input_devices):
            self.input_device_selected.emit(self._input_devices[index])

    def _select_voicemeeter_input(self) -> None:
        if self._vm_primary_out is None:
            return
        for i, d in enumerate(self._output_devices):
            if d.name == self._vm_primary_out.name and d.hostapi == self._vm_primary_out.hostapi:
                self._output_combo.setCurrentIndex(i)
                break

    def _find_vaio_control_panel(self) -> Path | None:
        for base in (
            Path(r"C:\Program Files (x86)\VB\Voicemeeter"),
            Path(r"C:\Program Files\VB\Voicemeeter"),
        ):
            exe = base / "VBVoicemeeterVAIO_ControlPanel.exe"
            if exe.exists():
                return exe
        return None

    def _open_vaio_control_panel(self) -> None:
        exe = self._find_vaio_control_panel()
        if exe is None:
            QMessageBox.information(
                self,
                "Control Panel Tidak Ditemukan",
                "VBVoicemeeterVAIO_ControlPanel.exe tidak ditemukan di folder instalasi VoiceMeeter.",
            )
            return
        try:
            subprocess.Popen([str(exe)])
            QMessageBox.information(
                self,
                "Tips Kurangi Delay VoiceMeeter VAIO",
                "Di jendela Control Panel VAIO yang baru terbuka:\n"
                "1. Klik menu 'Options' → 'Internal Latency'\n"
                "2. Ubah dari 7168 samples (~150 ms) menjadi 2048 atau 1024 samples (~21-42 ms)\n"
                "3. Restart Audio Engine di VoiceMeeter Banana (Menu → Restart Audio Engine).\n\n"
                "Catatan: Jika butuh hak Admin, klik kanan VBVoicemeeterVAIO_ControlPanel.exe → Run as Administrator.",
            )
        except Exception as exc:
            QMessageBox.warning(self, "Gagal Membuka Control Panel", str(exc))

    def _on_apply_voicemeeter_routing(self) -> None:
        if not self._env_status:
            return

        # Determine physical headset/speaker for Bus A1
        phys_headset = next(
            (
                d.name
                for d in self._output_devices
                if not d.is_voicemeeter and not d.is_vbcable and "steam streaming" not in d.name.lower()
            ),
            "",
        )

        # Determine physical microphone from Input selector (or fallback to first physical mic)
        sel_in = self._input_combo.currentData()
        mic_name = ""
        if isinstance(sel_in, AudioDeviceInfo) and not sel_in.is_voicemeeter and not sel_in.is_vbcable:
            mic_name = sel_in.name
        elif self._env_status.microphone_names:
            mic_name = self._env_status.microphone_names[0]

        sel_out = self._output_combo.currentData()
        use_aux = isinstance(sel_out, AudioDeviceInfo) and sel_out.is_voicemeeter_aux_in

        # Also switch EF-soundboard output to Voicemeeter Input if user hasn't picked a VM input yet
        if not (isinstance(sel_out, AudioDeviceInfo) and sel_out.is_recommended_soundboard_output):
            self._select_voicemeeter_input()

        ok, msg = apply_voicemeeter_banana_routing(
            headset_name=phys_headset,
            mic_name=mic_name,
            use_aux_strip=use_aux,
        )
        self.refresh_requested.emit()
        if ok:
            QMessageBox.information(self, "Routing VoiceMeeter Banana Aktif", msg)
        else:
            QMessageBox.warning(self, "Konfigurasi VoiceMeeter Gagal", msg)

    def _on_buffer_changed(self, index: int) -> None:
        val = self._buffer_combo.itemData(index)
        if isinstance(val, int):
            self.buffer_size_changed.emit(val)

    def _do_backup(self, *, full_zip: bool) -> None:
        default_name = "ef_soundboard_backup.zip" if full_zip else "ef_soundboard_config.json"
        filt = "Backup Archive (*.zip)" if full_zip else "JSON Config (*.json)"
        dest, _ = QFileDialog.getSaveFileName(self, "Simpan Backup Konfigurasi", default_name, filt)
        if not dest:
            return
        try:
            saved = self._cfg_mgr.backup_to_file(dest)
            QMessageBox.information(
                self,
                "Backup Berhasil",
                f"Backup berhasil disimpan ke:\n{saved}",
            )
        except Exception as exc:
            QMessageBox.critical(self, "Backup Gagal", f"Terjadi kesalahan saat backup:\n{exc}")

    def _do_restore(self) -> None:
        src, _ = QFileDialog.getOpenFileName(
            self,
            "Pilih File Backup untuk Restore",
            "",
            "Backup Files (*.zip *.json);;ZIP Backup (*.zip);;JSON Config (*.json)",
        )
        if not src:
            return
        reply = QMessageBox.question(
            self,
            "Konfirmasi Restore",
            "Restore akan menggantikan konfigurasi soundboard saat ini. Lanjutkan?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            self._cfg_mgr.restore_from_file(src)
            self._overlap_check.blockSignals(True)
            self._overlap_check.setChecked(self._cfg_mgr.config.overlap_same_sound)
            self._overlap_check.blockSignals(False)
            idx = self._buffer_combo.findData(self._cfg_mgr.config.buffer_blocksize)
            if idx >= 0:
                self._buffer_combo.blockSignals(True)
                self._buffer_combo.setCurrentIndex(idx)
                self._buffer_combo.blockSignals(False)
            self.config_restored.emit()
            QMessageBox.information(self, "Restore Berhasil", "Konfigurasi berhasil dipulihkan.")
        except Exception as exc:
            QMessageBox.critical(self, "Restore Gagal", f"Gagal memulihkan backup:\n{exc}")
