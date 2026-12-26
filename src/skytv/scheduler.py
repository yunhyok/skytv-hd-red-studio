"""
Scheduled Recording, Conflict Detection, Sleep Timer, and Windows Hardware Wake Timer
(CreateWaitableTimerW with fResume=TRUE for automatic wake from Sleep/Hibernate).
"""
from __future__ import annotations

import ctypes
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
import subprocess
import threading
import time
import uuid
from typing import Callable, List, Optional, Tuple

from .storage import StorageManager


@dataclass
class RecordingSchedule:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    title: str = "예약 녹화"
    channel_key: str = ""
    channel_label: str = ""
    start_iso: str = ""  # YYYY-MM-DDTHH:MM:SS
    end_iso: str = ""    # YYYY-MM-DDTHH:MM:SS
    repeat: str = "once"  # "once" | "daily" | "weekly"
    weekdays: List[int] = field(default_factory=list)  # 0=Mon .. 6=Sun for weekly
    mode: str = "record"  # "record" | "stealth" | "watch"
    post_action: str = "none"  # "none" | "close" | "sleep" | "hibernate" | "shutdown"
    enabled: bool = True
    last_triggered_date: str = ""  # YYYY-MM-DD guard for recurring jobs

    @property
    def start_dt(self) -> datetime:
        return datetime.fromisoformat(self.start_iso)

    @property
    def end_dt(self) -> datetime:
        return datetime.fromisoformat(self.end_iso)

    def next_window(self, now: datetime, pre_pad_sec: int = 0, post_pad_sec: int = 0) -> Optional[Tuple[datetime, datetime]]:
        st0 = self.start_dt
        et0 = self.end_dt
        dur = max(timedelta(minutes=1), et0 - st0)

        if self.repeat == "once":
            s = st0 - timedelta(seconds=pre_pad_sec)
            e = et0 + timedelta(seconds=post_pad_sec)
            return (s, e) if e > now else None

        for day_offset in range(-1, 9):
            cand_date = (now + timedelta(days=day_offset)).date()
            if self.repeat == "weekly" and self.weekdays and cand_date.weekday() not in self.weekdays:
                continue
            s = datetime.combine(cand_date, st0.time()) - timedelta(seconds=pre_pad_sec)
            e = s + dur + timedelta(seconds=pre_pad_sec + post_pad_sec)
            if e > now and self.last_triggered_date != cand_date.isoformat():
                return (s, e)
        return None


class WakeTimer:
    """Win32 Waitable Timer with fResume=TRUE so Windows wakes from Sleep/Hibernate for scheduled recordings."""

    def __init__(self) -> None:
        self._handle: Optional[int] = None
        if hasattr(ctypes, "windll"):
            self._k32 = ctypes.windll.kernel32
            self._k32.CreateWaitableTimerW.restype = ctypes.c_void_p
            self._k32.CreateWaitableTimerW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
            self._k32.SetWaitableTimer.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_longlong),
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_int,
            ]
            self._handle = self._k32.CreateWaitableTimerW(None, True, None)

    def arm(self, wake_at: datetime) -> None:
        if not self._handle:
            return
        delta_sec = max(5.0, (wake_at - datetime.now()).total_seconds() - 40.0)
        # Negative 100-nanosecond intervals = relative due time
        due = ctypes.c_longlong(-int(delta_sec * 10_000_000))
        self._k32.SetWaitableTimer(self._handle, ctypes.byref(due), 0, None, None, True)

    def cancel(self) -> None:
        if self._handle:
            self._k32.CancelWaitableTimer(self._handle)

    def close(self) -> None:
        if self._handle:
            self.cancel()
            self._k32.CloseHandle(ctypes.c_void_p(self._handle))
            self._handle = None


class ScheduleController:
    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001
    ES_AWAYMODE_REQUIRED = 0x00000040

    def __init__(
        self,
        storage: StorageManager,
        on_start_job: Callable[[RecordingSchedule], None],
        on_stop_job: Callable[[RecordingSchedule], None],
        on_sleep_timer_due: Callable[[], None],
    ) -> None:
        self.storage = storage
        self.on_start_job = on_start_job
        self.on_stop_job = on_stop_job
        self.on_sleep_timer_due = on_sleep_timer_due
        self.schedules: List[RecordingSchedule] = [
            RecordingSchedule(**{k: v for k, v in d.items() if k in RecordingSchedule.__dataclass_fields__})
            for d in storage.load_schedules_raw()
        ]
        self.active_job: Optional[RecordingSchedule] = None
        self.active_end_dt: Optional[datetime] = None
        self.sleep_deadline: Optional[datetime] = None
        self._wake_timer = WakeTimer()
        self._running = True
        self._lock = threading.RLock()
        self._rearm_wake_timer()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def save(self) -> None:
        with self._lock:
            self.storage.save_schedules_raw([asdict(s) for s in self.schedules])
            self._rearm_wake_timer()

    def add_schedule(self, item: RecordingSchedule) -> Optional[str]:
        """Add schedule and return optional conflict warning message."""
        with self._lock:
            conflict = self.find_conflict(item)
            self.schedules.append(item)
            self.save()
            return conflict

    def update_schedule(self, item: RecordingSchedule) -> Optional[str]:
        with self._lock:
            for idx, s in enumerate(self.schedules):
                if s.id == item.id:
                    self.schedules[idx] = item
                    break
            conflict = self.find_conflict(item)
            self.save()
            return conflict

    def remove_schedule(self, sched_id: str) -> None:
        with self._lock:
            self.schedules = [s for s in self.schedules if s.id != sched_id]
            self.save()

    def find_conflict(self, target: RecordingSchedule) -> Optional[str]:
        now = datetime.now()
        w1 = target.next_window(now)
        if not w1:
            return None
        for other in self.schedules:
            if other.id == target.id or not other.enabled:
                continue
            w2 = other.next_window(now)
            if not w2:
                continue
            if w1[0] < w2[1] and w2[0] < w1[1]:
                return f"기존 예약 '{other.title}' ({other.channel_label})과 시간이 겹칩니다."
        return None

    def set_sleep_timer(self, minutes: int) -> None:
        with self._lock:
            self.sleep_deadline = datetime.now() + timedelta(minutes=minutes) if minutes > 0 else None

    def remaining_sleep_seconds(self) -> Optional[int]:
        with self._lock:
            if not self.sleep_deadline:
                return None
            return max(0, int((self.sleep_deadline - datetime.now()).total_seconds()))

    def _rearm_wake_timer(self) -> None:
        now = datetime.now()
        pre = self.storage.settings.pre_padding_sec
        post = self.storage.settings.post_padding_sec
        upcoming = []
        for s in self.schedules:
            if not s.enabled:
                continue
            w = s.next_window(now, pre, post)
            if w and w[0] > now:
                upcoming.append(w[0])
        if upcoming:
            self._wake_timer.arm(min(upcoming))
        else:
            self._wake_timer.cancel()

    def _set_prevent_sleep(self, active: bool) -> None:
        if hasattr(ctypes, "windll"):
            flags = (
                self.ES_CONTINUOUS | self.ES_SYSTEM_REQUIRED | self.ES_AWAYMODE_REQUIRED
                if active
                else self.ES_CONTINUOUS
            )
            ctypes.windll.kernel32.SetThreadExecutionState(flags)

    def _loop(self) -> None:
        while self._running:
            time.sleep(1.0)
            now = datetime.now()
            start_cb: Optional[RecordingSchedule] = None
            stop_cb: Optional[RecordingSchedule] = None
            sleep_due = False

            with self._lock:
                if self.sleep_deadline and now >= self.sleep_deadline:
                    self.sleep_deadline = None
                    sleep_due = True

                if self.active_job and self.active_end_dt and now >= self.active_end_dt:
                    stop_cb = self.active_job
                    if stop_cb.repeat == "once":
                        stop_cb.enabled = False
                    self.active_job = None
                    self.active_end_dt = None
                    self._set_prevent_sleep(False)
                    self.save()

                if not self.active_job:
                    pre = self.storage.settings.pre_padding_sec
                    post = self.storage.settings.post_padding_sec
                    for s in self.schedules:
                        if not s.enabled:
                            continue
                        w = s.next_window(now, pre, post)
                        if w and w[0] <= now < w[1]:
                            s.last_triggered_date = now.date().isoformat()
                            self.active_job = s
                            self.active_end_dt = w[1]
                            self._set_prevent_sleep(True)
                            self.save()
                            start_cb = s
                            break

            if stop_cb:
                self.on_stop_job(stop_cb)
            if start_cb:
                self.on_start_job(start_cb)
            if sleep_due:
                self.on_sleep_timer_due()

    @staticmethod
    def execute_power_action(action: str) -> None:
        if action == "hibernate":
            subprocess.Popen(["shutdown.exe", "/h"], creationflags=subprocess.CREATE_NO_WINDOW)
        elif action == "sleep":
            if hasattr(ctypes, "windll"):
                ctypes.windll.PowrProf.SetSuspendState(0, 0, 0)
        elif action == "shutdown":
            subprocess.Popen(["shutdown.exe", "/s", "/t", "15", "/c", "SKYTV HD RED 예약 녹화 완료 후 종료"], creationflags=subprocess.CREATE_NO_WINDOW)

    def shutdown(self) -> None:
        self._running = False
        self._set_prevent_sleep(False)
        self._wake_timer.close()
