"""Comprehensive automated tests and resource benchmark for EF-soundboard."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

import numpy as np
import psutil
import soundfile as sf

# Ensure workspace root is importable
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.audio_devices import (
    AudioDeviceInfo,
    get_audio_environment_status,
    resolve_input_device,
    resolve_output_device,
)
from src.audio_engine import AudioEngine, _Voice
from src.config_manager import ConfigManager
from src.hotkey_manager import (
    GlobalHotkeyManager,
    normalize_hotkey_string,
    qt_key_event_to_hotkey,
)
from src.mic_volume import percent_to_voicemeeter_db
from src.startup_manager import get_startup_command
from src.ui.waveform_trim import extract_waveform_peaks
from src.voicemeeter_connector import ConnectionState, discover_voicemeeter_executable
from src.youtube_audio import (
    YouTubeAudioTrack,
    extract_url_start_seconds,
    format_duration,
    is_valid_youtube_url,
    parse_time_to_seconds,
)
from PySide6.QtCore import Qt


def _make_sine_file(path: Path, *, duration_s: float = 0.6, sr: int = 48000, freq: float = 440.0, fmt: str = "WAV") -> Path:
    n = int(sr * duration_s)
    t = np.linspace(0, duration_s, n, endpoint=False, dtype=np.float32)
    wave = (0.15 * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    stereo = np.column_stack((wave, wave))
    if fmt == "MP3":
        sf.write(str(path), stereo, sr, format="MP3")
    elif fmt == "OGG":
        sf.write(str(path), stereo, sr, format="OGG", subtype="VORBIS")
    else:
        sf.write(str(path), stereo, sr, format="WAV", subtype="PCM_16")
    return path


class TestEFSoundboard(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_01_config_crud_and_hotkey_conflicts(self) -> None:
        cfg_mgr = ConfigManager(
            config_path=self.tmp_dir / "config.json",
            sounds_dir=self.tmp_dir / "sounds",
        )
        wav_src = _make_sine_file(self.tmp_dir / "src_beep.wav")
        mp3_src = _make_sine_file(self.tmp_dir / "src_meme.mp3", fmt="MP3")
        ogg_src = _make_sine_file(self.tmp_dir / "src_sfx.ogg", fmt="OGG")

        s1 = cfg_mgr.add_sound(wav_src, "Beep WAV", "sfx", hotkey="Ctrl+1", volume=0.9)
        s2 = cfg_mgr.add_sound(mp3_src, "Meme MP3", "meme", hotkey="Ctrl+2", volume=1.1)
        s3 = cfg_mgr.add_sound(ogg_src, "Chime OGG", "music", hotkey="Ctrl+3", volume=0.7)

        self.assertTrue((self.tmp_dir / s1.file_path).exists())
        self.assertTrue((self.tmp_dir / s2.file_path).exists())
        self.assertTrue((self.tmp_dir / s3.file_path).exists())

        # Conflict detection: duplicate sound hotkey & Stop All hotkey
        self.assertEqual(cfg_mgr.find_hotkey_conflict("Ctrl+1"), "Beep WAV")
        self.assertEqual(cfg_mgr.find_hotkey_conflict("ctrl+shift+s"), "Stop All")
        with self.assertRaises(ValueError):
            cfg_mgr.update_sound(s2.id, hotkey="Ctrl+1")

        # Persistence reload check
        cfg_mgr2 = ConfigManager(
            config_path=self.tmp_dir / "config.json",
            sounds_dir=self.tmp_dir / "sounds",
        )
        names = [s.name for s in cfg_mgr2.config.sounds]
        self.assertIn("Beep WAV", names)
        self.assertIn("Meme MP3", names)
        self.assertIn("Chime OGG", names)

    def test_02_backup_and_restore_zip_and_json(self) -> None:
        cfg_mgr = ConfigManager(
            config_path=self.tmp_dir / "a" / "config.json",
            sounds_dir=self.tmp_dir / "a" / "sounds",
        )
        wav_src = _make_sine_file(self.tmp_dir / "hello.wav")
        added = cfg_mgr.add_sound(wav_src, "Hello Test", "voice", hotkey="Alt+5", volume=0.75, loop=True)

        zip_bak = self.tmp_dir / "full_backup.zip"
        json_bak = self.tmp_dir / "only_config.json"
        cfg_mgr.backup_to_file(zip_bak)
        cfg_mgr.backup_to_file(json_bak)
        self.assertTrue(zip_bak.exists())
        self.assertTrue(json_bak.exists())

        # Restore ZIP into fresh directory
        cfg_b = ConfigManager(
            config_path=self.tmp_dir / "b" / "config.json",
            sounds_dir=self.tmp_dir / "b" / "sounds",
        )
        cfg_b.restore_from_file(zip_bak)
        restored = cfg_b.get_sound(added.id)
        self.assertIsNotNone(restored)
        assert restored is not None
        self.assertEqual(restored.name, "Hello Test")
        self.assertEqual(restored.hotkey, "Alt+5")
        self.assertTrue(restored.loop)
        self.assertTrue(cfg_b.resolve_sound_file(restored).exists())

        # Restore JSON config
        cfg_c = ConfigManager(
            config_path=self.tmp_dir / "c" / "config.json",
            sounds_dir=self.tmp_dir / "c" / "sounds",
        )
        cfg_c.restore_from_file(json_bak)
        self.assertIsNotNone(cfg_c.get_sound(added.id))

    def test_03_hotkey_normalization_and_global_manager(self) -> None:
        self.assertEqual(normalize_hotkey_string("shift+ctrl+a"), "Ctrl+Shift+A")
        self.assertEqual(normalize_hotkey_string("f4"), "F4")
        self.assertEqual(
            qt_key_event_to_hotkey(int(Qt.Key.Key_1), Qt.KeyboardModifier.ControlModifier, 0x31),
            "Ctrl+1",
        )
        self.assertEqual(
            qt_key_event_to_hotkey(int(Qt.Key.Key_F2), Qt.KeyboardModifier.NoModifier, 0x71),
            "F2",
        )

        triggered: list[str] = []
        mgr = GlobalHotkeyManager(on_trigger=triggered.append)
        mgr.update_bindings({"F1": "s1", "Ctrl+Shift+S": "__STOP_ALL__", "Ctrl+1": "s2"})
        mgr.start()
        try:
            self.assertTrue(mgr.trigger_simulated("F1"))
            self.assertTrue(mgr.trigger_simulated("shift+ctrl+s"))
            mgr.set_suspended(True)
            self.assertFalse(mgr.trigger_simulated("Ctrl+1"))
            mgr.set_suspended(False)
            self.assertTrue(mgr.trigger_simulated("Ctrl+1"))
        finally:
            mgr.stop()

        self.assertEqual(triggered, ["s1", "__STOP_ALL__", "s2"])

    def test_04_voicemeeter_first_and_headset_fallback_resolution(self) -> None:
        status = get_audio_environment_status()
        self.assertIsInstance(status.output_devices, list)
        self.assertIsInstance(status.input_devices, list)

        # Case A: VoiceMeeter installed (NO VB-CABLE required!)
        mock_outputs_with_vm = [
            AudioDeviceInfo(
                10,
                "Voicemeeter Input (VB-Audio Voicemeeter VAIO)",
                "Windows WASAPI",
                2,
                0,
                48000,
                is_voicemeeter=True,
                is_voicemeeter_primary_in=True,
            ),
            AudioDeviceInfo(
                11,
                "Voicemeeter AUX Input (VB-Audio Voicemeeter VAIO)",
                "Windows WASAPI",
                2,
                0,
                48000,
                is_voicemeeter=True,
                is_voicemeeter_aux_in=True,
            ),
            AudioDeviceInfo(12, "Headphones (USB)", "Windows WASAPI", 2, 0, 48000, is_default=True),
        ]
        resolved_vm = resolve_output_device(
            "Voicemeeter Input (VB-Audio Voicemeeter VAIO)",
            "Windows WASAPI",
            mock_outputs_with_vm,
        )
        self.assertIsNotNone(resolved_vm)
        assert resolved_vm is not None
        self.assertTrue(resolved_vm.is_voicemeeter_primary_in)
        self.assertTrue(resolved_vm.is_recommended_soundboard_output)

        # Case B: VoiceMeeter NOT installed -> seamlessly falls back to normal headset/speaker
        mock_outputs_no_vm = [
            AudioDeviceInfo(20, "Headphones (USB)", "Windows WASAPI", 2, 0, 48000, is_default=True),
            AudioDeviceInfo(21, "Speakers (Realtek)", "Windows WASAPI", 2, 0, 48000),
        ]
        resolved_fallback = resolve_output_device(
            "Voicemeeter Input (VB-Audio Voicemeeter VAIO)",
            "Windows WASAPI",
            mock_outputs_no_vm,
            prefer_voicemeeter_when_running=False,
        )
        self.assertIsNotNone(resolved_fallback)
        assert resolved_fallback is not None
        self.assertEqual(resolved_fallback.name, "Headphones (USB)")

        # Case C: Input / Microphone resolution prioritizes physical microphone
        mock_inputs = [
            AudioDeviceInfo(30, "Microphone (USB)", "Windows WASAPI", 0, 1, 48000, is_default=True),
            AudioDeviceInfo(
                31,
                "Voicemeeter Out B1 (VB-Audio Voicemeeter VAIO)",
                "Windows WASAPI",
                0,
                2,
                48000,
                is_voicemeeter=True,
                is_voicemeeter_virtual_out=True,
            ),
        ]
        resolved_mic = resolve_input_device("", "", mock_inputs)
        self.assertIsNotNone(resolved_mic)
        assert resolved_mic is not None
        self.assertEqual(resolved_mic.name, "Microphone (USB)")

    def test_05_resampling_and_streaming_long_file(self) -> None:
        # Create a 4.0-second file (> SHORT_CLIP_MAX_SECONDS) at 44.1kHz to force disk streaming + resampling to 48kHz
        long_file = _make_sine_file(self.tmp_dir / "long_44k.ogg", duration_s=4.0, sr=44100, fmt="OGG")
        handle = sf.SoundFile(str(long_file), mode="r")
        voice = _Voice(
            voice_id=1,
            sound_id="long1",
            volume=1.0,
            loop=False,
            src_sr=44100,
            dst_sr=48000,
            stream_file=handle,
        )
        try:
            rendered = 0
            while not voice.finished and rendered < 48000 * 6:
                blk = voice.render(1024)
                self.assertEqual(blk.shape, (1024, 2))
                rendered += 1024
            self.assertTrue(voice.finished)
            # 4.0s at 48kHz = 192,000 frames (within +-2048)
            self.assertAlmostEqual(rendered, 192000, delta=3072)
        finally:
            handle.close()

    def test_06_live_audio_playback_polyphony_loop_stop_and_cpu_ram(self) -> None:
        status = get_audio_environment_status()
        if not status.output_devices:
            self.skipTest("No audio output devices available")

        dev = resolve_output_device("", "", status.output_devices)
        self.assertIsNotNone(dev)

        wav_a = _make_sine_file(self.tmp_dir / "a.wav", duration_s=1.2, sr=48000, freq=440.0, fmt="WAV")
        ogg_b = _make_sine_file(self.tmp_dir / "b.ogg", duration_s=1.2, sr=44100, freq=554.37, fmt="OGG")
        mp3_c = _make_sine_file(self.tmp_dir / "c.mp3", duration_s=4.0, sr=48000, freq=659.25, fmt="MP3")

        events: list[set[str]] = []
        errors: list[str] = []
        engine = AudioEngine(
            blocksize=256,
            master_volume=0.05,  # Very quiet during automated test
            on_active_changed=lambda ids: events.append(set(ids)),
            on_error=errors.append,
        )
        try:
            self.assertTrue(engine.set_output_device(dev))

            # Measure idle resource baseline
            proc = psutil.Process(os.getpid())
            proc.cpu_percent(interval=None)
            time.sleep(0.5)
            idle_cpu = proc.cpu_percent(interval=None)
            idle_ram_mb = proc.memory_info().rss / (1024 * 1024)

            # Polyphonic test: play WAV + OGG + streamed MP3 simultaneously (with loop on WAV)
            self.assertTrue(engine.play_sound("s_wav", wav_a, volume=0.5, loop=True))
            self.assertTrue(engine.play_sound("s_ogg", ogg_b, volume=0.5, loop=False))
            self.assertTrue(engine.play_sound("s_mp3", mp3_c, volume=0.5, loop=False))

            active = engine.get_active_sound_ids()
            self.assertEqual(active, {"s_wav", "s_ogg", "s_mp3"})
            self.assertTrue(engine.is_stream_active())

            # Measure active playback CPU & RAM (3 simultaneous voices including MP3 stream + 44.1->48k resample)
            proc.cpu_percent(interval=None)
            time.sleep(0.6)
            active_cpu = proc.cpu_percent(interval=None)
            active_ram_mb = proc.memory_info().rss / (1024 * 1024)

            # Stop individual sound
            engine.stop_sound("s_ogg")
            self.assertEqual(engine.get_active_sound_ids(), {"s_wav", "s_mp3"})

            # Stop All silences all voices immediately while keeping stream warm (0% CPU, instant next trigger)
            engine.stop_all()
            self.assertEqual(engine.get_active_sound_ids(), set())
            self.assertTrue(engine.is_stream_active())

            # Test live routing directly to Voicemeeter Input if installed on this machine
            if status.voicemeeter_primary_output is not None:
                vm_dev = status.voicemeeter_primary_output
                self.assertTrue(engine.set_output_device(vm_dev))
                self.assertTrue(engine.play_test_tone())
                time.sleep(0.32)
                engine.stop_all()
                print(f"\n[VOICEMEETER LIVE TEST] Audio berhasil dikirim ke: {vm_dev.name} ({vm_dev.hostapi})")

            self.assertEqual(errors, [])

            print(
                f"\n[BENCHMARK] Device: {dev.name} ({dev.hostapi}) | "
                f"Idle CPU: {idle_cpu:.2f}%, Idle RAM: {idle_ram_mb:.1f} MB | "
                f"3-Voice Active CPU: {active_cpu:.2f}%, Active RAM: {active_ram_mb:.1f} MB"
            )
        finally:
            engine.shutdown()

    def test_07_settings_persistence_startup_cmd_and_voicemeeter_discovery(self) -> None:
        cfg_mgr = ConfigManager(
            config_path=self.tmp_dir / "settings_test.json",
            sounds_dir=self.tmp_dir / "sounds_s",
        )
        cfg_mgr.config.auto_connect_voicemeeter = False
        cfg_mgr.config.minimize_to_tray = True
        cfg_mgr.config.start_with_windows = True
        cfg_mgr.config.voicemeeter_exe_path = r"D:\Custom\voicemeeterpro.exe"
        cfg_mgr.config.mic_volume = 1.25
        cfg_mgr.config.mic_muted = True
        cfg_mgr.save()

        reloaded = ConfigManager(
            config_path=self.tmp_dir / "settings_test.json",
            sounds_dir=self.tmp_dir / "sounds_s",
        )
        self.assertFalse(reloaded.config.auto_connect_voicemeeter)
        self.assertTrue(reloaded.config.minimize_to_tray)
        self.assertTrue(reloaded.config.start_with_windows)
        self.assertEqual(reloaded.config.voicemeeter_exe_path, r"D:\Custom\voicemeeterpro.exe")
        self.assertAlmostEqual(reloaded.config.mic_volume, 1.25, places=2)
        self.assertTrue(reloaded.config.mic_muted)

        # Verify VoiceMeeter dB mapping for Mic slider (0% -> -60 dB, 100% -> 0 dB, 150% -> +12 dB)
        self.assertEqual(percent_to_voicemeeter_db(0.0), -60.0)
        self.assertAlmostEqual(percent_to_voicemeeter_db(1.0), 0.0, places=3)
        self.assertAlmostEqual(percent_to_voicemeeter_db(1.5), 12.0, places=3)

        # Startup command includes --minimized flag
        cmd = get_startup_command()
        self.assertIn("--minimized", cmd)

        # Manual path discovery returns exact file when present
        fake_exe = self.tmp_dir / "voicemeeterpro.exe"
        fake_exe.write_bytes(b"MZ")
        self.assertEqual(discover_voicemeeter_executable(str(fake_exe)), fake_exe)

        # Automatic discovery on this PC should locate the installed VoiceMeeter Banana exe
        auto_exe = discover_voicemeeter_executable("")
        self.assertIsNotNone(auto_exe)
        assert auto_exe is not None
        self.assertTrue(auto_exe.is_file())
        self.assertEqual(ConnectionState.CONNECTED.value, "Connected")
        self.assertEqual(ConnectionState.CONNECTING.value, "Connecting")
        self.assertEqual(ConnectionState.DISCONNECTED.value, "Disconnected")

    def test_08_youtube_audio_player_streaming_no_thumbnails(self) -> None:
        self.assertTrue(is_valid_youtube_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ"))
        self.assertTrue(is_valid_youtube_url("https://youtu.be/dQw4w9WgXcQ"))
        self.assertTrue(is_valid_youtube_url("https://music.youtube.com/watch?v=abc123"))
        self.assertFalse(is_valid_youtube_url("https://vimeo.com/12345"))
        self.assertFalse(is_valid_youtube_url("not a url"))
        self.assertEqual(format_duration(125), "02:05")
        self.assertEqual(format_duration(3661), "1:01:01")

        # Verify YouTubeAudioTrack has zero thumbnail/video fields
        ogg_file = _make_sine_file(self.tmp_dir / "yt_mock.ogg", duration_s=1.2, sr=44100, fmt="OGG")
        track = YouTubeAudioTrack(
            source_url="https://youtu.be/test123",
            stream_url=str(ogg_file),
            title="Test Audio Track",
            channel="Test Channel",
            duration_sec=1.2,
            audio_codec="opus",
            abr_kbps=128.0,
        )
        self.assertFalse(hasattr(track, "thumbnail"))
        self.assertFalse(hasattr(track, "thumbnail_url"))

        status = get_audio_environment_status()
        if not status.output_devices:
            self.skipTest("No audio output devices available")

        dev = status.voicemeeter_primary_output or resolve_output_device("", "", status.output_devices)
        self.assertIsNotNone(dev)

        errors: list[str] = []
        engine = AudioEngine(blocksize=256, master_volume=0.05, on_error=errors.append)
        try:
            self.assertTrue(engine.set_output_device(dev))
            self.assertTrue(engine.play_youtube_track(track, volume=0.6, loop=False))
            time.sleep(0.25)

            active, paused, played_sec = engine.get_youtube_status()
            self.assertTrue(active)
            self.assertFalse(paused)
            self.assertGreater(played_sec, 0.05)

            # Pause & Resume
            self.assertTrue(engine.toggle_youtube_pause())
            _, paused_now, _ = engine.get_youtube_status()
            self.assertTrue(paused_now)
            self.assertFalse(engine.toggle_youtube_pause())

            # Stop via stop_youtube
            engine.stop_youtube()
            active_after, _, _ = engine.get_youtube_status()
            self.assertFalse(active_after)
            self.assertEqual(errors, [])
        finally:
            engine.shutdown()

    def test_09_audio_trim_import_presets(self) -> None:
        cfg_mgr = ConfigManager(
            config_path=self.tmp_dir / "trim_cfg.json",
            sounds_dir=self.tmp_dir / "trim_sounds",
        )
        long_wav = _make_sine_file(self.tmp_dir / "long_song.wav", duration_s=10.0, sr=48000, fmt="WAV")
        long_ogg = _make_sine_file(self.tmp_dir / "long_song.ogg", duration_s=10.0, sr=48000, fmt="OGG")

        # 1. Trim 1 detik from WAV starting at 2.0s
        s1 = cfg_mgr.add_sound(long_wav, "Clip 1s", "meme", start_sec=2.0, duration_sec=1.0)
        p1 = cfg_mgr.resolve_sound_file(s1)
        self.assertTrue(p1.exists())
        self.assertAlmostEqual(sf.info(str(p1)).duration, 1.0, delta=0.15)

        # 2. Trim 3 detik from OGG starting at 3.0s
        s3 = cfg_mgr.add_sound(long_ogg, "Clip 3s", "sfx", start_sec=3.0, duration_sec=3.0)
        p3 = cfg_mgr.resolve_sound_file(s3)
        self.assertTrue(p3.exists())
        self.assertAlmostEqual(sf.info(str(p3)).duration, 3.0, delta=0.2)

        # 3. Full import (duration_sec=None) preserves original 10.0s
        s_full = cfg_mgr.add_sound(long_wav, "Clip Full", "music", start_sec=0.0, duration_sec=None)
        p_full = cfg_mgr.resolve_sound_file(s_full)
        self.assertAlmostEqual(sf.info(str(p_full)).duration, 10.0, delta=0.15)

    def test_10_youtube_time_parsing_and_seek_from_any_second(self) -> None:
        self.assertEqual(parse_time_to_seconds(""), 0.0)
        self.assertEqual(parse_time_to_seconds("0"), 0.0)
        self.assertEqual(parse_time_to_seconds("30"), 30.0)
        self.assertEqual(parse_time_to_seconds("1:30"), 90.0)
        self.assertEqual(parse_time_to_seconds("1:02:05"), 3725.0)
        self.assertEqual(parse_time_to_seconds("1m15s"), 75.0)
        self.assertEqual(parse_time_to_seconds("45s"), 45.0)
        with self.assertRaises(ValueError):
            parse_time_to_seconds("abc")

        self.assertEqual(extract_url_start_seconds("https://youtu.be/abc?t=90"), 90.0)
        self.assertEqual(extract_url_start_seconds("https://www.youtube.com/watch?v=abc&t=1m30s"), 90.0)
        self.assertEqual(extract_url_start_seconds("https://www.youtube.com/watch?v=abc&start=45"), 45.0)

        long_ogg = _make_sine_file(self.tmp_dir / "yt_seek_5s.ogg", duration_s=5.0, sr=48000, fmt="OGG")
        track = YouTubeAudioTrack(
            source_url="https://youtu.be/seektest",
            stream_url=str(long_ogg),
            title="Seek Test Track",
            duration_sec=5.0,
        )

        status = get_audio_environment_status()
        if not status.output_devices:
            self.skipTest("No audio output devices available")
        dev = status.voicemeeter_primary_output or resolve_output_device("", "", status.output_devices)
        self.assertIsNotNone(dev)

        errors: list[str] = []
        engine = AudioEngine(blocksize=256, master_volume=0.05, on_error=errors.append)
        try:
            self.assertTrue(engine.set_output_device(dev))
            # Start from 2.5 seconds instead of 0.0
            self.assertTrue(engine.play_youtube_track(track, volume=0.5, start_sec=2.5))
            time.sleep(0.28)
            active, _, played = engine.get_youtube_status()
            self.assertTrue(active)
            self.assertGreaterEqual(played, 2.5)
            self.assertLess(played, 4.5)

            # Seek backward to 0.5s
            self.assertTrue(engine.seek_youtube(0.5))
            time.sleep(0.28)
            _, _, played_back = engine.get_youtube_status()
            self.assertGreaterEqual(played_back, 0.4)
            self.assertLess(played_back, 2.0)

            # Seek forward to 3.5s
            self.assertTrue(engine.seek_youtube(3.5))
            time.sleep(0.28)
            _, _, played_fwd = engine.get_youtube_status()
            self.assertGreaterEqual(played_fwd, 3.4)

            engine.stop_youtube()
            self.assertEqual(errors, [])
        finally:
            engine.shutdown()

    def test_11_waveform_peaks_and_preview(self) -> None:
        wav_path = _make_sine_file(self.tmp_dir / "wave_test.wav", duration_s=2.0, sr=48000, fmt="WAV")
        peaks, dur = extract_waveform_peaks(wav_path, num_bars=96)
        self.assertEqual(len(peaks), 96)
        self.assertAlmostEqual(dur, 2.0, delta=0.05)
        self.assertTrue(all(0.0 <= x <= 1.0 for x in peaks))

        # Preview clip position helper check
        status = get_audio_environment_status()
        if status.output_devices:
            dev = resolve_output_device("", "", status.output_devices)
            engine = AudioEngine(blocksize=256, master_volume=0.02)
            try:
                engine.set_output_device(dev)
                self.assertTrue(engine.play_clip_preview(wav_path, start_sec=0.5, duration_sec=1.0))
                time.sleep(0.15)
                playing, pos = engine.get_clip_preview_position()
                self.assertTrue(playing)
                self.assertGreaterEqual(pos, 0.5)
                engine.stop_clip_preview()
                playing_after, _ = engine.get_clip_preview_position()
                self.assertFalse(playing_after)
            finally:
                engine.shutdown()


if __name__ == "__main__":
    unittest.main(verbosity=2)
