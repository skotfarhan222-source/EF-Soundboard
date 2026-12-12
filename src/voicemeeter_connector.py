"""Modular VoiceMeeter Banana auto-discovery and connection manager.

Responsibilities:
- Dynamically discover VoiceMeeter Banana executable without assuming a hardcoded install path
  (checks user manual override -> Windows Uninstall/AppPaths registry -> common folders -> PATH).
- Detect whether VoiceMeeter is already running via Win32 Toolhelp32Snapshot so it is NEVER
  launched multiple times.
- Manage clean connection lifecycle states: Disconnected -> Connecting -> Connected.
- Automatically detect VoiceMeeter virtual playback devices (`Voicemeeter Input` / `AUX Input`)
  without touching Windows default audio devices.
- Monitor unexpected disconnects lightly (4 s QTimer only while Connected) and expose Connect,
  Reconnect, and Disconnect actions.
"""

from __future__ import annotations

from enum import Enum
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Optional
import winreg

from PySide6.QtCore import QObject, QTimer, Signal

from .audio_devices import (
    AudioDeviceInfo,
    AudioEnvironmentStatus,
    get_audio_environment_status,
    is_voicemeeter_process_running,
)


VOICEMEETER_EXE_CANDIDATES = (
    "voicemeeterpro_x64.exe",
    "voicemeeterpro.exe",
    "voicemeeter8x64.exe",
    "voicemeeter8.exe",
    "voicemeeter_x64.exe",
    "voicemeeter.exe",
)


class ConnectionState(str, Enum):
    DISCONNECTED = "Disconnected"
    CONNECTING = "Connecting"
    CONNECTED = "Connected"


def _scan_registry_for_voicemeeter_dirs() -> list[Path]:
    """Query Windows Uninstall & VB-Audio registry keys to locate VoiceMeeter dynamically."""
    dirs: list[Path] = []
    seen: set[str] = set()

    def _add_dir(raw: str) -> None:
        cleaned = raw.strip().strip('"')
        if not cleaned:
            return
        # Handle UninstallString / DisplayIcon values with arguments or ",0"
        if "," in cleaned:
            cleaned = cleaned.split(",", 1)[0].strip().strip('"')
        p = Path(cleaned)
        target = p.parent if p.suffix.lower() in (".exe", ".ico", ".dll") else p
        key = str(target).lower()
        if key not in seen and target.exists() and target.is_dir():
            seen.add(key)
            dirs.append(target)

    uninstall_roots = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    for hive, subkey in uninstall_roots:
        try:
            with winreg.OpenKey(hive, subkey) as root:
                i = 0
                while True:
                    try:
                        name = winreg.EnumKey(root, i)
                        i += 1
                    except OSError:
                        break
                    if "voicemeeter" not in name.lower():
                        continue
                    try:
                        with winreg.OpenKey(root, name) as entry:
                            for val_name in ("InstallLocation", "DisplayIcon", "UninstallString"):
                                try:
                                    val, _ = winreg.QueryValueEx(entry, val_name)
                                    if isinstance(val, str):
                                        _add_dir(val)
                                except OSError:
                                    pass
                    except OSError:
                        continue
        except OSError:
            continue

    return dirs


def discover_voicemeeter_executable(manual_path: str = "") -> Optional[Path]:
    """Locate VoiceMeeter Banana executable without assuming a single fixed install folder."""
    # 1. Explicit user-selected path
    if manual_path and manual_path.strip():
        mp = Path(manual_path.strip().strip('"'))
        if mp.is_file():
            return mp
        if mp.is_dir():
            for exe_name in VOICEMEETER_EXE_CANDIDATES:
                cand = mp / exe_name
                if cand.is_file():
                    return cand

    # 2. Windows Registry discovery
    candidate_dirs = _scan_registry_for_voicemeeter_dirs()

    # 3. Standard environment-variable roots (NOT hardcoded C:\)
    for env_key in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA", "APPDATA"):
        base = os.environ.get(env_key)
        if not base:
            continue
        for rel in (Path("VB") / "Voicemeeter", Path("VB-Audio") / "Voicemeeter"):
            d = Path(base) / rel
            if d.is_dir() and d not in candidate_dirs:
                candidate_dirs.append(d)

    for folder in candidate_dirs:
        for exe_name in VOICEMEETER_EXE_CANDIDATES:
            cand = folder / exe_name
            if cand.is_file():
                return cand

    # 4. System PATH fallback
    for exe_name in VOICEMEETER_EXE_CANDIDATES:
        found = shutil.which(exe_name)
        if found:
            return Path(found)

    return None


class VoiceMeeterConnector(QObject):
    """Non-blocking VoiceMeeter Banana connection controller with live state signals."""

    state_changed = Signal(str, str)       # (ConnectionState.value, detail_message)
    connected_ready = Signal(object, object)  # (AudioEnvironmentStatus, AudioDeviceInfo)
    disconnected_notice = Signal(str)      # detail message on manual or unexpected disconnect
    not_installed_notice = Signal(str)     # clear notice when VoiceMeeter is not installed

    _sig_worker_done = Signal(bool, str, bool)  # (ok, detail, not_installed)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._state: ConnectionState = ConnectionState.DISCONNECTED
        self._detail: str = "Belum terhubung ke VoiceMeeter."
        self._manual_exe_path: str = ""
        self._last_preferred_device_name: str = ""
        self._worker_busy = False
        self._cancel_token = 0

        self._sig_worker_done.connect(self._on_worker_finished)

        # Lightweight health monitor: ONLY active while Connected (runs every 4 s, <1 ms check)
        self._health_timer = QTimer(self)
        self._health_timer.setInterval(4000)
        self._health_timer.timeout.connect(self._check_connection_health)

    @property
    def state(self) -> ConnectionState:
        return self._state

    @property
    def detail(self) -> str:
        return self._detail

    def set_manual_exe_path(self, path: str) -> None:
        self._manual_exe_path = path.strip()

    def get_detected_executable(self) -> Optional[Path]:
        return discover_voicemeeter_executable(self._manual_exe_path)

    def connect_voicemeeter(self, *, auto_launch: bool = True, preferred_device_name: str = "") -> None:
        """Connect to VoiceMeeter Banana, optionally launching it once if not already running."""
        if self._worker_busy:
            return
        self._worker_busy = True
        self._last_preferred_device_name = preferred_device_name
        self._cancel_token += 1
        token = self._cancel_token
        self._health_timer.stop()
        self._set_state(ConnectionState.CONNECTING, "Menghubungkan ke VoiceMeeter Banana...")

        threading.Thread(
            target=self._connect_worker,
            args=(token, auto_launch, preferred_device_name),
            name="VoiceMeeterConnectWorker",
            daemon=True,
        ).start()

    def reconnect(self, *, preferred_device_name: str = "") -> None:
        """Reconnect to VoiceMeeter (launches if closed and refreshes device routing)."""
        self._health_timer.stop()
        if self._worker_busy:
            return
        self.connect_voicemeeter(auto_launch=True, preferred_device_name=preferred_device_name)

    def disconnect_voicemeeter(self) -> None:
        """Disconnect soundboard from VoiceMeeter (does not close user's VoiceMeeter app)."""
        self._cancel_token += 1
        self._worker_busy = False
        self._health_timer.stop()
        msg = "Terputus dari VoiceMeeter. Soundboard beralih ke speaker/headset biasa."
        self._set_state(ConnectionState.DISCONNECTED, msg)
        self.disconnected_notice.emit(msg)

    def shutdown(self) -> None:
        self._cancel_token += 1
        self._health_timer.stop()

    # --- Internal Worker & Health Check ---

    def _connect_worker(self, token: int, auto_launch: bool, preferred_device_name: str) -> None:
        try:
            running = is_voicemeeter_process_running()
            exe_path = discover_voicemeeter_executable(self._manual_exe_path)
            status = get_audio_environment_status()

            if not running and exe_path is None and not status.voicemeeter_installed:
                if token == self._cancel_token:
                    self._sig_worker_done.emit(
                        False,
                        "VoiceMeeter Banana belum terinstal. Soundboard tetap dapat digunakan melalui speaker atau headset biasa.",
                        True,
                    )
                return

            if not running:
                if not auto_launch:
                    if token == self._cancel_token:
                        self._sig_worker_done.emit(
                            False,
                            "VoiceMeeter Banana terpasang tetapi belum berjalan. Klik Connect untuk menjalankannya.",
                            False,
                        )
                    return

                if exe_path is None:
                    if token == self._cancel_token:
                        self._sig_worker_done.emit(
                            False,
                            "File executable VoiceMeeter Banana tidak ditemukan. Tentukan lokasi file di menu Settings.",
                            False,
                        )
                    return

                # Double-check right before spawning to guarantee zero duplicate launches
                if not is_voicemeeter_process_running():
                    try:
                        subprocess.Popen(
                            [str(exe_path)],
                            cwd=str(exe_path.parent),
                            close_fds=True,
                        )
                    except OSError as exc:
                        if token == self._cancel_token:
                            self._sig_worker_done.emit(
                                False,
                                f"Gagal menjalankan VoiceMeeter ({exe_path.name}): {exc}",
                                False,
                            )
                        return

                # Wait smoothly up to 12 seconds for VoiceMeeter process to initialize
                deadline = time.monotonic() + 12.0
                while time.monotonic() < deadline:
                    if token != self._cancel_token:
                        return
                    if is_voicemeeter_process_running():
                        # Brief settle so VoiceMeeter audio engine registers ready
                        time.sleep(1.2)
                        break
                    time.sleep(0.35)

                if token != self._cancel_token:
                    return

                if not is_voicemeeter_process_running():
                    self._sig_worker_done.emit(
                        False,
                        "VoiceMeeter tidak merespons setelah dijalankan. Klik Reconnect untuk mencoba lagi.",
                        False,
                    )
                    return

            # Process is active — verify virtual playback device is available
            status = get_audio_environment_status()
            target_dev = self._pick_voicemeeter_output(status, preferred_device_name)
            if target_dev is None:
                if token == self._cancel_token:
                    self._sig_worker_done.emit(
                        False,
                        "VoiceMeeter berjalan tetapi perangkat virtual 'Voicemeeter Input' tidak ditemukan di Windows Audio.",
                        False,
                    )
                return

            if token == self._cancel_token:
                self._sig_worker_done.emit(
                    True,
                    f"Terhubung ke VoiceMeeter Banana ({target_dev.name}).",
                    False,
                )
        except Exception as exc:
            if token == self._cancel_token:
                self._sig_worker_done.emit(
                    False,
                    f"Kesalahan saat menghubungkan VoiceMeeter: {exc}",
                    False,
                )

    def _on_worker_finished(self, ok: bool, detail: str, not_installed: bool) -> None:
        self._worker_busy = False
        if ok:
            status = get_audio_environment_status()
            target_dev = self._pick_voicemeeter_output(status, self._last_preferred_device_name)
            if target_dev is None:
                self._set_state(
                    ConnectionState.DISCONNECTED,
                    "Perangkat virtual VoiceMeeter tidak tersedia. Klik Reconnect.",
                )
                return
            self._set_state(ConnectionState.CONNECTED, detail)
            self._health_timer.start()
            self.connected_ready.emit(status, target_dev)
        else:
            self._set_state(ConnectionState.DISCONNECTED, detail)
            if not_installed:
                self.not_installed_notice.emit(detail)

    def _check_connection_health(self) -> None:
        if self._state != ConnectionState.CONNECTED:
            self._health_timer.stop()
            return
        if not is_voicemeeter_process_running():
            self._health_timer.stop()
            msg = "Koneksi VoiceMeeter terputus (aplikasi VoiceMeeter ditutup). Klik Reconnect untuk menyambung ulang."
            self._set_state(ConnectionState.DISCONNECTED, msg)
            self.disconnected_notice.emit(msg)

    def _pick_voicemeeter_output(
        self,
        status: AudioEnvironmentStatus,
        preferred_name: str,
    ) -> Optional[AudioDeviceInfo]:
        if preferred_name:
            low = preferred_name.lower()
            for d in status.output_devices:
                if d.is_voicemeeter and d.name.lower() == low:
                    return d
        return status.voicemeeter_primary_output or status.voicemeeter_aux_output

    def _set_state(self, state: ConnectionState, detail: str) -> None:
        self._state = state
        self._detail = detail
        self.state_changed.emit(state.value, detail)
