"""Windows startup registration helper (HKCU Run key, zero admin rights required)."""

from __future__ import annotations

from pathlib import Path
import sys
import winreg

from .paths import is_frozen


RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "EF-soundboard"
LEGACY_RUN_VALUE_NAME = "FarhanSoundboard"


def get_startup_command() -> str:
    """Build the command string registered in HKCU Run."""
    if is_frozen():
        exe = Path(sys.executable).resolve()
        return f'"{exe}" --minimized'

    # In dev mode prefer pythonw.exe so no console window flashes on boot
    py = Path(sys.executable).resolve()
    pyw = py.with_name("pythonw.exe")
    runner = pyw if pyw.exists() else py
    main_script = Path(__file__).resolve().parent.parent / "main.py"
    return f'"{runner}" "{main_script}" --minimized'


def is_start_with_windows_enabled() -> bool:
    """Return True if FarhanSoundboard is registered in HKCU Run."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, RUN_VALUE_NAME)
            return bool(str(val).strip())
    except OSError:
        return False


def set_start_with_windows(enabled: bool) -> tuple[bool, str]:
    """Enable or disable automatic startup with Windows (current user only)."""
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            RUN_REG_PATH,
            0,
            winreg.KEY_SET_VALUE | winreg.KEY_READ,
        ) as key:
            if enabled:
                cmd = get_startup_command()
                winreg.SetValueEx(key, RUN_VALUE_NAME, 0, winreg.REG_SZ, cmd)
                try:
                    winreg.DeleteValue(key, LEGACY_RUN_VALUE_NAME)
                except FileNotFoundError:
                    pass
                return True, "EF-soundboard akan dijalankan otomatis saat Windows menyala."
            for val_name in (RUN_VALUE_NAME, LEGACY_RUN_VALUE_NAME):
                try:
                    winreg.DeleteValue(key, val_name)
                except FileNotFoundError:
                    pass
            return True, "Start with Windows dinonaktifkan."
    except OSError as exc:
        return False, f"Gagal mengubah pengaturan Start with Windows: {exc}"
