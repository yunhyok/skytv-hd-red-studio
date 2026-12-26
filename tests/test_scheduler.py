"""Recording scheduler: occurrence calculation, state machine and wake timer arithmetic."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from skytv.scheduler import RecordingSchedule, ScheduleController, WakeTimer, filetime_from_unix
from skytv.storage import StorageManager


class Harness:
    def __init__(self, now: datetime):
        self.now = now
        self.started = []
        self.stopped = []
        self.sleep_due = 0
        self.storage = StorageManager()
        self.storage.settings.pre_padding_sec = 0
        self.storage.settings.post_padding_sec = 0
        self.ctl = self.new_controller()

    def new_controller(self) -> ScheduleController:
        return ScheduleController(
            self.storage,
            on_start_job=lambda j: self.started.append(j.id),
            on_stop_job=lambda j, cancelled: self.stopped.append((j.id, cancelled)),
            on_sleep_timer_due=lambda: setattr(self, "sleep_due", self.sleep_due + 1),
            autostart=False,
            now_fn=lambda: self.now,
        )

    def tick_at(self, when: datetime) -> None:
        self.now = when
        self.ctl.tick()


@pytest.fixture
def h():
    harness = Harness(datetime(2026, 12, 21, 12, 0, 0))  # a Monday
    yield harness
    harness.ctl.shutdown()


def sched(start: str, end: str, **kw) -> RecordingSchedule:
    return RecordingSchedule(title="t", channel_key="air:14:1:17", channel_label="9-1", start_iso=start, end_iso=end, **kw)


def test_filetime_conversion_matches_the_windows_epoch():
    assert filetime_from_unix(0) == 116_444_736_000_000_000
    ts = datetime(2026, 12, 26, 20, 0, 0, tzinfo=timezone.utc).timestamp()
    expected = (datetime(2026, 12, 26, 20, 0, 0) - datetime(1601, 1, 1)) // timedelta(microseconds=1) * 10
    assert filetime_from_unix(ts) == expected


def test_wake_time_is_absolute_and_40_seconds_early():
    now = datetime(2026, 12, 21, 12, 0, 0)
    wake = datetime(2026, 12, 22, 3, 0, 0)
    assert WakeTimer.due_unix(wake, now) == wake.timestamp() - 40
    # a window that opens in 10 s cannot be armed in the past
    assert WakeTimer.due_unix(now + timedelta(seconds=10), now) == now.timestamp() + 5


def test_padding_is_applied_to_the_window():
    sc = sched("2026-12-26T20:10:00", "2026-12-26T21:00:00", repeat="daily")
    win = sc.next_window(datetime(2026, 12, 26, 20, 0, 0), pre_pad_sec=30, post_pad_sec=60)
    assert win == (datetime(2026, 12, 26, 20, 9, 30), datetime(2026, 12, 26, 21, 1, 0))


def test_repeating_schedule_does_not_run_before_its_start_date():
    daily = sched("2026-12-28T20:00:00", "2026-12-28T21:00:00", repeat="daily")
    assert daily.next_window(datetime(2026, 12, 21, 12, 0))[0] == datetime(2026, 12, 28, 20, 0)
    weekly = sched("2026-12-28T20:00:00", "2026-12-28T21:00:00", repeat="weekly", weekdays=[2])  # Wednesdays
    assert weekly.next_window(datetime(2026, 12, 21, 12, 0))[0] == datetime(2026, 12, 30, 20, 0)


def test_weekly_without_weekdays_uses_the_weekday_of_the_start_date():
    weekly = sched("2026-12-22T20:00:00", "2026-12-22T21:00:00", repeat="weekly", weekdays=[])  # a Tuesday
    assert weekly.next_window(datetime(2026, 12, 23, 0, 0))[0] == datetime(2026, 12, 29, 20, 0)


def test_once_schedule_runs_and_is_switched_off_afterwards(h):
    s = sched("2026-12-21T13:00:00", "2026-12-21T14:00:00")
    h.ctl.add_schedule(s)
    assert h.ctl.has_pending() and h.ctl.status_of(s) == "waiting"
    h.tick_at(datetime(2026, 12, 21, 12, 59, 59))
    assert h.started == []
    h.tick_at(datetime(2026, 12, 21, 13, 0, 0))
    assert h.started == [s.id] and h.ctl.status_of(s) == "active"
    h.tick_at(datetime(2026, 12, 21, 13, 30, 0))
    assert h.started == [s.id]                       # not started twice
    h.tick_at(datetime(2026, 12, 21, 14, 0, 0))
    assert h.stopped == [(s.id, False)]
    assert s.enabled is False and h.ctl.status_of(s) == "expired"
    assert h.ctl.has_pending() is False              # the app may now exit instead of hiding in the tray


def test_missed_once_schedule_is_expired_at_startup(h):
    h.storage.save_schedules_raw([sched("2026-12-20T13:00:00", "2026-12-20T14:00:00").__dict__])
    ctl = h.new_controller()
    try:
        assert ctl.schedules[0].enabled is False
        assert ctl.has_pending() is False
    finally:
        ctl.shutdown()


def test_window_across_midnight_runs_once_per_day(h):
    s = sched("2026-12-21T23:30:00", "2026-12-22T00:30:00", repeat="daily")
    h.ctl.add_schedule(s)
    h.tick_at(datetime(2026, 12, 21, 23, 30))
    h.tick_at(datetime(2026, 12, 22, 0, 10))         # after midnight, same occurrence
    assert h.started == [s.id]
    h.tick_at(datetime(2026, 12, 22, 0, 30))
    assert h.stopped == [(s.id, False)]
    h.tick_at(datetime(2026, 12, 22, 0, 31))
    assert h.started == [s.id]                       # the finished occurrence does not restart
    h.tick_at(datetime(2026, 12, 22, 23, 30))
    assert h.started == [s.id, s.id]                 # next evening runs again


def test_recording_resumes_after_restart_inside_the_window(h):
    s = sched("2026-12-21T13:00:00", "2026-12-21T14:00:00", repeat="daily")
    h.ctl.add_schedule(s)
    h.tick_at(datetime(2026, 12, 21, 13, 0))
    assert h.started == [s.id]
    h.ctl.shutdown()                                 # crash / restart in the middle of the window
    h.ctl = h.new_controller()
    h.tick_at(datetime(2026, 12, 21, 13, 20))
    assert h.started == [s.id, s.id]


def test_deleting_the_running_job_cancels_it_without_post_action(h):
    s = sched("2026-12-21T13:00:00", "2026-12-21T14:00:00", post_action="shutdown")
    h.ctl.add_schedule(s)
    h.tick_at(datetime(2026, 12, 21, 13, 0))
    h.ctl.remove_schedule(s.id)
    assert h.stopped == [(s.id, True)]               # cancelled=True: the UI must skip the shutdown
    assert h.ctl.active_job is None
    h.tick_at(datetime(2026, 12, 21, 14, 0))
    assert h.stopped == [(s.id, True)]               # no second stop at the old end time


def test_disabling_the_running_job_stops_it_and_it_stays_stopped(h):
    s = sched("2026-12-21T13:00:00", "2026-12-21T14:00:00", repeat="daily")
    h.ctl.add_schedule(s)
    h.tick_at(datetime(2026, 12, 21, 13, 0))
    h.ctl.set_enabled(s.id, False)
    assert h.stopped == [(s.id, True)]
    h.tick_at(datetime(2026, 12, 21, 13, 5))
    assert h.started == [s.id]


def test_failed_start_releases_the_slot_for_other_schedules(h):
    a = sched("2026-12-21T13:00:00", "2026-12-21T14:00:00")
    b = sched("2026-12-21T13:10:00", "2026-12-21T13:40:00")
    h.ctl.add_schedule(a)
    h.ctl.add_schedule(b)
    h.tick_at(datetime(2026, 12, 21, 13, 0))
    h.ctl.abort_active(a.id)                         # e.g. the channel no longer exists
    h.tick_at(datetime(2026, 12, 21, 13, 10))
    assert h.started == [a.id, b.id]


def test_overlap_is_reported_when_adding(h):
    h.ctl.add_schedule(sched("2026-12-21T13:00:00", "2026-12-21T14:00:00"))
    assert h.ctl.add_schedule(sched("2026-12-21T13:30:00", "2026-12-21T14:30:00")) is not None
    assert h.ctl.add_schedule(sched("2026-12-21T15:00:00", "2026-12-21T16:00:00")) is None


def test_schedules_follow_a_channel_whose_key_changed(h):
    s = sched("2026-12-21T13:00:00", "2026-12-21T14:00:00")
    h.ctl.add_schedule(s)
    h.storage.notify_key_remap({"air:14:1:17": "air:14:3:17"})
    assert s.channel_key == "air:14:3:17"
    assert h.storage.load_schedules_raw()[0]["channel_key"] == "air:14:3:17"


def test_malformed_stored_schedule_is_skipped(h):
    good = sched("2026-12-21T13:00:00", "2026-12-21T14:00:00").__dict__
    h.storage.save_schedules_raw([{"id": "x", "start_iso": "garbage", "end_iso": ""}, good, {"weekdays": 5}])
    ctl = h.new_controller()
    try:
        assert len(ctl.schedules) == 1
        ctl.tick(datetime(2026, 12, 21, 12, 30))     # must not raise
    finally:
        ctl.shutdown()


def test_sleep_timer_fires_once(h):
    h.ctl.set_sleep_timer(10)
    assert h.ctl.remaining_sleep_seconds() == 600
    h.tick_at(h.now + timedelta(minutes=10))
    h.tick_at(h.now + timedelta(minutes=1))
    assert h.sleep_due == 1 and h.ctl.remaining_sleep_seconds() is None
