"""Dedicated Global Hotkey management page."""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..config_manager import ConfigManager
from .dialogs import SingleHotkeyDialog


class HotkeysView(QWidget):
    """Page to inspect, assign, change, and clear all global hotkeys."""

    hotkeys_updated = Signal()

    def __init__(
        self,
        config_manager: ConfigManager,
        on_suspend_hotkeys: Callable[[bool], None],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._cfg_mgr = config_manager
        self._on_suspend = on_suspend_hotkeys
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(14)

        header = QLabel("Pengaturan Global Hotkey")
        header.setStyleSheet("font-size: 18px; font-weight: 700;")
        root.addWidget(header)

        desc = QLabel(
            "Hotkey bekerja secara global meskipun aplikasi berada di background saat bermain game atau menggunakan Discord. "
            "Sistem otomatis mencegah bentrok antar hotkey."
        )
        desc.setWordWrap(True)
        desc.setStyleSheet("color: #9aa5ba; font-size: 12px;")
        root.addWidget(desc)

        # Global Stop All Hotkey Card
        stop_card = QFrame()
        stop_card.setObjectName("PanelCard")
        stop_lay = QHBoxLayout(stop_card)
        stop_lay.setContentsMargins(14, 12, 14, 12)

        stop_info = QVBoxLayout()
        stop_title = QLabel("Hotkey Global: Stop All")
        stop_title.setStyleSheet("font-size: 14px; font-weight: 700;")
        stop_sub = QLabel("Hentikan semua suara soundboard yang sedang diputar secara instan.")
        stop_sub.setStyleSheet("color: #8f9bb0; font-size: 12px;")
        stop_info.addWidget(stop_title)
        stop_info.addWidget(stop_sub)
        stop_lay.addLayout(stop_info, 1)

        self._stop_hk_badge = QLabel("-")
        self._stop_hk_badge.setObjectName("HotkeyBadge")
        stop_lay.addWidget(self._stop_hk_badge)

        edit_stop_btn = QPushButton("Ubah Hotkey")
        edit_stop_btn.clicked.connect(self._edit_stop_all_hotkey)
        stop_lay.addWidget(edit_stop_btn)

        clear_stop_btn = QPushButton("Hapus")
        clear_stop_btn.clicked.connect(self._clear_stop_all_hotkey)
        stop_lay.addWidget(clear_stop_btn)

        root.addWidget(stop_card)

        # Sound Hotkeys Table
        self._table = QTableWidget(0, 4)
        self._table.setHorizontalHeaderLabels(["Nama Suara", "Kategori", "Hotkey Aktif", "Aksi"])
        self._table.verticalHeader().setVisible(False)
        self._table.setAlternatingRowColors(True)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self._table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self._table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self._table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(3, 185)
        root.addWidget(self._table, 1)

        tip = QLabel(
            "Tips: Jika sebuah game dijalankan dengan hak 'Run as Administrator', jalankan EF-soundboard "
            "sebagai Administrator agar Windows mengizinkan hotkey global tetap terbaca di dalam game tersebut."
        )
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #7d879b; font-size: 11px;")
        root.addWidget(tip)

    def refresh(self) -> None:
        cfg = self._cfg_mgr.config
        self._stop_hk_badge.setText(cfg.stop_all_hotkey or "Tidak diset")

        cat_map = {c.id: c for c in cfg.categories}
        self._table.setRowCount(len(cfg.sounds))
        for row, sound in enumerate(cfg.sounds):
            self._table.setRowHeight(row, 42)
            name_item = QTableWidgetItem(sound.name)
            cat = cat_map.get(sound.category_id)
            cat_item = QTableWidgetItem(cat.name if cat else sound.category_id)
            hk_item = QTableWidgetItem(sound.hotkey if sound.hotkey else "—")
            hk_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

            self._table.setItem(row, 0, name_item)
            self._table.setItem(row, 1, cat_item)
            self._table.setItem(row, 2, hk_item)

            action_cell = QWidget()
            act_lay = QHBoxLayout(action_cell)
            act_lay.setContentsMargins(6, 4, 6, 4)
            act_lay.setSpacing(6)

            btn_set = QPushButton("Ubah")
            btn_set.clicked.connect(lambda _=False, sid=sound.id: self._edit_sound_hotkey(sid))
            btn_clear = QPushButton("Hapus")
            btn_clear.setEnabled(bool(sound.hotkey))
            btn_clear.clicked.connect(lambda _=False, sid=sound.id: self._clear_sound_hotkey(sid))

            act_lay.addWidget(btn_set)
            act_lay.addWidget(btn_clear)
            self._table.setCellWidget(row, 3, action_cell)

    def _edit_stop_all_hotkey(self) -> None:
        dlg = SingleHotkeyDialog(
            "Stop All",
            self._cfg_mgr.config.stop_all_hotkey,
            conflict_checker=lambda hk: self._cfg_mgr.find_hotkey_conflict(hk, exclude_stop_all=True),
            on_suspend_hotkeys=self._on_suspend,
            parent=self,
        )
        if dlg.exec():
            try:
                self._cfg_mgr.set_stop_all_hotkey(dlg.selected_hotkey)
                self.refresh()
                self.hotkeys_updated.emit()
            except ValueError as exc:
                QMessageBox.warning(self, "Gagal Menyimpan", str(exc))

    def _clear_stop_all_hotkey(self) -> None:
        self._cfg_mgr.set_stop_all_hotkey("")
        self.refresh()
        self.hotkeys_updated.emit()

    def _edit_sound_hotkey(self, sound_id: str) -> None:
        sound = self._cfg_mgr.get_sound(sound_id)
        if not sound:
            return
        dlg = SingleHotkeyDialog(
            sound.name,
            sound.hotkey,
            conflict_checker=lambda hk: self._cfg_mgr.find_hotkey_conflict(hk, exclude_sound_id=sound_id),
            on_suspend_hotkeys=self._on_suspend,
            parent=self,
        )
        if dlg.exec():
            try:
                self._cfg_mgr.update_sound(sound_id, hotkey=dlg.selected_hotkey)
                self.refresh()
                self.hotkeys_updated.emit()
            except ValueError as exc:
                QMessageBox.warning(self, "Gagal Menyimpan", str(exc))

    def _clear_sound_hotkey(self, sound_id: str) -> None:
        self._cfg_mgr.update_sound(sound_id, hotkey="")
        self.refresh()
        self.hotkeys_updated.emit()
