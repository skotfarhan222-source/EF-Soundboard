"""Lightweight modern dark-mode stylesheet (zero animations, zero GPU effects)."""

DARK_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #111318;
    color: #eef1f6;
    font-family: "Segoe UI", Arial, sans-serif;
    font-size: 13px;
}

QWidget {
    color: #eef1f6;
    font-family: "Segoe UI", Arial, sans-serif;
}

/* Sidebar */
QFrame#Sidebar {
    background-color: #161922;
    border-right: 1px solid #242938;
}

QLabel#AppTitle {
    font-size: 16px;
    font-weight: 700;
    color: #ffffff;
}

QLabel#AppSubtitle {
    font-size: 11px;
    color: #8b95a8;
}

QLabel#SectionLabel {
    font-size: 11px;
    font-weight: 700;
    color: #7d879b;
    letter-spacing: 0.8px;
    padding: 6px 4px 2px 4px;
}

QPushButton#NavButton {
    text-align: left;
    padding: 9px 12px;
    border: 1px solid transparent;
    border-radius: 7px;
    background-color: transparent;
    color: #c5cddb;
    font-size: 13px;
    font-weight: 600;
}

QPushButton#NavButton:hover {
    background-color: #1f2433;
    color: #ffffff;
}

QPushButton#NavButton[active="true"] {
    background-color: #232b42;
    border: 1px solid #3c4d7a;
    color: #ffffff;
}

QPushButton#CategoryButton {
    text-align: left;
    padding: 7px 10px;
    border: 1px solid transparent;
    border-radius: 6px;
    background-color: transparent;
    color: #c5cddb;
    font-size: 12px;
}

QPushButton#CategoryButton:hover {
    background-color: #1f2433;
    color: #ffffff;
}

QPushButton#CategoryButton[active="true"] {
    background-color: #212737;
    border: 1px solid #353f59;
    color: #ffffff;
    font-weight: 600;
}

/* Top bar */
QFrame#TopBar {
    background-color: #161922;
    border-bottom: 1px solid #242938;
}

/* Status bar */
QFrame#BottomStatusBar {
    background-color: #141720;
    border-top: 1px solid #242938;
}

/* Inputs */
QLineEdit, QComboBox, QSpinBox {
    background-color: #1c202c;
    border: 1px solid #2c3347;
    border-radius: 6px;
    padding: 6px 10px;
    color: #eef1f6;
    selection-background-color: #4f6ef7;
}

QLineEdit:focus, QComboBox:focus {
    border: 1px solid #6c8cff;
}

QComboBox::drop-down {
    border: none;
    width: 24px;
}

QComboBox QAbstractItemView {
    background-color: #1c202c;
    border: 1px solid #353f59;
    color: #eef1f6;
    selection-background-color: #31406b;
}

/* Buttons */
QPushButton {
    background-color: #222736;
    border: 1px solid #30374c;
    border-radius: 6px;
    padding: 6px 12px;
    color: #eef1f6;
    font-weight: 600;
}

QPushButton:hover {
    background-color: #2b3245;
    border-color: #404b69;
}

QPushButton:pressed {
    background-color: #1c202d;
}

QPushButton:disabled {
    color: #5f687a;
    background-color: #191d27;
    border-color: #232836;
}

QPushButton#PrimaryButton {
    background-color: #4f6ef7;
    border: 1px solid #6380ff;
    color: #ffffff;
}

QPushButton#PrimaryButton:hover {
    background-color: #5f7cff;
}

QPushButton#PrimaryButton:disabled {
    background-color: #232a3d;
    border: 1px solid #2e3750;
    color: #6b768f;
}

QPushButton#DangerButton {
    background-color: #c93b42;
    border: 1px solid #e04f56;
    color: #ffffff;
}

QPushButton#DangerButton:hover {
    background-color: #dc464d;
}

QPushButton#SmallIconButton {
    padding: 3px 7px;
    font-size: 12px;
    border-radius: 5px;
    min-width: 26px;
}

QPushButton#LoopButton, QPushButton#StopCardButton {
    padding: 0px;
    font-size: 13px;
    border-radius: 5px;
    min-width: 28px;
}

QPushButton#LoopButton[looping="true"] {
    background-color: #283a66;
    border: 1px solid #6c8cff;
    color: #9bb4ff;
}

QPushButton#StopCardButton[playing="true"] {
    background-color: #9e2d34;
    border: 1px solid #e5484d;
    color: #ffffff;
}

/* Sound Card */
QFrame#SoundCard {
    background-color: #1b1f2b;
    border: 1px solid #293042;
    border-radius: 9px;
}

QFrame#SoundCard:hover {
    background-color: #202535;
    border: 1px solid #3b4661;
}

QFrame#SoundCard[playing="true"] {
    background-color: #20293d;
    border: 2px solid #6c8cff;
}

QPushButton#CardPlayArea {
    background-color: transparent;
    border: none;
    text-align: left;
    padding: 2px 0px;
}

QPushButton#CardPlayArea:hover {
    background-color: transparent;
}

QLabel#HotkeyBadge {
    background-color: #131620;
    border: 1px solid #30384e;
    border-radius: 4px;
    padding: 2px 6px;
    color: #b7c3db;
    font-size: 11px;
    font-weight: 600;
}

QLabel#PlayingBadge {
    background-color: #1f4d3a;
    border: 1px solid #2ec27e;
    border-radius: 4px;
    padding: 1px 6px;
    color: #79f2b6;
    font-size: 10px;
    font-weight: 700;
}

/* Panel cards on setup / hotkey pages */
QFrame#PanelCard {
    background-color: #181c26;
    border: 1px solid #262c3c;
    border-radius: 9px;
}

/* Status pills */
QLabel#StatusPillOk {
    background-color: #173628;
    border: 1px solid #28855a;
    border-radius: 10px;
    padding: 2px 9px;
    color: #7ee3b1;
    font-size: 11px;
    font-weight: 600;
}

QLabel#StatusPillWarn {
    background-color: #362915;
    border: 1px solid #9e6b21;
    border-radius: 10px;
    padding: 2px 9px;
    color: #f6c46d;
    font-size: 11px;
    font-weight: 600;
}

QLabel#StatusPillError {
    background-color: #3a1a20;
    border: 1px solid #b83b44;
    border-radius: 10px;
    padding: 2px 9px;
    color: #ff99a0;
    font-size: 11px;
    font-weight: 600;
}

QLabel#StatusPillInfo {
    background-color: #1a2a47;
    border: 1px solid #4870c7;
    border-radius: 10px;
    padding: 2px 9px;
    color: #9ec0ff;
    font-size: 11px;
    font-weight: 600;
}

QLabel#StatusPillNeutral {
    background-color: #1d2230;
    border: 1px solid #323b52;
    border-radius: 10px;
    padding: 2px 9px;
    color: #c1cadb;
    font-size: 11px;
    font-weight: 600;
}

/* Sliders */
QSlider::groove:horizontal {
    height: 5px;
    background: #2b3245;
    border-radius: 2px;
}

QSlider::sub-page:horizontal {
    background: #6c8cff;
    border-radius: 2px;
}

QSlider::handle:horizontal {
    background: #eef1f6;
    border: 1px solid #4f6ef7;
    width: 12px;
    height: 12px;
    margin: -4px 0;
    border-radius: 6px;
}

/* Scrollbars & dark scroll containers */
QScrollArea {
    border: none;
    background-color: transparent;
}

QWidget#DarkScrollContent {
    background-color: #111318;
}

QWidget#SidebarScrollContent {
    background-color: #161922;
}

QScrollBar:vertical {
    background: #13161e;
    width: 10px;
    margin: 0;
}

QScrollBar::handle:vertical {
    background: #2c3347;
    border-radius: 5px;
    min-height: 24px;
}

QScrollBar::handle:vertical:hover {
    background: #3e4762;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}

/* Tables */
QTableWidget {
    background-color: #181c26;
    border: 1px solid #262c3c;
    border-radius: 8px;
    gridline-color: #242a3a;
    selection-background-color: #26314d;
    alternate-background-color: #1b202c;
}

QHeaderView::section {
    background-color: #1e2330;
    color: #aeb8cc;
    padding: 7px 10px;
    border: none;
    border-bottom: 1px solid #2b3245;
    font-weight: 700;
    font-size: 12px;
}

QTextBrowser {
    background-color: #151923;
    border: 1px solid #252b3b;
    border-radius: 8px;
    padding: 10px;
    color: #d7deec;
}

QMenu {
    background-color: #1c202c;
    border: 1px solid #353f59;
    padding: 4px;
}

QMenu::item {
    padding: 6px 18px;
    border-radius: 4px;
}

QMenu::item:selected {
    background-color: #31406b;
}

QCheckBox {
    spacing: 8px;
}

QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid #3c4660;
    background-color: #1c202c;
}

QCheckBox::indicator:checked {
    background-color: #4f6ef7;
    border-color: #6c8cff;
}
"""
