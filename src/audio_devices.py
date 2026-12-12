"""Audio device discovery and VoiceMeeter Banana / optional VB-CABLE detection.

Minimalist routing priority:
- Prioritizes VoiceMeeter Banana's built-in virtual devices (`Voicemeeter Input`
  and `Voicemeeter AUX Input`) without requiring extra VB-CABLE installation.
- Enumerates both Output (playback) and Input (recording/microphone) devices via
  Windows WASAPI / DirectSound / MME through PortAudio (`sounddevice`).
- Never modifies Windows default audio devices automatically.
- Gracefully supports standard headsets/speakers when VoiceMeeter is not installed.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
import time
from typing import Optional

import sounddevice as sd


PREFERRED_HOSTAPI_ORDER = (
    "Windows WASAPI",
    "Windows DirectSound",
    "MME",
)

VOICEMEETER_PROCESS_NAMES = {
    "voicemeeter.exe",
    "voicemeeterpro.exe",
    "voicemeeter8.exe",
    "voicemeeter8x64.exe",
    "voicemeeterpro_x64.exe",
    "voicemeeter_x64.exe",
}

VM_INSTALL_DIRS = (
    Path(r"C:\Program Files (x86)\VB\Voicemeeter"),
    Path(r"C:\Program Files\VB\Voicemeeter"),
)


@dataclass(frozen=True)
class AudioDeviceInfo:
    index: int
    name: str
    hostapi: str
    max_output_channels: int
    max_input_channels: int
    default_samplerate: int
    is_voicemeeter: bool = False
    is_voicemeeter_primary_in: bool = False  # "Voicemeeter Input (...)"
    is_voicemeeter_aux_in: bool = False      # "Voicemeeter AUX Input (...)"
    is_voicemeeter_virtual_out: bool = False # "Voicemeeter Out B1" / "VoiceMeeter Output"
    is_vbcable: bool = False
    is_default: bool = False

    @property
    def is_recommended_soundboard_output(self) -> bool:
        return self.is_voicemeeter_primary_in or self.is_voicemeeter_aux_in

    @property
    def display_label(self) -> str:
        tags: list[str] = []
        if self.is_voicemeeter_primary_in:
            tags.append("VoiceMeeter - Rekomendasi")
        elif self.is_voicemeeter_aux_in:
            tags.append("VoiceMeeter AUX - Rekomendasi")
        elif self.is_voicemeeter_virtual_out:
            tags.append("VoiceMeeter Virtual Mic")
        elif self.is_voicemeeter:
            tags.append("VoiceMeeter")
        elif self.is_vbcable:
            tags.append("VB-CABLE Opsional")
        if self.is_default:
            tags.append("Windows Default")
        suffix = f" [{' | '.join(tags)}]" if tags else ""
        return f"{self.name}{suffix}"


@dataclass(frozen=True)
class AudioEnvironmentStatus:
    voicemeeter_installed: bool
    voicemeeter_running: bool
    voicemeeter_primary_output: Optional[AudioDeviceInfo]
    voicemeeter_aux_output: Optional[AudioDeviceInfo]
    voicemeeter_discord_input: Optional[AudioDeviceInfo]
    voicemeeter_devices: list[str]
    vbcable_installed: bool
    vbcable_output_device: Optional[AudioDeviceInfo]
    output_devices: list[AudioDeviceInfo]
    input_devices: list[AudioDeviceInfo]
    microphone_names: list[str]


def _is_vbcable_output_name(name: str) -> bool:
    low = name.lower()
    return ("cable input" in low and "vb-audio" in low) or "vb-audio virtual cable" in low


def _is_vbcable_input_name(name: str) -> bool:
    low = name.lower()
    return ("cable output" in low and "vb-audio" in low) or "vb-audio virtual cable" in low


def _is_voicemeeter_name(name: str) -> bool:
    return "voicemeeter" in name.lower()


def _is_vm_primary_input_playback(name: str) -> bool:
    """Match VoiceMeeter Banana primary virtual input playback device."""
    low = name.lower()
    return (
        "voicemeeter input" in low
        and "aux" not in low
        and "vaio3" not in low
    )


def _is_vm_aux_input_playback(name: str) -> bool:
    """Match VoiceMeeter Banana AUX virtual input playback device."""
    low = name.lower()
    return "voicemeeter aux input" in low


def _is_vm_virtual_mic_recording(name: str) -> bool:
    """Match VoiceMeeter Virtual Output B1 recording device (used as Discord Input)."""
    low = name.lower()
    return (
        "voicemeeter out b1" in low
        or ("voicemeeter output" in low and "aux" not in low)
    )


def _is_steam_virtual_name(name: str) -> bool:
    return "steam streaming" in name.lower()


def is_voicemeeter_process_running() -> bool:
    """Check if any VoiceMeeter executable is running using Win32 Toolhelp32Snapshot.

    Zero subprocess spawning, zero CPU polling, completes in ~1 ms.
    """
    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snapshot == INVALID_HANDLE_VALUE:
        return False

    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return False
        while True:
            exe = entry.szExeFile.lower()
            if exe in VOICEMEETER_PROCESS_NAMES or exe.startswith("voicemeeter"):
                return True
            if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                break
        return False
    except Exception:
        return False
    finally:
        kernel32.CloseHandle(snapshot)


def find_voicemeeter_remote_dll() -> Optional[Path]:
    """Locate VoicemeeterRemote64.dll if VoiceMeeter Banana is installed."""
    for folder in VM_INSTALL_DIRS:
        if not folder.exists():
            continue
        for candidate in ("VoicemeeterRemote64.dll", "VoicemeeterRemote.dll"):
            p = folder / candidate
            if p.exists():
                return p
    return None


def apply_voicemeeter_banana_routing(
    *,
    headset_name: str,
    mic_name: str,
    use_aux_strip: bool = False,
) -> tuple[bool, str]:
    """Configure VoiceMeeter Banana via VoicemeeterRemote64.dll (ONLY when user clicks).

    Does NOT alter Windows default playback/recording devices.
    Routes:
    - Hardware Out A1 -> user's physical headset/speaker
    - Hardware Input 1 (Strip[0]) -> user's physical mic (B1=ON, A1=OFF)
    - Virtual Input VAIO (Strip[3]) or AUX (Strip[4]) -> A1=ON (monitor) & B1=ON (Discord)
    """
    dll_path = find_voicemeeter_remote_dll()
    if dll_path is None:
        return False, "VoicemeeterRemote64.dll tidak ditemukan. Pastikan VoiceMeeter Banana terpasang."

    try:
        vm = ctypes.WinDLL(str(dll_path))
        vm.VBVMR_Login.restype = ctypes.c_long
        vm.VBVMR_Logout.restype = ctypes.c_long
        vm.VBVMR_RunVoicemeeter.argtypes = [ctypes.c_long]
        vm.VBVMR_RunVoicemeeter.restype = ctypes.c_long
        vm.VBVMR_SetParameterFloat.argtypes = [ctypes.c_char_p, ctypes.c_float]
        vm.VBVMR_SetParameterFloat.restype = ctypes.c_long
        vm.VBVMR_SetParameterStringW.argtypes = [ctypes.c_char_p, ctypes.c_wchar_p]
        vm.VBVMR_SetParameterStringW.restype = ctypes.c_long
        vm.VBVMR_IsParametersDirty.restype = ctypes.c_long

        rc = vm.VBVMR_Login()
        if rc < 0:
            return False, f"Gagal terhubung ke VoiceMeeter Remote API (kode {rc})."

        try:
            if rc == 1:
                # 2 = VoiceMeeter Banana
                vm.VBVMR_RunVoicemeeter(2)
                time.sleep(2.5)

            for _ in range(4):
                vm.VBVMR_IsParametersDirty()
                time.sleep(0.1)

            def set_str(param: str, value: str) -> None:
                vm.VBVMR_SetParameterStringW(param.encode("ascii"), value)

            def set_flt(param: str, value: float) -> None:
                vm.VBVMR_SetParameterFloat(param.encode("ascii"), float(value))

            if headset_name:
                # Use MME (shared mode) for A1 so VoiceMeeter NEVER takes exclusive lock
                # over the user's Windows Default headset (prevents YouTube/Chrome "Audio renderer error").
                set_str("Bus[0].device.mme", headset_name)

            # Strip[0] = Hardware Input 1 (Physical Microphone)
            set_str("Strip[0].Label", "Mikrofon Asli")
            if mic_name:
                set_str("Strip[0].device.mme", mic_name)
            set_flt("Strip[0].A1", 0.0)
            set_flt("Strip[0].B1", 1.0)
            set_flt("Strip[0].Mute", 0.0)

            # In VoiceMeeter Banana:
            # Strip[0..2] = Hardware Inputs 1..3
            # Strip[3] = Virtual Input 1 (Voicemeeter VAIO -> "Voicemeeter Input")
            # Strip[4] = Virtual Input 2 (Voicemeeter AUX -> "Voicemeeter AUX Input")
            virtual_strip = "Strip[4]" if use_aux_strip else "Strip[3]"
            set_str(f"{virtual_strip}.Label", "Soundboard")
            set_flt(f"{virtual_strip}.A1", 1.0)
            set_flt(f"{virtual_strip}.B1", 1.0)
            set_flt(f"{virtual_strip}.Mute", 0.0)

            time.sleep(0.3)
        finally:
            vm.VBVMR_Logout()

        channel_label = "Voicemeeter AUX Input" if use_aux_strip else "Voicemeeter Input (VAIO)"
        return True, (
            f"Routing VoiceMeeter Banana berhasil diterapkan:\n"
            f"• A1 (Monitor): {headset_name or 'Tidak diubah'}\n"
            f"• Hardware Input 1: {mic_name or 'Tidak diubah'} (B1 ON, A1 OFF)\n"
            f"• Virtual Input ({channel_label}): A1 ON & B1 ON"
        )
    except Exception as exc:
        return False, f"Gagal mengonfigurasi VoiceMeeter Banana: {exc}"


def reinitialize_portaudio() -> None:
    """Refresh PortAudio device enumeration (call ONLY when no streams are active)."""
    try:
        sd._terminate()
        sd._initialize()
    except Exception:
        pass


def list_output_devices(include_all_apis: bool = False) -> list[AudioDeviceInfo]:
    """Return deduplicated output devices preferring WASAPI > DirectSound > MME."""
    try:
        hostapis = sd.query_hostapis()
        raw_devices = sd.query_devices()
    except Exception:
        return []

    default_out_idx: Optional[int] = None
    try:
        default_pair = sd.default.device
        if default_pair is not None and len(default_pair) >= 2:
            default_out_idx = int(default_pair[1])
    except Exception:
        pass

    default_out_name = ""
    if default_out_idx is not None and 0 <= default_out_idx < len(raw_devices):
        default_out_name = raw_devices[default_out_idx]["name"].lower()

    wasapi_default_idx: Optional[int] = None
    for h in hostapis:
        if h["name"] == "Windows WASAPI":
            wasapi_default_idx = h.get("default_output_device")
            break

    candidates: list[AudioDeviceInfo] = []
    for idx, dev in enumerate(raw_devices):
        if dev["max_output_channels"] <= 0:
            continue
        api_name = hostapis[dev["hostapi"]]["name"]
        if not include_all_apis and api_name not in PREFERRED_HOSTAPI_ORDER:
            continue
        name = str(dev["name"]).strip()
        if not include_all_apis and name in (
            "Microsoft Sound Mapper - Output",
            "Primary Sound Driver",
        ):
            continue

        is_def = (
            idx == wasapi_default_idx
            or idx == default_out_idx
            or (bool(default_out_name) and name.lower().startswith(default_out_name[:28]))
        )
        candidates.append(
            AudioDeviceInfo(
                index=idx,
                name=name,
                hostapi=api_name,
                max_output_channels=int(dev["max_output_channels"]),
                max_input_channels=int(dev["max_input_channels"]),
                default_samplerate=int(round(dev["default_samplerate"] or 48000)),
                is_voicemeeter=_is_voicemeeter_name(name),
                is_voicemeeter_primary_in=_is_vm_primary_input_playback(name),
                is_voicemeeter_aux_in=_is_vm_aux_input_playback(name),
                is_vbcable=_is_vbcable_output_name(name),
                is_default=is_def,
            )
        )

    if include_all_apis:
        return candidates

    api_rank = {name: rank for rank, name in enumerate(PREFERRED_HOSTAPI_ORDER)}
    candidates.sort(key=lambda d: (api_rank.get(d.hostapi, 99), d.name.lower()))

    selected: list[AudioDeviceInfo] = []
    seen_keys: list[str] = []
    for dev in candidates:
        key = dev.name.lower()
        if any(existing.startswith(key) or key.startswith(existing) for existing in seen_keys):
            continue
        seen_keys.append(key)
        selected.append(dev)

    # Priority order:
    # 0: Voicemeeter Input (primary recommended)
    # 1: Voicemeeter AUX Input (secondary recommended)
    # 2: Physical headphones / speakers (non-VM, non-VB, non-Steam)
    # 3: Optional VB-CABLE
    # 4: Other VoiceMeeter endpoints (In 1..5, VAIO3)
    # 5: Steam virtual audio
    def _sort_rank(d: AudioDeviceInfo) -> tuple[int, int, str]:
        if d.is_voicemeeter_primary_in:
            grp = 0
        elif d.is_voicemeeter_aux_in:
            grp = 1
        elif not d.is_voicemeeter and not d.is_vbcable and not _is_steam_virtual_name(d.name):
            grp = 2
        elif d.is_vbcable:
            grp = 3
        elif d.is_voicemeeter:
            grp = 4
        else:
            grp = 5
        return (grp, 0 if d.is_default else 1, d.name.lower())

    selected.sort(key=_sort_rank)
    return selected


def list_input_devices(include_all_apis: bool = False) -> list[AudioDeviceInfo]:
    """Return deduplicated recording/input devices (microphones & VoiceMeeter virtual outputs)."""
    try:
        hostapis = sd.query_hostapis()
        raw_devices = sd.query_devices()
    except Exception:
        return []

    default_in_idx: Optional[int] = None
    try:
        default_pair = sd.default.device
        if default_pair is not None and len(default_pair) >= 1:
            default_in_idx = int(default_pair[0])
    except Exception:
        pass

    default_in_name = ""
    if default_in_idx is not None and 0 <= default_in_idx < len(raw_devices):
        default_in_name = raw_devices[default_in_idx]["name"].lower()

    wasapi_default_idx: Optional[int] = None
    for h in hostapis:
        if h["name"] == "Windows WASAPI":
            wasapi_default_idx = h.get("default_input_device")
            break

    candidates: list[AudioDeviceInfo] = []
    for idx, dev in enumerate(raw_devices):
        if dev["max_input_channels"] <= 0:
            continue
        api_name = hostapis[dev["hostapi"]]["name"]
        if not include_all_apis and api_name not in PREFERRED_HOSTAPI_ORDER:
            continue
        name = str(dev["name"]).strip()
        if not include_all_apis and name in (
            "Microsoft Sound Mapper - Input",
            "Primary Sound Capture Driver",
        ):
            continue

        is_def = (
            idx == wasapi_default_idx
            or idx == default_in_idx
            or (bool(default_in_name) and name.lower().startswith(default_in_name[:28]))
        )
        candidates.append(
            AudioDeviceInfo(
                index=idx,
                name=name,
                hostapi=api_name,
                max_output_channels=int(dev["max_output_channels"]),
                max_input_channels=int(dev["max_input_channels"]),
                default_samplerate=int(round(dev["default_samplerate"] or 48000)),
                is_voicemeeter=_is_voicemeeter_name(name),
                is_voicemeeter_virtual_out=_is_vm_virtual_mic_recording(name),
                is_vbcable=_is_vbcable_input_name(name),
                is_default=is_def,
            )
        )

    if include_all_apis:
        return candidates

    api_rank = {name: rank for rank, name in enumerate(PREFERRED_HOSTAPI_ORDER)}
    candidates.sort(key=lambda d: (api_rank.get(d.hostapi, 99), d.name.lower()))

    selected: list[AudioDeviceInfo] = []
    seen_keys: list[str] = []
    for dev in candidates:
        key = dev.name.lower()
        if any(existing.startswith(key) or key.startswith(existing) for existing in seen_keys):
            continue
        seen_keys.append(key)
        selected.append(dev)

    # Sort: physical microphones first (default first), then VoiceMeeter Out B1, then others
    def _sort_rank(d: AudioDeviceInfo) -> tuple[int, int, str]:
        if not d.is_voicemeeter and not d.is_vbcable and not _is_steam_virtual_name(d.name):
            grp = 0
        elif d.is_voicemeeter_virtual_out:
            grp = 1
        elif d.is_voicemeeter:
            grp = 2
        elif d.is_vbcable:
            grp = 3
        else:
            grp = 4
        return (grp, 0 if d.is_default else 1, d.name.lower())

    selected.sort(key=_sort_rank)
    return selected


def get_audio_environment_status() -> AudioEnvironmentStatus:
    """Inspect current Windows audio devices for VoiceMeeter, microphones, and optional VB-CABLE."""
    output_devices = list_output_devices(include_all_apis=False)
    input_devices = list_input_devices(include_all_apis=False)

    vm_primary_out = next((d for d in output_devices if d.is_voicemeeter_primary_in), None)
    vm_aux_out = next((d for d in output_devices if d.is_voicemeeter_aux_in), None)
    vm_discord_in = next((d for d in input_devices if d.is_voicemeeter_virtual_out), None)
    vbcable_out = next((d for d in output_devices if d.is_vbcable), None)

    vbcable_in = any(d.is_vbcable for d in input_devices)
    vm_devices: set[str] = set()
    for d in output_devices + input_devices:
        if d.is_voicemeeter:
            vm_devices.add(d.name)

    mics = [
        d.name
        for d in input_devices
        if not d.is_voicemeeter and not d.is_vbcable and not _is_steam_virtual_name(d.name)
    ]

    vm_running = is_voicemeeter_process_running()
    return AudioEnvironmentStatus(
        voicemeeter_installed=bool(vm_devices) or vm_running or (find_voicemeeter_remote_dll() is not None),
        voicemeeter_running=vm_running,
        voicemeeter_primary_output=vm_primary_out,
        voicemeeter_aux_output=vm_aux_out,
        voicemeeter_discord_input=vm_discord_in,
        voicemeeter_devices=sorted(vm_devices),
        vbcable_installed=(vbcable_out is not None or vbcable_in),
        vbcable_output_device=vbcable_out,
        output_devices=output_devices,
        input_devices=input_devices,
        microphone_names=mics,
    )


def resolve_output_device(
    device_name: str,
    hostapi: str = "",
    devices: Optional[list[AudioDeviceInfo]] = None,
    *,
    prefer_voicemeeter_when_running: bool = True,
) -> Optional[AudioDeviceInfo]:
    """Resolve saved output device name to an active AudioDeviceInfo, with safe fallback.

    - Respects the user's saved manual selection first.
    - If nothing saved yet: uses `Voicemeeter Input` when VoiceMeeter is actively running,
      otherwise falls back to a physical headset/speaker (or system default) so audio always plays!
    """
    avail = devices if devices is not None else list_output_devices(include_all_apis=False)
    if not avail:
        return None

    if device_name:
        target = device_name.lower()
        for d in avail:
            if d.name.lower() == target and (not hostapi or d.hostapi == hostapi):
                return d
        for d in avail:
            if d.name.lower() == target:
                return d
        for d in avail:
            if d.name.lower().startswith(target) or target.startswith(d.name.lower()):
                return d

    if prefer_voicemeeter_when_running and is_voicemeeter_process_running():
        vm_in = next((d for d in avail if d.is_voicemeeter_primary_in), None)
        if vm_in is not None:
            return vm_in

    # Prefer physical default headset/speaker when VoiceMeeter is not installed/running
    default_physical = next(
        (d for d in avail if d.is_default and not d.is_voicemeeter and not d.is_vbcable),
        None,
    )
    if default_physical is not None:
        return default_physical

    any_physical = next(
        (
            d for d in avail
            if not d.is_voicemeeter and not d.is_vbcable and not _is_steam_virtual_name(d.name)
        ),
        None,
    )
    if any_physical is not None:
        return any_physical

    default_dev = next((d for d in avail if d.is_default), None)
    return default_dev or avail[0]


def resolve_input_device(
    device_name: str,
    hostapi: str = "",
    devices: Optional[list[AudioDeviceInfo]] = None,
) -> Optional[AudioDeviceInfo]:
    """Resolve saved input/microphone device reference, defaulting to primary physical mic."""
    avail = devices if devices is not None else list_input_devices(include_all_apis=False)
    if not avail:
        return None

    if device_name:
        target = device_name.lower()
        for d in avail:
            if d.name.lower() == target and (not hostapi or d.hostapi == hostapi):
                return d
        for d in avail:
            if d.name.lower() == target:
                return d

    default_phys = next(
        (d for d in avail if d.is_default and not d.is_voicemeeter and not d.is_vbcable),
        None,
    )
    if default_phys is not None:
        return default_phys

    any_phys = next(
        (
            d for d in avail
            if not d.is_voicemeeter and not d.is_vbcable and not _is_steam_virtual_name(d.name)
        ),
        None,
    )
    return any_phys or avail[0]
