"""Lightweight controller for real microphone volume & mute.

- When VoiceMeeter Banana is running, controls Strip[0] (Hardware Input 1 - Real Mic)
  directly via a persistent VoicemeeterRemote64.dll session (0.1 ms latency, supports
  -60 dB .. +12 dB gain mapped from 0%..150% slider).
- When VoiceMeeter is not running, falls back cleanly to Windows Core Audio
  `IAudioEndpointVolume` on the default capture endpoint (zero extra dependencies,
  never changes Windows default audio devices).
"""

from __future__ import annotations

import ctypes
from ctypes import POINTER, byref, c_float, c_int, c_uint, c_void_p, wintypes
import math
import threading
from typing import Optional

from .audio_devices import find_voicemeeter_remote_dll, is_voicemeeter_process_running


def percent_to_voicemeeter_db(volume: float) -> float:
    """Convert normalized slider value (0.0 .. 1.5) into VoiceMeeter Strip Gain (-60 .. +12 dB)."""
    v = max(0.0, min(1.5, float(volume)))
    if v <= 0.001:
        return -60.0
    if v <= 1.0:
        db = 20.0 * math.log10(v)
        return max(-60.0, min(0.0, db))
    # 1.0 .. 1.5 maps smoothly to 0.0 dB .. +12.0 dB boost
    return (v - 1.0) * 24.0


# --- Minimal ctypes COM wrapper for Windows Core Audio IAudioEndpointVolume (fallback) ---

class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, text: str) -> "_GUID":
        import uuid
        u = uuid.UUID(text)
        b = u.bytes_le
        return cls.from_buffer_copy(b)


_CLSID_MMDeviceEnumerator = _GUID.from_str("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
_IID_IMMDeviceEnumerator = _GUID.from_str("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
_IID_IAudioEndpointVolume = _GUID.from_str("{5CDF2C82-841E-4546-9722-0CF74078229A}")
_CLSCTX_ALL = 23
_E_CAPTURE = 1
_E_CONSOLE = 0


def _com_vtable_fn(obj_ptr: c_void_p, slot: int, restype, *argtypes):
    vtable = ctypes.cast(obj_ptr, POINTER(POINTER(c_void_p))).contents
    proto = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)
    return proto(vtable[slot])


def _set_windows_mic_endpoint(volume: Optional[float] = None, muted: Optional[bool] = None) -> bool:
    """Adjust Windows default capture endpoint level/mute via COM IAudioEndpointVolume."""
    ole32 = ctypes.windll.ole32
    hr_init = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
    need_uninit = hr_init in (0, 1)

    enumerator = c_void_p()
    device = c_void_p()
    ep_vol = c_void_p()

    try:
        hr = ole32.CoCreateInstance(
            byref(_CLSID_MMDeviceEnumerator),
            None,
            _CLSCTX_ALL,
            byref(_IID_IMMDeviceEnumerator),
            byref(enumerator),
        )
        if hr != 0 or not enumerator.value:
            return False

        # IMMDeviceEnumerator::GetDefaultAudioEndpoint = slot 4
        get_default = _com_vtable_fn(
            enumerator, 4, ctypes.c_long, c_int, c_int, POINTER(c_void_p)
        )
        if get_default(enumerator, _E_CAPTURE, _E_CONSOLE, byref(device)) != 0 or not device.value:
            return False

        # IMMDevice::Activate = slot 3
        activate = _com_vtable_fn(
            device, 3, ctypes.c_long, POINTER(_GUID), wintypes.DWORD, c_void_p, POINTER(c_void_p)
        )
        if (
            activate(device, byref(_IID_IAudioEndpointVolume), _CLSCTX_ALL, None, byref(ep_vol)) != 0
            or not ep_vol.value
        ):
            return False

        ok = True
        if volume is not None:
            # IAudioEndpointVolume::SetMasterVolumeLevelScalar = slot 7
            set_scalar = _com_vtable_fn(
                ep_vol, 7, ctypes.c_long, c_float, c_void_p
            )
            scalar = max(0.0, min(1.0, float(volume)))
            if set_scalar(ep_vol, scalar, None) != 0:
                ok = False

        if muted is not None:
            # IAudioEndpointVolume::SetMute = slot 14
            set_mute = _com_vtable_fn(
                ep_vol, 14, ctypes.c_long, wintypes.BOOL, c_void_p
            )
            if set_mute(ep_vol, 1 if muted else 0, None) != 0:
                ok = False

        return ok
    except Exception:
        return False
    finally:
        for ptr in (ep_vol, device, enumerator):
            if ptr.value:
                try:
                    release = _com_vtable_fn(ptr, 2, c_uint)
                    release(ptr)
                except Exception:
                    pass
        if need_uninit:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass


class MicVolumeController:
    """Thread-safe controller for real microphone volume & mute (VoiceMeeter Strip[0] + Windows fallback)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._vm_dll = None
        self._vm_logged_in = False

    def _ensure_vm_session_locked(self) -> bool:
        if not is_voicemeeter_process_running():
            self._close_vm_session_locked()
            return False

        if self._vm_logged_in and self._vm_dll is not None:
            return True

        dll_path = find_voicemeeter_remote_dll()
        if dll_path is None:
            return False

        try:
            vm = ctypes.WinDLL(str(dll_path))
            vm.VBVMR_Login.restype = ctypes.c_long
            vm.VBVMR_Logout.restype = ctypes.c_long
            vm.VBVMR_SetParameterFloat.argtypes = [ctypes.c_char_p, ctypes.c_float]
            vm.VBVMR_SetParameterFloat.restype = ctypes.c_long
            rc = vm.VBVMR_Login()
            if rc >= 0:
                self._vm_dll = vm
                self._vm_logged_in = True
                return True
        except Exception:
            pass
        return False

    def _close_vm_session_locked(self) -> None:
        if self._vm_logged_in and self._vm_dll is not None:
            try:
                self._vm_dll.VBVMR_Logout()
            except Exception:
                pass
        self._vm_logged_in = False
        self._vm_dll = None

    def set_volume(self, volume: float) -> str:
        """Apply microphone volume (0.0 .. 1.5). Returns backend used ('voicemeeter' | 'windows' | 'none')."""
        v = max(0.0, min(1.5, float(volume)))
        with self._lock:
            if self._ensure_vm_session_locked() and self._vm_dll is not None:
                db = percent_to_voicemeeter_db(v)
                try:
                    self._vm_dll.VBVMR_SetParameterFloat(b"Strip[0].Gain", float(db))
                    return "voicemeeter"
                except Exception:
                    self._close_vm_session_locked()

        if _set_windows_mic_endpoint(volume=min(1.0, v)):
            return "windows"
        return "none"

    def set_muted(self, muted: bool) -> str:
        """Mute or unmute microphone. Returns backend used ('voicemeeter' | 'windows' | 'none')."""
        flag = bool(muted)
        with self._lock:
            if self._ensure_vm_session_locked() and self._vm_dll is not None:
                try:
                    self._vm_dll.VBVMR_SetParameterFloat(b"Strip[0].Mute", 1.0 if flag else 0.0)
                    return "voicemeeter"
                except Exception:
                    self._close_vm_session_locked()

        if _set_windows_mic_endpoint(muted=flag):
            return "windows"
        return "none"

    def shutdown(self) -> None:
        with self._lock:
            self._close_vm_session_locked()
