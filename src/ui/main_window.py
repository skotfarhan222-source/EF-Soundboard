"""Main window for EF-soundboard."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import threading
from typing import Optional

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QDragEnterEvent, QDropEvent, QFont, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, APP_VERSION
from ..audio_devices import (
    AudioDeviceInfo,
    AudioEnvironmentStatus,
    get_audio_environment_status,
    resolve_input_device,
    resolve_output_device,
)
from ..audio_engine import AudioEngine
from ..config_manager import SUPPORTED_EXTENSIONS, ConfigManager
from ..hotkey_manager import GlobalHotkeyManager
from ..mic_volume import MicVolumeController
from ..models import CategoryItem
from ..paths import get_assets_dir
from ..voicemeeter_connector import ConnectionState, VoiceMeeterConnector
from .audio_setup_view import AudioSetupView
from .dialogs import AddCategoryDialog, SoundEditorDialog
from .hotkeys_view import HotkeysView
from .settings_view import SettingsView
from .sound_card import SoundCard
from .youtube_player_view import YouTubeDashboardBar

STOP_ALL_ACTION = "__STOP_ALL__"


class MainWindow(QMainWindow):
    """Primary desktop window integrating UI, AudioEngine, ConfigManager, and GlobalHotkeys."""

    # Thread-safe Qt signals bridged from audio background worker
    _sig_active_changed = Signal(object)  # set[str]
    _sig_audio_error = Signal(str)

    def __init__(self, *, show_window_msg_id: int = 0) -> None:
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(1140, 730)
        self.setMinimumSize(880, 560)
        self.setAcceptDrops(True)

        icon_path = get_assets_dir() / "icon.png"
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))

        self._show_window_msg_id = show_window_msg_id
        self._really_quit = False
        self._tray_hint_shown = False
        self._manual_connect_requested = False

        self._cfg_mgr = ConfigManager()
        self._selected_category_id: Optional[str] = None  # None = All Sounds
        self._search_text: str = ""
        self._active_sound_ids: set[str] = set()
        self._cards: dict[str, SoundCard] = {}
        self._last_grid_cols: int = 0
        self._env_status: Optional[AudioEnvironmentStatus] = None
        self._active_input_device: Optional[AudioDeviceInfo] = None
        self._sound_lookup_lock = threading.Lock()
        self._sound_lookup: dict[str, tuple[Path, float, bool]] = {}

        # Wire thread-safe signals
        self._sig_active_changed.connect(self._on_active_sounds_changed)
        self._sig_audio_error.connect(self._on_audio_error)

        # Initialize core audio engine & real microphone volume controller
        cfg = self._cfg_mgr.config
        self._mic_vol = MicVolumeController()
        self._audio = AudioEngine(
            blocksize=cfg.buffer_blocksize,
            master_volume=cfg.master_volume,
            muted=cfg.muted,
            on_active_changed=lambda ids: self._sig_active_changed.emit(ids),
            on_error=lambda msg: self._sig_audio_error.emit(msg),
        )

        # Initialize VoiceMeeter Auto-Connect controller
        self._vm_connector = VoiceMeeterConnector(self)
        self._vm_connector.set_manual_exe_path(cfg.voicemeeter_exe_path)
        self._vm_connector.state_changed.connect(self._on_vm_state_changed)
        self._vm_connector.connected_ready.connect(self._on_vm_connected_ready)
        self._vm_connector.disconnected_notice.connect(self._on_vm_disconnected)
        self._vm_connector.not_installed_notice.connect(self._on_vm_not_installed)

        # Initialize global hotkeys (fires AudioEngine directly for ~1 ms latency)
        self._hotkeys = GlobalHotkeyManager(on_trigger=self._on_hotkey_direct)

        self._build_ui()
        self._setup_system_tray()
        self._refresh_audio_devices(reinit_backend=False)
        self._rebuild_sidebar_categories()
        self._rebuild_sound_grid()
        self._hotkeys_view.refresh()
        self._sync_hotkey_bindings()
        self._prewarm_short_sounds()
        self._hotkeys.start()

        # Sync initial VoiceMeeter connection indicator & auto-connect if enabled
        self._on_vm_state_changed(
            ConnectionState.DISCONNECTED.value,
            "Siap menghubungkan ke VoiceMeeter Banana.",
        )
        if cfg.auto_connect_voicemeeter and not os.environ.get("FARHAN_SKIP_AUTO_CONNECT"):
            QTimer.singleShot(250, self._run_startup_auto_connect)

    # --- UI Construction ---

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        outer_v = QVBoxLayout(central)
        outer_v.setContentsMargins(0, 0, 0, 0)
        outer_v.setSpacing(0)

        body_h = QHBoxLayout()
        body_h.setContentsMargins(0, 0, 0, 0)
        body_h.setSpacing(0)
        outer_v.addLayout(body_h, 1)

        # 1. Left Sidebar
        body_h.addWidget(self._build_sidebar())

        # 2. Right Main Content (Top Bar + Stacked Pages)
        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(0)
        body_h.addLayout(right_col, 1)

        right_col.addWidget(self._build_top_bar())

        self._stack = QStackedWidget()
        right_col.addWidget(self._stack, 1)

        # Page 0: Soundboard Dashboard Grid
        self._stack.addWidget(self._build_soundboard_page())

        # Page 1: Hotkeys Page
        self._hotkeys_view = HotkeysView(
            self._cfg_mgr,
            on_suspend_hotkeys=self._hotkeys.set_suspended,
        )
        self._hotkeys_view.hotkeys_updated.connect(self._on_hotkeys_updated)
        self._stack.addWidget(self._hotkeys_view)

        # Page 2: Audio & VoiceMeeter Page
        self._audio_view = AudioSetupView(self._cfg_mgr)
        self._audio_view.output_device_selected.connect(self._on_output_device_selected)
        self._audio_view.input_device_selected.connect(self._on_input_device_selected)
        self._audio_view.test_output_requested.connect(self._audio.play_test_tone)
        self._audio_view.connect_requested.connect(self._on_user_connect_voicemeeter)
        self._audio_view.reconnect_requested.connect(self._on_user_reconnect_voicemeeter)
        self._audio_view.disconnect_requested.connect(self._vm_connector.disconnect_voicemeeter)
        self._audio_view.buffer_size_changed.connect(self._on_buffer_size_changed)
        self._audio_view.overlap_changed.connect(self._on_overlap_changed)
        self._audio_view.refresh_requested.connect(lambda: self._refresh_audio_devices(reinit_backend=True))
        self._audio_view.config_restored.connect(self._on_config_restored)
        self._stack.addWidget(self._audio_view)

        # Page 3: Settings Page
        self._settings_view = SettingsView(self._cfg_mgr)
        self._settings_view.output_device_selected.connect(self._on_output_device_selected)
        self._settings_view.voicemeeter_exe_path_changed.connect(self._vm_connector.set_manual_exe_path)
        self._settings_view.connect_requested.connect(self._on_user_connect_voicemeeter)
        self._settings_view.reconnect_requested.connect(self._on_user_reconnect_voicemeeter)
        self._settings_view.disconnect_requested.connect(self._vm_connector.disconnect_voicemeeter)
        self._settings_view.refresh_devices_requested.connect(lambda: self._refresh_audio_devices(reinit_backend=True))
        self._stack.addWidget(self._settings_view)

        # 3. Bottom Status Bar
        outer_v.addWidget(self._build_bottom_status_bar())

        self._switch_page(0)

    def _build_sidebar(self) -> QFrame:
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(232)

        lay = QVBoxLayout(sidebar)
        lay.setContentsMargins(12, 14, 12, 12)
        lay.setSpacing(6)

        # Brand header
        brand_row = QHBoxLayout()
        brand_row.setSpacing(9)
        icon_lbl = QLabel()
        icon_path = get_assets_dir() / "icon.png"
        if icon_path.exists():
            pm = QPixmap(str(icon_path)).scaled(
                34, 34, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
            icon_lbl.setPixmap(pm)
        brand_row.addWidget(icon_lbl)

        title_col = QVBoxLayout()
        title_col.setSpacing(0)
        lbl_title = QLabel("EF-soundboard")
        lbl_title.setObjectName("AppTitle")
        lbl_sub = QLabel(f"v{APP_VERSION}")
        lbl_sub.setObjectName("AppSubtitle")
        title_col.addWidget(lbl_title)
        title_col.addWidget(lbl_sub)
        brand_row.addLayout(title_col, 1)
        lay.addLayout(brand_row)

        lay.addSpacing(8)

        # Navigation buttons
        nav_lbl = QLabel("MENU")
        nav_lbl.setObjectName("SectionLabel")
        lay.addWidget(nav_lbl)

        self._nav_buttons: list[QPushButton] = []
        for idx, text in enumerate(
            (
                "🎛  Soundboard",
                "⌨  Pengaturan Hotkey",
                "🔊  Audio && VoiceMeeter",
                "⚙  Settings",
            )
        ):
            btn = QPushButton(text)
            btn.setObjectName("NavButton")
            btn.clicked.connect(lambda _=False, i=idx: self._switch_page(i))
            lay.addWidget(btn)
            self._nav_buttons.append(btn)

        lay.addSpacing(10)

        # Categories header
        cat_hdr_row = QHBoxLayout()
        cat_lbl = QLabel("KATEGORI")
        cat_lbl.setObjectName("SectionLabel")
        cat_hdr_row.addWidget(cat_lbl)
        cat_hdr_row.addStretch()

        add_cat_btn = QPushButton("+")
        add_cat_btn.setObjectName("SmallIconButton")
        add_cat_btn.setFixedSize(24, 22)
        add_cat_btn.setToolTip("Tambah kategori baru")
        add_cat_btn.clicked.connect(self._open_add_category_dialog)
        cat_hdr_row.addWidget(add_cat_btn)
        lay.addLayout(cat_hdr_row)

        # Scrollable category list
        cat_scroll = QScrollArea()
        cat_scroll.setWidgetResizable(True)
        self._cat_container = QWidget()
        self._cat_container.setObjectName("SidebarScrollContent")
        self._cat_layout = QVBoxLayout(self._cat_container)
        self._cat_layout.setContentsMargins(0, 0, 0, 0)
        self._cat_layout.setSpacing(3)
        self._cat_layout.addStretch()
        cat_scroll.setWidget(self._cat_container)
        lay.addWidget(cat_scroll, 1)

        return sidebar

    def _build_top_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("TopBar")
        bar.setFixedHeight(58)

        lay = QHBoxLayout(bar)
        lay.setContentsMargins(16, 8, 16, 8)
        lay.setSpacing(10)

        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Cari suara atau hotkey...")
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.setMaximumWidth(210)
        self._search_edit.textChanged.connect(self._on_search_changed)
        lay.addWidget(self._search_edit)

        self._add_sound_btn = QPushButton("+ Tambah Suara")
        self._add_sound_btn.setObjectName("PrimaryButton")
        self._add_sound_btn.clicked.connect(lambda: self._open_add_sound_dialog())
        lay.addWidget(self._add_sound_btn)

        self._stop_all_btn = QPushButton("■ Stop All")
        self._stop_all_btn.setObjectName("DangerButton")
        self._stop_all_btn.clicked.connect(self._stop_all_audio)
        lay.addWidget(self._stop_all_btn)

        lay.addStretch()

        # Real Microphone Volume controls
        self._mic_mute_btn = QPushButton("🎤")
        self._mic_mute_btn.setObjectName("SmallIconButton")
        self._mic_mute_btn.setFixedSize(30, 28)
        self._mic_mute_btn.setCheckable(True)
        self._mic_mute_btn.setChecked(self._cfg_mgr.config.mic_muted)
        self._mic_mute_btn.setToolTip("Mute / Unmute Mic Asli (VoiceMeeter Strip 1 / Windows Mic)")
        self._mic_mute_btn.toggled.connect(self._on_mic_mute_toggled)
        lay.addWidget(self._mic_mute_btn)

        mic_lbl = QLabel("Mic")
        mic_lbl.setStyleSheet("color: #9aa5ba; font-size: 12px; font-weight: 600;")
        lay.addWidget(mic_lbl)

        self._mic_slider = QSlider(Qt.Orientation.Horizontal)
        self._mic_slider.setRange(0, 150)
        self._mic_slider.setFixedWidth(92)
        self._mic_slider.setToolTip("Volume Mic Asli (0% - 150%, 100% = 0 dB, 150% = +12 dB di VoiceMeeter)")
        init_mic = int(round(self._cfg_mgr.config.mic_volume * 100))
        self._mic_slider.setValue(init_mic)
        self._mic_slider.valueChanged.connect(self._on_mic_volume_changed)
        self._mic_slider.sliderReleased.connect(self._cfg_mgr.save)
        lay.addWidget(self._mic_slider)

        self._mic_pct_lbl = QLabel(f"{init_mic}%")
        self._mic_pct_lbl.setFixedWidth(36)
        self._mic_pct_lbl.setStyleSheet("font-size: 12px; font-weight: 600;")
        lay.addWidget(self._mic_pct_lbl)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.VLine)
        sep.setFixedHeight(22)
        sep.setStyleSheet("color: #2b3245;")
        lay.addWidget(sep)

        # Soundboard Volume controls
        self._mute_btn = QPushButton("🔊")
        self._mute_btn.setObjectName("SmallIconButton")
        self._mute_btn.setFixedSize(30, 28)
        self._mute_btn.setCheckable(True)
        self._mute_btn.setChecked(self._cfg_mgr.config.muted)
        self._mute_btn.setToolTip("Mute / Unmute Suara Soundboard")
        self._mute_btn.toggled.connect(self._on_mute_toggled)
        lay.addWidget(self._mute_btn)

        master_lbl = QLabel("Soundboard")
        master_lbl.setStyleSheet("color: #9aa5ba; font-size: 12px; font-weight: 600;")
        lay.addWidget(master_lbl)

        self._master_slider = QSlider(Qt.Orientation.Horizontal)
        self._master_slider.setRange(0, 100)
        self._master_slider.setFixedWidth(92)
        self._master_slider.setToolTip("Volume Keseluruhan Suara Soundboard & YouTube Audio")
        init_master = int(round(self._cfg_mgr.config.master_volume * 100))
        self._master_slider.setValue(init_master)
        self._master_slider.valueChanged.connect(self._on_master_volume_changed)
        self._master_slider.sliderReleased.connect(self._cfg_mgr.save)
        lay.addWidget(self._master_slider)

        self._master_pct_lbl = QLabel(f"{init_master}%")
        self._master_pct_lbl.setFixedWidth(36)
        self._master_pct_lbl.setStyleSheet("font-size: 12px; font-weight: 600;")
        lay.addWidget(self._master_pct_lbl)

        self._update_mute_icon(self._cfg_mgr.config.muted)
        self._update_mic_mute_icon(self._cfg_mgr.config.mic_muted)
        return bar

    def _build_soundboard_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(10)

        # Compact YouTube Audio-Only Player bar directly on Dashboard
        self._youtube_bar = YouTubeDashboardBar(self._audio)
        lay.addWidget(self._youtube_bar)

        hdr_row = QHBoxLayout()
        self._grid_title_lbl = QLabel("Semua Suara")
        self._grid_title_lbl.setStyleSheet("font-size: 16px; font-weight: 700;")
        hdr_row.addWidget(self._grid_title_lbl)

        self._grid_count_lbl = QLabel("")
        self._grid_count_lbl.setStyleSheet("color: #8b95a8; font-size: 12px;")
        hdr_row.addWidget(self._grid_count_lbl)
        hdr_row.addStretch()

        drop_hint = QLabel("Drag & drop file MP3 / WAV / OGG untuk menambah cepat")
        drop_hint.setStyleSheet("color: #6f7a8f; font-size: 11px;")
        hdr_row.addWidget(drop_hint)
        lay.addLayout(hdr_row)

        self._grid_scroll = QScrollArea()
        self._grid_scroll.setWidgetResizable(True)
        self._grid_holder = QWidget()
        self._grid_holder.setObjectName("DarkScrollContent")
        self._grid_layout = QGridLayout(self._grid_holder)
        self._grid_layout.setContentsMargins(2, 2, 6, 8)
        self._grid_layout.setSpacing(12)
        self._grid_layout.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self._grid_scroll.setWidget(self._grid_holder)
        lay.addWidget(self._grid_scroll, 1)

        return page

    def _build_bottom_status_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("BottomStatusBar")
        bar.setFixedHeight(36)

        lay = QHBoxLayout(bar)
        lay.setContentsMargins(14, 4, 14, 4)
        lay.setSpacing(8)

        self._sb_output_btn = QPushButton("Output: -")
        self._sb_output_btn.setStyleSheet(
            "background: transparent; border: none; color: #c7d1e4; font-size: 12px; padding: 2px 4px;"
        )
        self._sb_output_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._sb_output_btn.setToolTip("Klik untuk membuka pengaturan perangkat audio")
        self._sb_output_btn.clicked.connect(lambda: self._switch_page(2))
        lay.addWidget(self._sb_output_btn)

        lay.addStretch()

        self._sb_mic_pill = QLabel("Mic: -")
        self._sb_mic_pill.setObjectName("StatusPillNeutral")
        lay.addWidget(self._sb_mic_pill)

        self._sb_vm_pill = QLabel("VoiceMeeter: Disconnected")
        self._sb_vm_pill.setObjectName("StatusPillError")
        lay.addWidget(self._sb_vm_pill)

        self._sb_reconnect_btn = QPushButton("Reconnect")
        self._sb_reconnect_btn.setObjectName("SmallIconButton")
        self._sb_reconnect_btn.setFixedHeight(22)
        self._sb_reconnect_btn.setToolTip("Sambungkan / sambungkan ulang ke VoiceMeeter Banana")
        self._sb_reconnect_btn.clicked.connect(self._on_user_reconnect_voicemeeter)
        lay.addWidget(self._sb_reconnect_btn)

        self._sb_active_pill = QLabel("Idle")
        self._sb_active_pill.setObjectName("StatusPillNeutral")
        lay.addWidget(self._sb_active_pill)

        btn_ref = QPushButton("↻")
        btn_ref.setObjectName("SmallIconButton")
        btn_ref.setFixedSize(26, 22)
        btn_ref.setToolTip("Refresh status perangkat audio & VoiceMeeter")
        btn_ref.clicked.connect(lambda: self._refresh_audio_devices(reinit_backend=True))
        lay.addWidget(btn_ref)

        return bar

    # --- Navigation & Sidebar Categories ---

    def _switch_page(self, index: int) -> None:
        self._stack.setCurrentIndex(index)
        for i, btn in enumerate(self._nav_buttons):
            btn.setProperty("active", i == index)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        if index == 1:
            self._hotkeys_view.refresh()

    def _rebuild_sidebar_categories(self) -> None:
        # Remove previous buttons while keeping trailing stretch
        while self._cat_layout.count() > 1:
            item = self._cat_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        cfg = self._cfg_mgr.config
        counts: dict[str, int] = {}
        for s in cfg.sounds:
            counts[s.category_id] = counts.get(s.category_id, 0) + 1

        # "All Sounds" button
        all_btn = QPushButton(f"●  Semua Suara  ({len(cfg.sounds)})")
        all_btn.setObjectName("CategoryButton")
        all_btn.setProperty("active", self._selected_category_id is None)
        all_btn.clicked.connect(lambda: self._select_category(None))
        self._cat_layout.insertWidget(self._cat_layout.count() - 1, all_btn)

        for cat in cfg.categories:
            c = counts.get(cat.id, 0)
            btn = QPushButton(f"●  {cat.name}  ({c})")
            btn.setObjectName("CategoryButton")
            btn.setProperty("active", self._selected_category_id == cat.id)
            btn.setStyleSheet(f"QPushButton#CategoryButton {{ border-left: 3px solid {cat.color}; }}")
            btn.clicked.connect(lambda _=False, cid=cat.id: self._select_category(cid))
            btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            btn.customContextMenuRequested.connect(
                lambda pos, b=btn, category=cat: self._open_category_menu(b.mapToGlobal(pos), category)
            )
            self._cat_layout.insertWidget(self._cat_layout.count() - 1, btn)

    def _select_category(self, category_id: Optional[str]) -> None:
        self._selected_category_id = category_id
        self._switch_page(0)
        self._rebuild_sidebar_categories()
        self._rebuild_sound_grid()

    def _open_category_menu(self, global_pos, category: CategoryItem) -> None:
        menu = QMenu(self)
        act_del = menu.addAction(f"🗑 Hapus Kategori '{category.name}'")
        act_del.setEnabled(len(self._cfg_mgr.config.categories) > 1)
        if menu.exec(global_pos) == act_del:
            reply = QMessageBox.question(
                self,
                "Hapus Kategori",
                f"Hapus kategori '{category.name}'?\n"
                "Suara di kategori ini akan dipindahkan ke kategori pertama.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                try:
                    self._cfg_mgr.delete_category(category.id)
                    if self._selected_category_id == category.id:
                        self._selected_category_id = None
                    self._rebuild_sidebar_categories()
                    self._rebuild_sound_grid()
                    self._hotkeys_view.refresh()
                except ValueError as exc:
                    QMessageBox.warning(self, "Tidak Dapat Menghapus", str(exc))

    def _open_add_category_dialog(self) -> None:
        dlg = AddCategoryDialog(self)
        if dlg.exec():
            name, color = dlg.get_result()
            try:
                self._cfg_mgr.add_category(name, color)
                self._rebuild_sidebar_categories()
            except ValueError as exc:
                QMessageBox.warning(self, "Gagal Menambah Kategori", str(exc))

    # --- Soundboard Grid ---

    def _compute_grid_columns(self) -> int:
        width = max(400, self._grid_scroll.viewport().width())
        return max(1, min(6, width // 225))

    def _rebuild_sound_grid(self) -> None:
        while self._grid_layout.count():
            item = self._grid_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._cards.clear()

        cfg = self._cfg_mgr.config
        cat_map = {c.id: c for c in cfg.categories}
        default_cat = cfg.categories[0]

        filtered = []
        q = self._search_text.strip().lower()
        for s in cfg.sounds:
            if self._selected_category_id and s.category_id != self._selected_category_id:
                continue
            if q and (q not in s.name.lower() and q not in s.hotkey.lower()):
                continue
            filtered.append(s)

        if self._selected_category_id and self._selected_category_id in cat_map:
            self._grid_title_lbl.setText(cat_map[self._selected_category_id].name)
        else:
            self._grid_title_lbl.setText("Semua Suara")
        self._grid_count_lbl.setText(f"({len(filtered)} suara)")

        if not filtered:
            empty = QLabel(
                "Belum ada suara di sini.\n"
                "Klik '+ Tambah Suara' atau drag & drop file MP3 / WAV / OGG ke jendela ini."
            )
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet("color: #7d879b; font-size: 13px; padding: 48px;")
            self._grid_layout.addWidget(empty, 0, 0)
            return

        cols = self._compute_grid_columns()
        self._last_grid_cols = cols

        for idx, sound in enumerate(filtered):
            cat = cat_map.get(sound.category_id, default_cat)
            card = SoundCard(
                sound,
                cat,
                is_playing=(sound.id in self._active_sound_ids),
            )
            card.play_requested.connect(self._play_sound_by_id)
            card.stop_requested.connect(self._audio.stop_sound)
            card.loop_toggled.connect(self._on_sound_loop_toggled)
            card.volume_changed.connect(self._audio.update_sound_volume)
            card.volume_committed.connect(self._on_sound_volume_committed)
            card.edit_requested.connect(self._open_edit_sound_dialog)
            card.delete_requested.connect(self._delete_sound_by_id)

            row, col = divmod(idx, cols)
            self._grid_layout.addWidget(card, row, col)
            self._cards[sound.id] = card

        for c in range(cols):
            self._grid_layout.setColumnStretch(c, 1)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if hasattr(self, "_grid_scroll") and self._cards:
            cols = self._compute_grid_columns()
            if cols != self._last_grid_cols:
                self._rebuild_sound_grid()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_grid_scroll") and self._cards:
            cols = self._compute_grid_columns()
            if cols != self._last_grid_cols:
                self._rebuild_sound_grid()

    # --- Sound CRUD ---

    def _open_add_sound_dialog(self, initial_file: str = "") -> None:
        dlg = SoundEditorDialog(
            self._cfg_mgr.config.categories,
            initial_file_path=initial_file,
            default_category_id=self._selected_category_id,
            conflict_checker=lambda hk, ex: self._cfg_mgr.find_hotkey_conflict(hk, exclude_sound_id=ex),
            on_suspend_hotkeys=self._hotkeys.set_suspended,
            on_preview_clip=lambda p, st, dur, vol: self._audio.play_clip_preview(p, st, dur, vol),
            on_stop_preview=self._audio.stop_clip_preview,
            on_get_preview_pos=self._audio.get_clip_preview_position,
            parent=self,
        )
        if dlg.exec():
            data = dlg.get_result()
            try:
                added = self._cfg_mgr.add_sound(
                    data["file_path"],
                    data["name"],
                    data["category_id"],
                    hotkey=data["hotkey"],
                    volume=data["volume"],
                    loop=data["loop"],
                    start_sec=data.get("start_sec", 0.0),
                    duration_sec=data.get("duration_sec"),
                )
                self._audio.prewarm_files_async([self._cfg_mgr.resolve_sound_file(added)])
                self._rebuild_sidebar_categories()
                self._rebuild_sound_grid()
                self._hotkeys_view.refresh()
                self._sync_hotkey_bindings()
            except Exception as exc:
                QMessageBox.critical(self, "Gagal Menambah Suara", str(exc))

    def _open_edit_sound_dialog(self, sound_id: str) -> None:
        sound = self._cfg_mgr.get_sound(sound_id)
        if not sound:
            return
        resolved = self._cfg_mgr.resolve_sound_file(sound)
        dlg = SoundEditorDialog(
            self._cfg_mgr.config.categories,
            existing=sound,
            initial_file_path=str(resolved) if resolved.exists() else "",
            conflict_checker=lambda hk, ex: self._cfg_mgr.find_hotkey_conflict(hk, exclude_sound_id=ex),
            on_suspend_hotkeys=self._hotkeys.set_suspended,
            on_preview_clip=lambda p, st, dur, vol: self._audio.play_clip_preview(p, st, dur, vol),
            on_stop_preview=self._audio.stop_clip_preview,
            on_get_preview_pos=self._audio.get_clip_preview_position,
            parent=self,
        )
        if dlg.exec():
            data = dlg.get_result()
            try:
                self._cfg_mgr.update_sound(
                    sound_id,
                    name=data["name"],
                    category_id=data["category_id"],
                    hotkey=data["hotkey"],
                    volume=data["volume"],
                    loop=data["loop"],
                )
                self._audio.update_sound_volume(sound_id, data["volume"])
                self._audio.update_sound_loop(sound_id, data["loop"])
                self._rebuild_sidebar_categories()
                self._rebuild_sound_grid()
                self._hotkeys_view.refresh()
                self._sync_hotkey_bindings()
            except Exception as exc:
                QMessageBox.critical(self, "Gagal Menyimpan Perubahan", str(exc))

    def _delete_sound_by_id(self, sound_id: str) -> None:
        sound = self._cfg_mgr.get_sound(sound_id)
        if not sound:
            return
        reply = QMessageBox.question(
            self,
            "Hapus Suara",
            f"Hapus suara '{sound.name}' dari soundboard?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._audio.stop_sound(sound_id)
        self._cfg_mgr.delete_sound(sound_id, remove_local_file=True)
        self._rebuild_sidebar_categories()
        self._rebuild_sound_grid()
        self._hotkeys_view.refresh()
        self._sync_hotkey_bindings()

    # --- Drag & Drop Audio Files ---

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in SUPPORTED_EXTENSIONS:
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        files = [
            url.toLocalFile()
            for url in event.mimeData().urls()
            if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower() in SUPPORTED_EXTENSIONS
        ]
        if not files:
            return
        if len(files) == 1:
            self._open_add_sound_dialog(initial_file=files[0])
            return

        # Bulk import multiple dropped files into current/default category
        cat_id = self._selected_category_id or self._cfg_mgr.config.categories[0].id
        added = 0
        errors: list[str] = []
        for path in files:
            try:
                self._cfg_mgr.add_sound(
                    path,
                    Path(path).stem.replace("_", " ").strip(),
                    cat_id,
                )
                added += 1
            except Exception as exc:
                errors.append(f"{Path(path).name}: {exc}")

        if added:
            self._rebuild_sidebar_categories()
            self._rebuild_sound_grid()
            self._hotkeys_view.refresh()
        if errors:
            QMessageBox.warning(self, "Sebagian File Gagal Ditambahkan", "\n".join(errors[:5]))

    # --- Playback & Controls ---

    def _play_sound_by_id(self, sound_id: str) -> None:
        sound = self._cfg_mgr.get_sound(sound_id)
        if not sound:
            return
        resolved = self._cfg_mgr.resolve_sound_file(sound)
        self._audio.play_sound(
            sound.id,
            resolved,
            volume=sound.volume,
            loop=sound.loop,
            overlap_same=self._cfg_mgr.config.overlap_same_sound,
        )

    def _on_sound_loop_toggled(self, sound_id: str, loop: bool) -> None:
        self._audio.update_sound_loop(sound_id, loop)
        self._cfg_mgr.update_sound(sound_id, loop=loop)
        self._refresh_sound_lookup()

    def _on_sound_volume_committed(self, sound_id: str, volume: float) -> None:
        self._cfg_mgr.update_sound(sound_id, volume=volume)
        self._refresh_sound_lookup()

    def _on_master_volume_changed(self, value: int) -> None:
        vol = value / 100.0
        self._master_pct_lbl.setText(f"{value}%")
        self._cfg_mgr.config.master_volume = vol
        self._audio.set_master_volume(vol)

    def _on_mute_toggled(self, muted: bool) -> None:
        self._cfg_mgr.config.muted = muted
        self._audio.set_muted(muted)
        self._cfg_mgr.save()
        self._update_mute_icon(muted)

    def _update_mute_icon(self, muted: bool) -> None:
        self._mute_btn.setText("🔇" if muted else "🔊")

    def _on_mic_volume_changed(self, value: int) -> None:
        vol = value / 100.0
        self._mic_pct_lbl.setText(f"{value}%")
        self._cfg_mgr.config.mic_volume = vol
        self._mic_vol.set_volume(vol)

    def _on_mic_mute_toggled(self, muted: bool) -> None:
        self._cfg_mgr.config.mic_muted = muted
        self._mic_vol.set_muted(muted)
        self._cfg_mgr.save()
        self._update_mic_mute_icon(muted)

    def _update_mic_mute_icon(self, muted: bool) -> None:
        self._mic_mute_btn.setText("🔇" if muted else "🎤")

    def _on_search_changed(self, text: str) -> None:
        self._search_text = text
        self._rebuild_sound_grid()

    # --- Thread-safe Signal Handlers ---

    def _on_active_sounds_changed(self, active_ids: set[str]) -> None:
        self._active_sound_ids = set(active_ids)
        for sid, card in self._cards.items():
            card.set_playing(sid in self._active_sound_ids)

        count = len(self._active_sound_ids)
        if count > 0:
            self._stop_all_btn.setText(f"■ Stop All ({count})")
            self._sb_active_pill.setText(f"▶ {count} Suara Aktif")
            self._sb_active_pill.setObjectName("StatusPillOk")
        else:
            self._stop_all_btn.setText("■ Stop All")
            self._sb_active_pill.setText("Idle (0% Audio CPU)")
            self._sb_active_pill.setObjectName("StatusPillNeutral")
        self._sb_active_pill.style().unpolish(self._sb_active_pill)
        self._sb_active_pill.style().polish(self._sb_active_pill)

    def _on_audio_error(self, message: str) -> None:
        QMessageBox.warning(self, "Error Audio", message)

    def _refresh_sound_lookup(self) -> None:
        snap: dict[str, tuple[Path, float, bool]] = {}
        for s in self._cfg_mgr.config.sounds:
            snap[s.id] = (self._cfg_mgr.resolve_sound_file(s), s.volume, s.loop)
        with self._sound_lookup_lock:
            self._sound_lookup = snap

    def _prewarm_short_sounds(self) -> None:
        paths = [self._cfg_mgr.resolve_sound_file(s) for s in self._cfg_mgr.config.sounds]
        self._audio.prewarm_files_async(paths)

    def _stop_all_audio(self) -> None:
        self._audio.stop_all()
        if hasattr(self, "_youtube_bar"):
            self._youtube_bar.stop_from_external()

    def _on_hotkey_direct(self, action_id: str) -> None:
        """Execute hotkey audio trigger directly on the pynput thread (bypasses Qt queue)."""
        if action_id == STOP_ALL_ACTION:
            self._audio.stop_all()
            return
        with self._sound_lookup_lock:
            entry = self._sound_lookup.get(action_id)
        if entry is None:
            return
        resolved, vol, loop = entry
        self._audio.play_sound(
            action_id,
            resolved,
            volume=vol,
            loop=loop,
            overlap_same=self._cfg_mgr.config.overlap_same_sound,
        )

    # --- Hotkey Sync ---

    def _sync_hotkey_bindings(self) -> None:
        self._refresh_sound_lookup()
        cfg = self._cfg_mgr.config
        bindings: dict[str, str] = {}
        if cfg.stop_all_hotkey:
            bindings[cfg.stop_all_hotkey] = STOP_ALL_ACTION
            self._stop_all_btn.setToolTip(f"Hentikan semua suara ({cfg.stop_all_hotkey})")
        else:
            self._stop_all_btn.setToolTip("Hentikan semua suara")

        for s in cfg.sounds:
            if s.hotkey:
                bindings[s.hotkey] = s.id
        self._hotkeys.update_bindings(bindings)

    def _on_hotkeys_updated(self) -> None:
        self._sync_hotkey_bindings()
        self._rebuild_sound_grid()

    # --- Audio Devices & Config Restore ---

    def _refresh_audio_devices(self, *, reinit_backend: bool) -> None:
        if reinit_backend:
            self._audio.refresh_audio_backend()

        status = get_audio_environment_status()
        self._env_status = status
        cfg = self._cfg_mgr.config
        chosen_out = resolve_output_device(
            cfg.output_device_name,
            cfg.output_hostapi,
            devices=status.output_devices,
            prefer_voicemeeter_when_running=(self._vm_connector.state == ConnectionState.CONNECTED),
        )
        chosen_in = resolve_input_device(
            cfg.input_device_name,
            cfg.input_hostapi,
            devices=status.input_devices,
        )
        self._active_input_device = chosen_in
        self._audio.set_output_device(chosen_out)
        self._audio_view.update_environment(status, chosen_out, chosen_in)
        self._settings_view.update_output_devices(status.output_devices, chosen_out)
        self._update_bottom_status_bar(status, chosen_out, chosen_in)

    def _on_output_device_selected(self, device: AudioDeviceInfo) -> None:
        self._cfg_mgr.config.output_device_name = device.name
        self._cfg_mgr.config.output_hostapi = device.hostapi
        self._cfg_mgr.save()
        self._audio.set_output_device(device)
        self._prewarm_short_sounds()
        if self._env_status is not None:
            self._audio_view.update_environment(self._env_status, device, self._active_input_device)
            self._settings_view.update_output_devices(self._env_status.output_devices, device)
            self._update_bottom_status_bar(self._env_status, device, self._active_input_device)

    def _on_input_device_selected(self, device: AudioDeviceInfo) -> None:
        self._active_input_device = device
        self._cfg_mgr.config.input_device_name = device.name
        self._cfg_mgr.config.input_hostapi = device.hostapi
        self._cfg_mgr.save()
        if self._env_status is not None:
            self._update_bottom_status_bar(self._env_status, self._audio.current_device, device)

    # --- VoiceMeeter Auto-Connect Lifecycle ---

    def _run_startup_auto_connect(self) -> None:
        self._manual_connect_requested = False
        self._vm_connector.connect_voicemeeter(
            auto_launch=True,
            preferred_device_name=self._cfg_mgr.config.output_device_name,
        )

    def _on_user_connect_voicemeeter(self) -> None:
        self._manual_connect_requested = True
        self._vm_connector.connect_voicemeeter(
            auto_launch=True,
            preferred_device_name=self._cfg_mgr.config.output_device_name,
        )

    def _on_user_reconnect_voicemeeter(self) -> None:
        self._manual_connect_requested = True
        self._audio.refresh_audio_backend()
        self._vm_connector.reconnect(
            preferred_device_name=self._cfg_mgr.config.output_device_name,
        )

    def _on_vm_state_changed(self, state_str: str, detail: str) -> None:
        self._audio_view.update_connection_state(state_str, detail)
        self._settings_view.update_connection_state(state_str, detail)

        if state_str == ConnectionState.CONNECTED.value:
            self._style_pill(self._sb_vm_pill, "VM: Connected", "StatusPillOk")
            self._sb_reconnect_btn.setVisible(False)
            if hasattr(self, "_tray_connect_act"):
                self._tray_connect_act.setText("Reconnect VoiceMeeter")
        elif state_str == ConnectionState.CONNECTING.value:
            self._style_pill(self._sb_vm_pill, "VM: Connecting...", "StatusPillInfo")
            self._sb_reconnect_btn.setVisible(False)
            if hasattr(self, "_tray_connect_act"):
                self._tray_connect_act.setText("Connecting VoiceMeeter...")
        else:
            self._style_pill(self._sb_vm_pill, "VM: Disconnected", "StatusPillError")
            self._sb_reconnect_btn.setVisible(True)
            if hasattr(self, "_tray_connect_act"):
                self._tray_connect_act.setText("Connect VoiceMeeter")

        self._sb_vm_pill.setToolTip(detail)
        if hasattr(self, "_tray_icon") and self._tray_icon is not None:
            self._tray_icon.setToolTip(f"{APP_NAME} — VoiceMeeter: {state_str}")

    def _on_vm_connected_ready(
        self,
        status: AudioEnvironmentStatus,
        vm_device: AudioDeviceInfo,
    ) -> None:
        self._env_status = status
        # Route Farhan Soundboard output to VoiceMeeter virtual playback device (NEVER alters Windows default!)
        self._cfg_mgr.config.output_device_name = vm_device.name
        self._cfg_mgr.config.output_hostapi = vm_device.hostapi
        self._cfg_mgr.save()
        self._audio.set_output_device(vm_device)
        self._prewarm_short_sounds()

        chosen_in = resolve_input_device(
            self._cfg_mgr.config.input_device_name,
            self._cfg_mgr.config.input_hostapi,
            devices=status.input_devices,
        )
        self._active_input_device = chosen_in
        self._audio_view.update_environment(status, vm_device, chosen_in)
        self._settings_view.update_output_devices(status.output_devices, vm_device)
        self._update_bottom_status_bar(status, vm_device, chosen_in)

    def _on_vm_disconnected(self, detail: str) -> None:
        # Fallback cleanly to a physical speaker/headset so soundboard stays usable immediately
        status = get_audio_environment_status()
        self._env_status = status
        fallback_out = resolve_output_device(
            "",
            "",
            devices=status.output_devices,
            prefer_voicemeeter_when_running=False,
        )
        if fallback_out is not None:
            self._audio.set_output_device(fallback_out)
            self._prewarm_short_sounds()
            self._audio_view.update_environment(status, fallback_out, self._active_input_device)
            self._settings_view.update_output_devices(status.output_devices, fallback_out)
            self._update_bottom_status_bar(status, fallback_out, self._active_input_device)

    def _on_vm_not_installed(self, detail: str) -> None:
        # Ensure normal speaker/headset playback remains active & show clear notice
        self._on_vm_disconnected(detail)
        if self._manual_connect_requested or self.isVisible():
            QMessageBox.information(
                self,
                "VoiceMeeter Banana Belum Terinstal",
                f"{detail}\n\n"
                "Anda dapat memasang VoiceMeeter Banana atau memilih lokasi executable secara manual di menu Settings.",
            )
        self._manual_connect_requested = False

    def _on_buffer_size_changed(self, blocksize: int) -> None:
        self._cfg_mgr.config.buffer_blocksize = blocksize
        self._cfg_mgr.save()
        self._audio.set_blocksize(blocksize)

    def _on_overlap_changed(self, overlap: bool) -> None:
        self._cfg_mgr.config.overlap_same_sound = overlap
        self._cfg_mgr.save()

    def _on_config_restored(self) -> None:
        self._audio.stop_all()
        cfg = self._cfg_mgr.config
        self._master_slider.blockSignals(True)
        self._master_slider.setValue(int(round(cfg.master_volume * 100)))
        self._master_slider.blockSignals(False)
        self._master_pct_lbl.setText(f"{int(round(cfg.master_volume * 100))}%")
        self._mute_btn.blockSignals(True)
        self._mute_btn.setChecked(cfg.muted)
        self._mute_btn.blockSignals(False)
        self._update_mute_icon(cfg.muted)
        self._mic_slider.blockSignals(True)
        self._mic_slider.setValue(int(round(cfg.mic_volume * 100)))
        self._mic_slider.blockSignals(False)
        self._mic_pct_lbl.setText(f"{int(round(cfg.mic_volume * 100))}%")
        self._mic_mute_btn.blockSignals(True)
        self._mic_mute_btn.setChecked(cfg.mic_muted)
        self._mic_mute_btn.blockSignals(False)
        self._update_mic_mute_icon(cfg.mic_muted)
        self._audio.set_master_volume(cfg.master_volume)
        self._audio.set_muted(cfg.muted)
        self._audio.set_blocksize(cfg.buffer_blocksize)
        self._selected_category_id = None
        self._vm_connector.set_manual_exe_path(cfg.voicemeeter_exe_path)
        self._settings_view.sync_from_config()
        self._refresh_audio_devices(reinit_backend=False)
        self._rebuild_sidebar_categories()
        self._rebuild_sound_grid()
        self._hotkeys_view.refresh()
        self._sync_hotkey_bindings()
        self._prewarm_short_sounds()

    def _update_bottom_status_bar(
        self,
        status: AudioEnvironmentStatus,
        active_device: Optional[AudioDeviceInfo],
        active_input: Optional[AudioDeviceInfo],
    ) -> None:
        if active_device:
            if active_device.is_recommended_soundboard_output or active_device.is_voicemeeter:
                prefix = "Output [VoiceMeeter]: "
            elif active_device.is_vbcable:
                prefix = "Output [VB-CABLE]: "
            else:
                prefix = "Output: "
            self._sb_output_btn.setText(f"🔊 {prefix}{active_device.name}")
        else:
            self._sb_output_btn.setText("⚠ Output: Tidak ditemukan")

        if active_input:
            short_mic = active_input.name[:28] + ("…" if len(active_input.name) > 28 else "")
            self._style_pill(self._sb_mic_pill, f"🎤 {short_mic}", "StatusPillNeutral")
        else:
            self._style_pill(self._sb_mic_pill, "🎤 Mic: Tidak Ada", "StatusPillWarn")

    def _style_pill(self, lbl: QLabel, text: str, style_id: str) -> None:
        lbl.setText(text)
        lbl.setObjectName(style_id)
        lbl.style().unpolish(lbl)
        lbl.style().polish(lbl)

    # --- System Tray & Single-Instance Restore ---

    def _setup_system_tray(self) -> None:
        self._tray_icon: Optional[QSystemTrayIcon] = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return

        tray = QSystemTrayIcon(self.windowIcon(), self)
        tray.setToolTip(APP_NAME)

        menu = QMenu()
        act_show = QAction("Show EF-soundboard", menu)
        bold_font = QFont(act_show.font())
        bold_font.setBold(True)
        act_show.setFont(bold_font)
        act_show.triggered.connect(self.show_from_tray)
        menu.addAction(act_show)

        act_stop = QAction("Stop All Sounds", menu)
        act_stop.triggered.connect(self._stop_all_audio)
        menu.addAction(act_stop)

        self._tray_connect_act = QAction("Connect VoiceMeeter", menu)
        self._tray_connect_act.triggered.connect(self._on_user_reconnect_voicemeeter)
        menu.addAction(self._tray_connect_act)

        menu.addSeparator()

        act_exit = QAction("Exit", menu)
        act_exit.triggered.connect(self.exit_application)
        menu.addAction(act_exit)

        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self._tray_menu = menu
        self._tray_icon = tray

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.show_from_tray()

    def _hide_to_tray(self) -> None:
        if self._tray_icon is None or not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.hide()
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            self._tray_icon.showMessage(
                APP_NAME,
                "Aplikasi berjalan di System Tray. Klik dua kali ikon tray untuk membuka kembali, atau klik kanan → Exit untuk keluar.",
                QSystemTrayIcon.MessageIcon.Information,
                2500,
            )

    def show_from_tray(self) -> None:
        """Restore the existing window cleanly without spawning a new instance."""
        state = self.windowState()
        if state & Qt.WindowState.WindowMinimized:
            self.setWindowState((state & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive)
        self.show()
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if (
            event.type() == QEvent.Type.WindowStateChange
            and self.isMinimized()
            and self._cfg_mgr.config.minimize_to_tray
            and self._tray_icon is not None
        ):
            QTimer.singleShot(0, self._hide_to_tray)

    def nativeEvent(self, eventType, message):
        """Listen for single-instance wake-up broadcast from a second launch attempt."""
        if self._show_window_msg_id and eventType in (b"windows_generic_MSG", "windows_generic_MSG"):
            try:
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == self._show_window_msg_id:
                    QTimer.singleShot(0, self.show_from_tray)
                    return True, 0
            except Exception:
                pass
        return super().nativeEvent(eventType, message)

    def exit_application(self) -> None:
        """Fully terminate the application (called from Tray -> Exit)."""
        self._really_quit = True
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    # --- Clean Shutdown ---

    def closeEvent(self, event) -> None:
        if (
            not self._really_quit
            and self._cfg_mgr.config.minimize_to_tray
            and self._tray_icon is not None
            and QSystemTrayIcon.isSystemTrayAvailable()
        ):
            event.ignore()
            self._hide_to_tray()
            return

        try:
            self._vm_connector.shutdown()
        except Exception:
            pass
        try:
            self._mic_vol.shutdown()
        except Exception:
            pass
        try:
            self._hotkeys.stop()
        except Exception:
            pass
        try:
            self._audio.shutdown()
        except Exception:
            pass
        try:
            if self._tray_icon is not None:
                self._tray_icon.hide()
        except Exception:
            pass
        try:
            self._cfg_mgr.save()
        except Exception:
            pass
        super().closeEvent(event)
        app = QApplication.instance()
        if app is not None:
            app.quit()
