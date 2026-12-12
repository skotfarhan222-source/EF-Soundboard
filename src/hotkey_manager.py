"""Event-driven global hotkey manager using pynput (Windows WH_KEYBOARD_LL).

Features:
- Zero CPU polling: listens to OS keyboard events directly.
- Works while application is minimized or in the background during games/Discord.
- Uses Windows virtual-key codes (VK) so Ctrl+A / Ctrl+1 / F1-F12 / Numpad all normalize cleanly.
- Debounces key auto-repeat while a key is held down.
- Shares exact canonical hotkey format with Qt key capture widgets.
"""

from __future__ import annotations

import threading
from typing import Callable, Optional

from pynput import keyboard as pk
from PySide6.QtCore import Qt


# Windows Virtual Key codes -> canonical display key names
VK_TO_NAME: dict[int, str] = {
    **{0x30 + i: str(i) for i in range(10)},              # 0-9
    **{0x41 + i: chr(65 + i) for i in range(26)},         # A-Z
    **{0x60 + i: f"Numpad{i}" for i in range(10)},        # Numpad0-Numpad9
    **{0x70 + i: f"F{i + 1}" for i in range(12)},         # F1-F12
    0x08: "Backspace",
    0x09: "Tab",
    0x0D: "Enter",
    0x1B: "Esc",
    0x20: "Space",
    0x21: "PageUp",
    0x22: "PageDown",
    0x23: "End",
    0x24: "Home",
    0x25: "Left",
    0x26: "Up",
    0x27: "Right",
    0x28: "Down",
    0x2D: "Insert",
    0x2E: "Delete",
    0x6A: "Numpad*",
    0x6B: "Numpad+",
    0x6D: "Numpad-",
    0x6E: "Numpad.",
    0x6F: "Numpad/",
    0xBA: ";",
    0xBB: "=",
    0xBC: ",",
    0xBD: "-",
    0xBE: ".",
    0xBF: "/",
    0xC0: "`",
    0xDB: "[",
    0xDC: "\\",
    0xDD: "]",
    0xDE: "'",
}

MODIFIER_VKS: dict[int, str] = {
    0x10: "Shift",
    0xA0: "Shift",
    0xA1: "Shift",
    0x11: "Ctrl",
    0xA2: "Ctrl",
    0xA3: "Ctrl",
    0x12: "Alt",
    0xA4: "Alt",
    0xA5: "Alt",
}

PYNPUT_SPECIAL_TO_NAME: dict[pk.Key, str] = {
    pk.Key.f1: "F1",
    pk.Key.f2: "F2",
    pk.Key.f3: "F3",
    pk.Key.f4: "F4",
    pk.Key.f5: "F5",
    pk.Key.f6: "F6",
    pk.Key.f7: "F7",
    pk.Key.f8: "F8",
    pk.Key.f9: "F9",
    pk.Key.f10: "F10",
    pk.Key.f11: "F11",
    pk.Key.f12: "F12",
    pk.Key.backspace: "Backspace",
    pk.Key.tab: "Tab",
    pk.Key.enter: "Enter",
    pk.Key.esc: "Esc",
    pk.Key.space: "Space",
    pk.Key.page_up: "PageUp",
    pk.Key.page_down: "PageDown",
    pk.Key.end: "End",
    pk.Key.home: "Home",
    pk.Key.left: "Left",
    pk.Key.up: "Up",
    pk.Key.right: "Right",
    pk.Key.down: "Down",
    pk.Key.insert: "Insert",
    pk.Key.delete: "Delete",
}

PYNPUT_MODIFIERS: dict[pk.Key, str] = {
    pk.Key.ctrl: "Ctrl",
    pk.Key.ctrl_l: "Ctrl",
    pk.Key.ctrl_r: "Ctrl",
    pk.Key.alt: "Alt",
    pk.Key.alt_l: "Alt",
    pk.Key.alt_r: "Alt",
    pk.Key.alt_gr: "Alt",
    pk.Key.shift: "Shift",
    pk.Key.shift_l: "Shift",
    pk.Key.shift_r: "Shift",
}

QT_KEY_TO_NAME: dict[int, str] = {
    **{int(Qt.Key.Key_0) + i: str(i) for i in range(10)},
    **{int(Qt.Key.Key_A) + i: chr(65 + i) for i in range(26)},
    **{int(Qt.Key.Key_F1) + i: f"F{i + 1}" for i in range(12)},
    int(Qt.Key.Key_Backspace): "Backspace",
    int(Qt.Key.Key_Tab): "Tab",
    int(Qt.Key.Key_Return): "Enter",
    int(Qt.Key.Key_Enter): "Enter",
    int(Qt.Key.Key_Escape): "Esc",
    int(Qt.Key.Key_Space): "Space",
    int(Qt.Key.Key_PageUp): "PageUp",
    int(Qt.Key.Key_PageDown): "PageDown",
    int(Qt.Key.Key_End): "End",
    int(Qt.Key.Key_Home): "Home",
    int(Qt.Key.Key_Left): "Left",
    int(Qt.Key.Key_Up): "Up",
    int(Qt.Key.Key_Right): "Right",
    int(Qt.Key.Key_Down): "Down",
    int(Qt.Key.Key_Insert): "Insert",
    int(Qt.Key.Key_Delete): "Delete",
    int(Qt.Key.Key_Semicolon): ";",
    int(Qt.Key.Key_Equal): "=",
    int(Qt.Key.Key_Comma): ",",
    int(Qt.Key.Key_Minus): "-",
    int(Qt.Key.Key_Period): ".",
    int(Qt.Key.Key_Slash): "/",
    int(Qt.Key.Key_QuoteLeft): "`",
    int(Qt.Key.Key_BracketLeft): "[",
    int(Qt.Key.Key_Backslash): "\\",
    int(Qt.Key.Key_BracketRight): "]",
    int(Qt.Key.Key_Apostrophe): "'",
}

MODIFIER_ORDER = ("Ctrl", "Alt", "Shift")


def format_hotkey(modifiers: set[str], main_key: str) -> str:
    """Build canonical hotkey string with consistent modifier ordering."""
    if not main_key:
        return ""
    ordered = [m for m in MODIFIER_ORDER if m in modifiers]
    ordered.append(main_key)
    return "+".join(ordered)


def normalize_hotkey_string(combo: str) -> str:
    """Normalize a user/config hotkey string into canonical form."""
    if not combo or not combo.strip():
        return ""
    parts = [p.strip() for p in combo.split("+") if p.strip()]
    mods: set[str] = set()
    main = ""
    for part in parts:
        low = part.lower()
        if low in ("ctrl", "control"):
            mods.add("Ctrl")
        elif low == "alt":
            mods.add("Alt")
        elif low == "shift":
            mods.add("Shift")
        else:
            # Preserve canonical case for known keys
            if len(part) == 1:
                main = part.upper()
            elif low.startswith("f") and low[1:].isdigit():
                main = f"F{low[1:]}"
            elif low.startswith("numpad"):
                main = "Numpad" + part[6:]
            else:
                main = part
    return format_hotkey(mods, main)


def qt_key_event_to_hotkey(key: int, modifiers: Qt.KeyboardModifier, native_vk: int = 0) -> str:
    """Convert a Qt keyPressEvent into our canonical hotkey string."""
    # Ignore standalone modifier presses
    if key in (
        int(Qt.Key.Key_Control),
        int(Qt.Key.Key_Shift),
        int(Qt.Key.Key_Alt),
        int(Qt.Key.Key_AltGr),
        int(Qt.Key.Key_Meta),
    ):
        return ""

    mods: set[str] = set()
    if modifiers & Qt.KeyboardModifier.ControlModifier:
        mods.add("Ctrl")
    if modifiers & Qt.KeyboardModifier.AltModifier:
        mods.add("Alt")
    if modifiers & Qt.KeyboardModifier.ShiftModifier:
        mods.add("Shift")

    # Prefer Windows native virtual-key code (handles Numpad & Shift+digit reliably)
    main = ""
    if native_vk and native_vk in VK_TO_NAME:
        main = VK_TO_NAME[native_vk]
    elif key in QT_KEY_TO_NAME:
        main = QT_KEY_TO_NAME[key]

    if not main:
        return ""
    return format_hotkey(mods, main)


def _extract_pynput_key(key: pk.Key | pk.KeyCode) -> tuple[Optional[str], Optional[str]]:
    """Return (modifier_name, main_key_name) from a pynput key object."""
    if isinstance(key, pk.Key):
        if key in PYNPUT_MODIFIERS:
            return PYNPUT_MODIFIERS[key], None
        if key in PYNPUT_SPECIAL_TO_NAME:
            return None, PYNPUT_SPECIAL_TO_NAME[key]
        vk = getattr(key.value, "vk", None) if hasattr(key, "value") else None
        if vk in MODIFIER_VKS:
            return MODIFIER_VKS[vk], None
        if vk in VK_TO_NAME:
            return None, VK_TO_NAME[vk]
        return None, None

    # pk.KeyCode
    vk = getattr(key, "vk", None)
    if vk in MODIFIER_VKS:
        return MODIFIER_VKS[vk], None
    if vk in VK_TO_NAME:
        return None, VK_TO_NAME[vk]

    ch = getattr(key, "char", None)
    if ch and len(ch) == 1 and ord(ch) >= 32:
        return None, ch.upper()
    return None, None


class GlobalHotkeyManager:
    """Listens globally for registered hotkeys with zero polling."""

    def __init__(self, on_trigger: Callable[[str], None]) -> None:
        self._on_trigger = on_trigger
        self._lock = threading.Lock()
        # normalized_hotkey_lower -> action_id (sound_id or "__STOP_ALL__")
        self._bindings: dict[str, str] = {}
        self._pressed_modifiers: set[str] = set()
        self._held_main_keys: set[str] = set()
        self._suspended = False
        self._listener: Optional[pk.Listener] = None

    def start(self) -> None:
        if self._listener is not None:
            return
        self._listener = pk.Listener(
            on_press=self._handle_press,
            on_release=self._handle_release,
        )
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None
        with self._lock:
            self._pressed_modifiers.clear()
            self._held_main_keys.clear()

    def set_suspended(self, suspended: bool) -> None:
        """Temporarily pause hotkey triggers (e.g., while recording a new hotkey)."""
        with self._lock:
            self._suspended = bool(suspended)
            if suspended:
                self._held_main_keys.clear()

    def update_bindings(self, bindings: dict[str, str]) -> None:
        """Replace all registered bindings: {canonical_hotkey: action_id}."""
        normalized: dict[str, str] = {}
        for combo, action_id in bindings.items():
            canon = normalize_hotkey_string(combo)
            if canon:
                normalized[canon.lower()] = action_id
        with self._lock:
            self._bindings = normalized

    def trigger_simulated(self, combo: str) -> bool:
        """Helper for automated tests to simulate a hotkey combo firing."""
        canon = normalize_hotkey_string(combo)
        if not canon:
            return False
        with self._lock:
            if self._suspended:
                return False
            action_id = self._bindings.get(canon.lower())
        if action_id:
            self._on_trigger(action_id)
            return True
        return False

    def _handle_press(self, key: pk.Key | pk.KeyCode) -> None:
        mod, main = _extract_pynput_key(key)
        action_to_fire: Optional[str] = None

        with self._lock:
            if mod is not None:
                self._pressed_modifiers.add(mod)
                return

            if main is None:
                return

            # Debounce OS key auto-repeat while key stays held
            if main in self._held_main_keys:
                return
            self._held_main_keys.add(main)

            if self._suspended or not self._bindings:
                return

            combo = format_hotkey(self._pressed_modifiers, main).lower()
            action_to_fire = self._bindings.get(combo)

        if action_to_fire is not None:
            try:
                self._on_trigger(action_to_fire)
            except Exception:
                pass

    def _handle_release(self, key: pk.Key | pk.KeyCode) -> None:
        mod, main = _extract_pynput_key(key)
        with self._lock:
            if mod is not None:
                self._pressed_modifiers.discard(mod)
            if main is not None:
                self._held_main_keys.discard(main)
