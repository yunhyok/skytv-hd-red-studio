"""
Closing the window means "not watching": picture, sound and (unless a recording needs it) the
tuner stop while the app waits in the tray. A running recording goes on in stealth and opening
the window again returns to normal live viewing.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta

from conftest import needs_libmpv
from guihelpers import PlayerSpy, pump

pytestmark = needs_libmpv


def _pending_schedule(win, mode: str = "record", hours_ahead: float = 2.0):
    from skytv.scheduler import RecordingSchedule

    start = (datetime.now() + timedelta(hours=hours_ahead)).replace(microsecond=0)
    job = RecordingSchedule(
        title="예약", channel_key=win.storage.channels[0].key, channel_label="14-1", mode=mode,
        start_iso=start.isoformat(), end_iso=(start + timedelta(minutes=30)).isoformat(),
    )
    assert win.scheduler.add_schedule(job) is None
    return job


def _watching(win) -> bool:
    return win.engine.daemon_running and len(win.engine.http._clients) > 0


def _daemon_starts(tmp_path) -> int:
    log = tmp_path / "daemon.log"
    return log.read_text(encoding="utf-8").count("START") if log.exists() else 0


def test_closing_with_a_pending_schedule_stops_the_tv_and_reopening_resumes_it(app, window, tmp_path):
    win = window("ok")
    assert pump(app, 10, until=lambda: _watching(win))            # startup tunes the last channel
    watched = win.engine.current_channel
    spy = PlayerSpy(win)
    _pending_schedule(win)

    win.close()
    assert not win.isVisible() and not win._cleaned_up            # waiting in the tray
    assert spy.last == ("command", "stop")                        # v1.1.0 kept playing: sound without a window
    assert pump(app, 5, until=lambda: win.mpv.idle_active)
    assert not win.engine.daemon_running                          # the tuner is released
    assert win.engine.http._clients == []
    assert not win.engine.is_recording
    assert "수신 중지" in win.lbl_st_mode.text()

    win._restore_from_tray()
    assert win.isVisible()
    assert not win.engine.daemon_running                          # the window appears first, then the tuner starts
    assert pump(app, 10, until=lambda: spy.last == ("play", win.engine.live_url))
    assert pump(app, 10, until=lambda: _watching(win))
    assert win.engine.current_channel.key == watched.key
    assert win.lbl_st_mode.text().startswith("DTV 실시간")
    assert _daemon_starts(tmp_path) == 2                          # stopped on close, started again on reopen


def test_closing_without_anything_to_wait_for_still_quits(app, window):
    win = window("ok")
    assert pump(app, 10, until=lambda: _watching(win))
    win.close()
    assert win._cleaned_up and not win.engine.daemon_running


def test_closing_while_recording_continues_in_stealth_until_the_window_is_reopened(app, window):
    win = window("ok")
    win.storage.settings.minimize_to_tray = False                 # a recording stays alive regardless
    assert pump(app, 10, until=lambda: _watching(win))
    spy = PlayerSpy(win)
    win.toggle_recording()
    rec_path = win.engine.recording_path
    assert win.engine.is_recording and not win.engine.recording_stealth
    assert pump(app, 8, until=lambda: win.engine.recording_bytes > 0)

    win.close()
    assert not win.isVisible() and not win._cleaned_up
    assert win.engine.is_recording and win.engine.recording_path == rec_path
    assert win.engine.recording_stealth is True
    assert spy.last == ("command", "stop")
    assert pump(app, 5, until=lambda: win.mpv.idle_active and not win.engine.http._clients)
    assert win.lbl_st_mode.text().startswith("[스텔스 녹화중]")
    size = win.engine.recording_bytes
    assert pump(app, 8, until=lambda: win.engine.recording_bytes > size)   # still being written

    win._restore_from_tray()
    assert win.isVisible()
    assert win.engine.is_recording and win.engine.recording_path == rec_path   # same file, not restarted
    assert win.engine.recording_stealth is False
    assert spy.last == ("play", win.engine.live_url)
    assert pump(app, 10, until=lambda: _watching(win))
    assert win.lbl_st_mode.text().startswith("DTV 실시간")
    size = win.engine.recording_bytes
    assert pump(app, 8, until=lambda: win.engine.recording_bytes > size)

    win._quitting = True                                          # what "완전 종료" in the tray menu sets
    win.close()
    assert win._cleaned_up and not win.engine.is_recording
    assert os.path.getsize(rec_path) > 0


def test_tray_menu_recording_while_closed_never_shows_or_plays_anything(app, window):
    win = window("ok")
    assert pump(app, 10, until=lambda: _watching(win))
    spy = PlayerSpy(win)
    win.toggle_recording()
    assert pump(app, 8, until=lambda: win.engine.recording_bytes > 0)
    win.close()
    assert win.engine.recording_stealth

    win.toggle_recording()                                        # tray menu: stop
    assert not win.engine.is_recording
    assert not win.engine.daemon_running                          # nothing watched, nothing recorded
    assert ("play", win.engine.live_url) not in spy.calls         # v1.1.0 would have resumed the picture here
    assert not win.isVisible()
    assert win.tbl_recs.rowCount() == 1

    spy.calls.clear()
    win.toggle_recording()                                        # tray menu: start
    assert win.engine.is_recording and win.engine.recording_stealth
    assert win.engine.daemon_running
    assert pump(app, 8, until=lambda: win.engine.recording_bytes > 0)
    assert not any(call[0] == "play" for call in spy.calls)
    assert win.mpv.idle_active

    win._restore_from_tray()
    assert win.engine.is_recording and not win.engine.recording_stealth
    assert spy.last == ("play", win.engine.live_url)


def test_schedules_that_start_while_closed(app, window):
    win = window("ok")
    assert pump(app, 10, until=lambda: _watching(win))
    spy = PlayerSpy(win)
    job = _pending_schedule(win, mode="record")
    win.close()
    assert not win.engine.daemon_running

    win.scheduler.active_job = job
    win._on_schedule_start_ui(job)                                # a plain (non-stealth) recording job
    assert win.engine.is_recording and win.engine.recording_stealth
    assert not any(call[0] == "play" for call in spy.calls)       # no sound from a closed window
    assert pump(app, 8, until=lambda: win.engine.recording_bytes > 0)
    assert not win.isVisible()

    win._on_schedule_stop_ui(job)
    assert not win.engine.is_recording and not win.engine.daemon_running
    assert not any(call[0] == "play" for call in spy.calls)

    watch = _pending_schedule(win, mode="watch", hours_ahead=4.0)
    win.scheduler.active_job = watch
    win._on_schedule_start_ui(watch)                              # a viewing reminder opens the window
    assert win.isVisible() and not win._background
    assert spy.last == ("play", win.engine.live_url)
    assert pump(app, 10, until=lambda: _watching(win))


def test_stealth_recording_that_ends_by_itself_brings_the_picture_back(app, window):
    win = window("ok")
    assert pump(app, 10, until=lambda: _watching(win))
    spy = PlayerSpy(win)
    win._start_stealth_recording_now()
    assert win.engine.recording_stealth and spy.last == ("command", "stop")
    assert pump(app, 8, until=lambda: win.engine.recording_bytes > 0)
    win.engine.recording_auto_stop_at = 1.0                       # the engine's timer ends it
    assert pump(app, 8, until=lambda: not win.engine.is_recording)
    assert pump(app, 3, until=lambda: spy.last == ("play", win.engine.live_url))   # v1.1.0 stayed black


def test_closing_again_right_after_reopening_does_not_start_the_tv(app, window):
    win = window("ok")
    assert pump(app, 10, until=lambda: _watching(win))
    spy = PlayerSpy(win)
    _pending_schedule(win)
    win.close()
    win._restore_from_tray()
    win.close()                                                   # before the delayed tuner start has run
    pump(app, 1.0)
    assert not win.isVisible() and not win.engine.daemon_running
    assert not any(call[0] == "play" for call in spy.calls)
