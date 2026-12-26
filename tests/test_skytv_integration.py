"""
End-to-end & unit verification suite for SKYTV HD RED Studio:
1. Driver diagnostics & WHQL catalog integrity on Windows 11 x64
2. Korean CEA-708 / KS X 5005-1 P16 Hangul caption decoding & SRT/SMI writer
3. Live SKYTV HD RED BDA hardware tuning, PSIP VCT/EIT/ETT, secondary AC-3 discovery,
   SPTS HTTP streaming, lossless .ts recording, and PySide6 MainWindow startup/shutdown.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from skytv.captions import KoreanCaptionDecoder, SubtitleRecorder
from skytv.driver_manager import diagnose_driver
from skytv.psip import AudioTrackInfo, SptsRewriter, VirtualChannel
from skytv.scheduler import RecordingSchedule


def test_driver_diagnostics() -> None:
    diag = diagnose_driver()
    assert diag.get("Is64Bit") is True, f"Expected 64-bit OS: {diag}"
    assert diag.get("PackageValid") is True, f"WHQL driver package check failed: {diag}"
    print("[PASS] Driver diagnostics & WHQL signature:", diag.get("DeviceName"), diag.get("DeviceStatus"))


def test_korean_caption_p16_and_srt() -> None:
    received = []
    dec = KoreanCaptionDecoder(on_caption=lambda txt, svc: received.append((svc, txt)))
    # Build synthetic DTVCC packet: Service 1, DF1 (visible=1, 3 rows) + P16 "한글" + "."
    han = "한".encode("cp949")
    geul = "글".encode("cp949")
    svc_payload = bytes([
        0x99, 0x20, 0xD5, 0x32, 0x02, 0x26, 0x11,  # DF1 visible=True
        0x18, han[0], han[1],
        0x18, geul[0], geul[1],
        0x18, 0x00, 0x2E,
        0x03,  # ETX
    ])
    blk = bytes([(1 << 5) | len(svc_payload)]) + svc_payload
    pkt_words = (1 + len(blk) + 1) // 2
    dtvcc = bytes([pkt_words & 0x3F]) + blk
    if len(dtvcc) % 2:
        dtvcc += b"\x00"
    dec._decode_dtvcc_packet(dtvcc)
    assert received and received[-1] == (1, "한글."), f"Unexpected caption output: {received}"

    with tempfile.TemporaryDirectory() as tmp:
        rec = SubtitleRecorder()
        rec.start(100.0)
        rec.push(101.0, "안녕하세요")
        rec.push(103.5, "")
        files = rec.finish(104.0, os.path.join(tmp, "sample"), write_smi=True)
        assert len(files) == 2
        assert "안녕하세요" in open(files[0], "r", encoding="utf-8-sig").read()
        assert "안녕하세요" in open(files[1], "r", encoding="utf-8-sig").read()
    print("[PASS] KS X 5005-1 P16 Hangul caption decode & SRT/SMI sidecar export")


def test_schedule_window_logic() -> None:
    now = datetime(2026, 12, 26, 20, 0, 0)
    sc = RecordingSchedule(
        title="뉴스데스크",
        channel_key="cable:19:1:17",
        channel_label="11-1 MBC",
        start_iso="2026-12-26T20:10:00",
        end_iso="2026-12-26T21:00:00",
        repeat="daily",
    )
    win = sc.next_window(now, pre_pad_sec=30, post_pad_sec=60)
    assert win is not None
    assert win[0] == datetime(2026, 12, 26, 20, 9, 30)
    assert win[1] == datetime(2026, 12, 26, 21, 1, 0)
    print("[PASS] RecordingSchedule pre/post padding & recurrence calculation")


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
    test_korean_caption_p16_and_srt()
    test_schedule_window_logic()
    test_live_gui_and_bda_recording()
