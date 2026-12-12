"""Individual Soundboard Grid Card widget."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
)

from ..models import CategoryItem, SoundItem


class SoundCard(QFrame):
    """Compact, responsive dark-mode tile representing one soundboard button."""

    play_requested = Signal(str)
    stop_requested = Signal(str)
    loop_toggled = Signal(str, bool)
    volume_changed = Signal(str, float)
    volume_committed = Signal(str, float)
    edit_requested = Signal(str)
    delete_requested = Signal(str)

    def __init__(
        self,
        sound: SoundItem,
        category: CategoryItem,
        is_playing: bool = False,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.sound = sound
        self.category = category
        self._is_playing = is_playing

        self.setObjectName("SoundCard")
        self.setProperty("playing", is_playing)
        self.setMinimumSize(195, 134)
        self.setMaximumHeight(148)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._build_ui()
        self.set_playing(is_playing)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Category color bar along top edge
        self._accent_bar = QFrame()
        self._accent_bar.setFixedHeight(4)
        self._accent_bar.setStyleSheet(
            f"background-color: {self.category.color}; "
            "border-top-left-radius: 8px; border-top-right-radius: 8px;"
        )
        root.addWidget(self._accent_bar)

        body = QVBoxLayout()
        body.setContentsMargins(11, 8, 11, 9)
        body.setSpacing(6)
        root.addLayout(body)

        # Top row: category tag + playing badge + menu button
        top_row = QHBoxLayout()
        top_row.setSpacing(6)

        cat_lbl = QLabel(self.category.name)
        cat_lbl.setStyleSheet(
            f"color: {self.category.color}; font-size: 11px; font-weight: 700;"
        )
        top_row.addWidget(cat_lbl)

        self._playing_badge = QLabel("PLAYING")
        self._playing_badge.setObjectName("PlayingBadge")
        self._playing_badge.setVisible(self._is_playing)
        top_row.addWidget(self._playing_badge)

        top_row.addStretch()

        self._menu_btn = QPushButton("⋮")
        self._menu_btn.setObjectName("SmallIconButton")
        self._menu_btn.setFixedSize(26, 22)
        self._menu_btn.setStyleSheet("padding: 0px; font-size: 14px;")
        self._menu_btn.setToolTip("Edit / Hapus Sound")
        self._menu_btn.setCursor(Qt.CursorShape.ArrowCursor)
        self._menu_btn.clicked.connect(self._open_context_menu)
        top_row.addWidget(self._menu_btn)
        body.addLayout(top_row)

        # Middle: Sound title + hotkey pill (clickable area plays the sound)
        mid_row = QHBoxLayout()
        mid_row.setSpacing(6)

        self._name_label = QLabel(self.sound.name)
        self._name_label.setStyleSheet("font-size: 14px; font-weight: 700; color: #f4f7fc;")
        self._name_label.setWordWrap(False)
        self._name_label.setToolTip(f"Klik untuk memutar: {self.sound.name}")
        mid_row.addWidget(self._name_label, 1)

        if self.sound.hotkey:
            hk = QLabel(self.sound.hotkey)
            hk.setObjectName("HotkeyBadge")
            hk.setToolTip(f"Global Hotkey: {self.sound.hotkey}")
            mid_row.addWidget(hk)

        body.addLayout(mid_row)
        body.addStretch()

        # Bottom controls: Stop Individual | Loop Toggle | Volume Slider + %
        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(6)

        self._stop_btn = QPushButton("■")
        self._stop_btn.setObjectName("StopCardButton")
        self._stop_btn.setFixedSize(28, 24)
        self._stop_btn.setToolTip("Stop suara ini")
        self._stop_btn.setCursor(Qt.CursorShape.ArrowCursor)
        self._stop_btn.clicked.connect(lambda: self.stop_requested.emit(self.sound.id))
        ctrl_row.addWidget(self._stop_btn)

        self._loop_btn = QPushButton("↻")
        self._loop_btn.setObjectName("LoopButton")
        self._loop_btn.setFixedSize(28, 24)
        self._loop_btn.setCheckable(True)
        self._loop_btn.setChecked(self.sound.loop)
        self._loop_btn.setProperty("looping", self.sound.loop)
        self._loop_btn.setToolTip("Toggle Loop (putar berulang)")
        self._loop_btn.setCursor(Qt.CursorShape.ArrowCursor)
        self._loop_btn.toggled.connect(self._on_loop_toggled)
        ctrl_row.addWidget(self._loop_btn)

        self._vol_slider = QSlider(Qt.Orientation.Horizontal)
        self._vol_slider.setRange(0, 150)
        self._vol_slider.setValue(int(round(self.sound.volume * 100)))
        self._vol_slider.setCursor(Qt.CursorShape.ArrowCursor)
        self._vol_slider.setToolTip("Volume suara (0% - 150%)")
        self._vol_slider.valueChanged.connect(self._on_volume_slider_changed)
        self._vol_slider.sliderReleased.connect(self._on_volume_released)
        ctrl_row.addWidget(self._vol_slider, 1)

        self._vol_lbl = QLabel(f"{int(round(self.sound.volume * 100))}%")
        self._vol_lbl.setFixedWidth(34)
        self._vol_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._vol_lbl.setStyleSheet("color: #9aa5ba; font-size: 11px;")
        ctrl_row.addWidget(self._vol_lbl)

        body.addLayout(ctrl_row)

    def set_playing(self, playing: bool) -> None:
        self._is_playing = playing
        self.setProperty("playing", playing)
        self._playing_badge.setVisible(playing)
        self._stop_btn.setEnabled(playing)
        self._stop_btn.setProperty("playing", playing)
        self.style().unpolish(self)
        self.style().polish(self)
        self._stop_btn.style().unpolish(self._stop_btn)
        self._stop_btn.style().polish(self._stop_btn)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.play_requested.emit(self.sound.id)
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._open_context_menu(event.globalPosition().toPoint())
            event.accept()
            return
        super().mousePressEvent(event)

    def _on_loop_toggled(self, checked: bool) -> None:
        self.sound.loop = checked
        self._loop_btn.setProperty("looping", checked)
        self._loop_btn.style().unpolish(self._loop_btn)
        self._loop_btn.style().polish(self._loop_btn)
        self.loop_toggled.emit(self.sound.id, checked)

    def _on_volume_slider_changed(self, value: int) -> None:
        self._vol_lbl.setText(f"{value}%")
        vol = value / 100.0
        self.sound.volume = vol
        self.volume_changed.emit(self.sound.id, vol)

    def _on_volume_released(self) -> None:
        self.volume_committed.emit(self.sound.id, self._vol_slider.value() / 100.0)

    def _open_context_menu(self, global_pos=None) -> None:
        menu = QMenu(self)
        act_play = menu.addAction("▶ Putar Suara")
        act_stop = menu.addAction("■ Stop Suara Ini")
        act_stop.setEnabled(self._is_playing)
        menu.addSeparator()
        act_edit = menu.addAction("✎ Edit / Ganti Nama / Hotkey")
        act_del = menu.addAction("🗑 Hapus Suara")

        pos = global_pos if global_pos is not None else self._menu_btn.mapToGlobal(
            self._menu_btn.rect().bottomLeft()
        )
        chosen = menu.exec(pos)
        if chosen == act_play:
            self.play_requested.emit(self.sound.id)
        elif chosen == act_stop:
            self.stop_requested.emit(self.sound.id)
        elif chosen == act_edit:
            self.edit_requested.emit(self.sound.id)
        elif chosen == act_del:
            self.delete_requested.emit(self.sound.id)
