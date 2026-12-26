"""Main window with an off-screen Qt platform, a null video output and the fake BDA daemon."""
from __future__ import annotations

import os
import sys
import time

import pytest

from conftest import SAMPLE_TS, needs_libmpv

pytestmark = needs_libmpv

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_daemon.py")


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def pump(app, seconds: float, until=None) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        if until is not None and until():
            return True
        time.sleep(0.01)
    return until is None


def seed_channels(*phys):
    from skytv.psip import AudioTrackInfo, VirtualChannel
    from skytv.storage import StorageManager

    st = StorageManager()
    st.channels = [
        VirtualChannel(
            input_type="air", phys_channel=p, major=p, minor=1, name=f"CH{p}", program_number=1,
            source_id=1, video_pid=0x11, pcr_pid=0x11, audio_tracks=[AudioTrackInfo(pid=0x14)],
        )
        for p in phys
    ]
    st.save_channels()
    return st.channels


@pytest.fixture
def window(app, monkeypatch, tmp_path):
    import skytv.engine as engine_mod
    from skytv.main_window import MainWindow

    monkeypatch.setenv("FAKE_DAEMON_LOG", str(tmp_path / "daemon.log"))
    created = []

    def make(mode: str = "ok", channels=(14, 15)):
        monkeypatch.setattr(engine_mod, "get_daemon_command", lambda: [sys.executable, FAKE, mode])
        seed_channels(*channels)
        win = MainWindow()
        created.append(win)
        win.show()
        return win

    yield make
    for win in created:
        win._quitting = True
        win.close()
    pump(app, 0.1)


def test_window_starts_and_reports_a_missing_tuner_instead_of_freezing(app, window):
    win = window("busy")
    started = time.monotonic()
    assert pump(app, 10, until=lambda: win.lbl_st_mode.text().startswith("오류"))
    assert time.monotonic() - started < 8
    assert "튜너" in win.lbl_st_mode.text()
    assert win.tbl_channels.rowCount() == 2
    win._quitting = True
    win.close()
    assert win._cleaned_up


def test_dual_mono_modes_are_accepted_by_libmpv(app, window):
    win = window("busy")
    seen = {}
    for idx in range(win.cmb_dual_mono.count()):
        win.cmb_dual_mono.setCurrentIndex(idx)
        win._apply_audio_channel_mode()               # what the combo's "activated" signal calls
        pump(app, 0.05)
        seen[win.cmb_dual_mono.currentData()] = win.mpv.af
    assert seen["stereo"] == []
    # v1.0.0 passed "pan=stereo|c0=c0|c1=c0", which libmpv rejects, so left/right never changed anything
    assert len(seen["left"]) == 1 and len(seen["right"]) == 1
    assert seen["left"] != seen["right"]


def test_recorded_file_plays_and_audio_selection_resets_on_live(app, window):
    win = window("ok")
    win.play_recorded_file(SAMPLE_TS)
    assert pump(app, 15, until=lambda: bool(win.mpv.width) and (win.mpv.time_pos or 0) > 0.1)
    assert (win.mpv.width, win.mpv.height) == (352, 240)
    assert sum(1 for t in win.mpv.track_list if t["type"] == "audio") == 2
    win.mpv.aid = 2
    pump(app, 0.2)
    assert win.tune_to_channel(win.storage.channels[0]) is True
    assert win.mpv.aid in ("auto", False, 1, None)   # not stuck on the file's second track
    assert win.cmb_audio_track.currentIndex() == 0
    assert win.file_playback_mode is False


def test_channel_change_is_refused_while_recording(app, window):
    win = window("ok")
    ch14, ch15 = win.storage.channels[:2]
    assert win.tune_to_channel(ch14) is True
    win.toggle_recording()
    assert win.engine.is_recording
    rec_path = win.engine.recording_path
    assert win.tune_to_channel(ch15) is False        # one tuner: the file would silently change programme
    assert win.engine.current_channel.phys_channel == 14 and win.engine.is_recording
    assert pump(app, 8, until=lambda: win.engine.recording_bytes > 0)
    win.toggle_recording()
    assert not win.engine.is_recording and os.path.isfile(rec_path)
    assert win.tune_to_channel(ch15) is True


def test_timed_recording_end_brings_the_ui_back_in_sync(app, window):
    win = window("ok")
    win.tune_to_channel(win.storage.channels[0])
    assert win.engine.start_recording(duration_minutes=1)
    win._update_rec_button_style(True)
    assert pump(app, 8, until=lambda: win.engine.recording_bytes > 0)
    win.engine.recording_auto_stop_at = time.time() + 0.1
    assert pump(app, 8, until=lambda: not win.engine.is_recording)
    pump(app, 0.3)
    assert win.tbl_recs.rowCount() == 1              # v1.0.0 left the REC button and list stale


def test_schedule_for_a_missing_channel_frees_the_scheduler(app, window):
    from skytv.scheduler import RecordingSchedule

    win = window("ok")
    job = RecordingSchedule(
        title="gone", channel_key="air:77:1:17", channel_label="77-1",
        start_iso="2020-01-01T00:00:00", end_iso="2099-01-01T00:00:00",
    )
    win.scheduler.schedules.append(job)
    win.scheduler.active_job = job
    win._on_schedule_start_ui(job)
    assert win.scheduler.active_job is None
    assert "예약 실행 실패" in win.lbl_st_mode.text()


def test_deleting_a_channel_survives_live_rediscovery(app, window):
    win = window("ok")
    ch14 = win.storage.channels[0]
    win.tune_to_channel(win.storage.channels[1])     # watch RF 15
    win.tbl_channels.selectRow(0)
    target = win._selected_channel() if hasattr(win, "_selected_channel") else ch14
    win.storage.delete_channel(target.key)
    win.refresh_channel_table()
    remaining = {c.key for c in win.storage.channels}
    assert target.key not in remaining
    win.engine.storage.merge_discovered_channels([target], respect_deleted=True)
    assert target.key not in {c.key for c in win.storage.channels}


def test_quit_from_the_tray_ends_the_event_loop(app, window):
    from PySide6.QtCore import QTimer

    win = window("busy")
    pump(app, 0.5)
    win.hide()                                       # as if minimised to the tray
    timed_out = []
    QTimer.singleShot(200, win._quit_app)
    guard = QTimer()
    guard.setSingleShot(True)
    guard.timeout.connect(lambda: (timed_out.append(True), app.quit()))
    guard.start(8000)
    app.exec()
    guard.stop()
    assert not timed_out                             # a hidden window must still be able to quit the app
    assert win._cleaned_up
