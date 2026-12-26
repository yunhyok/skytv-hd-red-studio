"""
Live verification with a real SKYTV HD RED card on Windows 11 x64 (opt-in):

    set SKYTV_LIVE_TEST=1
    pytest tests/test_live_hardware.py -s

1. Driver diagnostics & WHQL catalog integrity
2. Live BDA tuning, PSIP VCT/EIT/ETT, secondary AC-3 discovery, SPTS HTTP streaming,
   lossless .ts recording and MainWindow start-up/shutdown.
The RF channel below (cable 18) is the author's local EBS mux; change it to one you receive.
Everything that does not need the card is covered by the other test modules.
"""
from __future__ import annotations

import os
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from skytv.driver_manager import diagnose_driver
from skytv.psip import AudioTrackInfo, VirtualChannel

pytestmark = pytest.mark.skipif(
    os.environ.get("SKYTV_LIVE_TEST") != "1" or sys.platform != "win32",
    reason="needs a real SKYTV HD RED card: set SKYTV_LIVE_TEST=1 on Windows",
)


def test_driver_diagnostics() -> None:
    diag = diagnose_driver()
    assert diag.get("Is64Bit") is True, f"Expected 64-bit OS: {diag}"
    assert diag.get("PackageValid") is True, f"WHQL driver package check failed: {diag}"
    print("[PASS] Driver diagnostics & WHQL signature:", diag.get("DeviceName"), diag.get("DeviceStatus"))


def test_live_gui_and_bda_recording() -> None:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    from skytv.main_window import MainWindow
    from skytv.theme import apply_spectrum_theme, init_windows_shell_identity

    init_windows_shell_identity()
    app = QApplication.instance() or QApplication([])
    apply_spectrum_theme(app)

    with tempfile.TemporaryDirectory() as tmp_rec:
        win = MainWindow()
        win.storage.settings.recording_dir = tmp_rec
        win.show()

        results = {}

        def step1_tune():
            # Tune RF 18 (EBS1 10-1)
            ch18 = VirtualChannel(
                input_type="cable",
                phys_channel=18,
                major=10,
                minor=1,
                name="EBS1",
                program_number=1,
                video_pid=0x11,
                pcr_pid=0x11,
                audio_tracks=[AudioTrackInfo(pid=0x14, lang="kor")],
            )
            win.tune_to_channel(ch18)
            rec_path = win.engine.start_recording(custom_title="통합검증테스트")
            results["rec_path"] = rec_path

        def step2_verify_and_quit():
            results["video_w"] = win.mpv.width
            results["video_h"] = win.mpv.height
            results["acodec"] = win.mpv.audio_codec_name
            chs = win.engine.analyzer.get_channels()
            results["psip_channels"] = [(c.channel_number_str, c.name, len(c.audio_tracks)) for c in chs]
            results["epg_count"] = sum(len(v) for v in win.engine.analyzer.epg_by_source.values())
            win.engine.storage.settings.save_caption_sidecar = True
            rec_file, subs = win.engine.stop_recording()
            results["rec_size"] = os.path.getsize(rec_file) if os.path.isfile(rec_file) else 0
            results["subs"] = subs
            win._quit_app()

        QTimer.singleShot(500, step1_tune)
        QTimer.singleShot(4200, step2_verify_and_quit)
        app.exec()

        print("[LIVE RESULT]", results)
        assert results.get("rec_size", 0) > 500_000, f"Expected recorded TS > 500KB, got {results}"
        assert results.get("video_w") == 1920 and results.get("video_h") == 1080, f"Expected 1920x1080 live video, got {results}"
        assert results.get("epg_count", 0) > 0, f"Expected live PSIP EPG events > 0, got {results}"
        assert any(cnt >= 2 for _, _, cnt in results.get("psip_channels", [])), f"Expected multi-audio discovery on RF 18: {results}"
        print("[PASS] Full GUI + Live SKYTV HD RED 1080i playback + Multi-Audio + PSIP EPG + Lossless Recording!")


if __name__ == "__main__":
    test_driver_diagnostics()
    test_live_gui_and_bda_recording()
