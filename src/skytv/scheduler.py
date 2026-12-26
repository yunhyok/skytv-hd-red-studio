"""
Scheduled Recording, Conflict Detection, Sleep Timer, and Windows Hardware Wake Timer
(CreateWaitableTimerW with fResume=TRUE for automatic wake from Sleep/Hibernate).
"""
from __future__ import annotations

import ctypes
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
import subprocess
import threading
import time
import uuid
from typing import Callable, Dict, List, Optional, Tuple

from .storage import StorageManager

# 100-nanosecond intervals between 1601-01-01 (FILETIME epoch) and 1970-01-01 (Unix epoch)
_FILETIME_UNIX_EPOCH = 116_444_736_000_000_000


def filetime_from_unix(ts: float) -> int:
    """Unix time (seconds, UTC) -> Windows FILETIME (100 ns units since 1601-01-01 UTC)."""
    return int(round(ts * 10_000_000)) + _FILETIME_UNIX_EPOCH


def _no_window_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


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
    last_triggered_date: str = ""  # occurrence date (YYYY-MM-DD) that was started most recently
    last_done_date: str = ""       # occurrence date that finished or was cancelled; never run again

    @property
    def start_dt(self) -> datetime:
        return datetime.fromisoformat(self.start_iso)

    @property
    def end_dt(self) -> datetime:
        return datetime.fromisoformat(self.end_iso)

    def is_valid(self) -> bool:
        try:
            return self.end_dt > self.start_dt and self.repeat in ("once", "daily", "weekly")
        except (TypeError, ValueError):
            return False

    def effective_weekdays(self) -> List[int]:
        """Weekly schedules without any ticked weekday fall back to the weekday of the start date."""
        days = [d for d in self.weekdays if isinstance(d, int) and 0 <= d <= 6]
        return days or [self.start_dt.weekday()]

    def next_occurrence(
        self, now: datetime, pre_pad_sec: int = 0, post_pad_sec: int = 0
    ) -> Optional[Tuple[str, datetime, datetime]]:
        """(occurrence date, window start, window end) of the next not-yet-finished occurrence."""
        st0 = self.start_dt
        et0 = self.end_dt
        dur = max(timedelta(minutes=1), et0 - st0)
        pre = timedelta(seconds=pre_pad_sec)
        post = timedelta(seconds=post_pad_sec)

        if self.repeat == "once":
            occ = st0.date().isoformat()
            s, e = st0 - pre, st0 + dur + post
            return (occ, s, e) if e > now and self.last_done_date != occ else None

        # Recurring: never before the schedule's own start date; "yesterday" is included so a
        # window that spans midnight is still found after 00:00.
        first: date = max(st0.date(), (now - timedelta(days=1)).date())
        weekdays = self.effective_weekdays() if self.repeat == "weekly" else None
        for day_offset in range(0, 9):
            cand_date = first + timedelta(days=day_offset)
            if weekdays is not None and cand_date.weekday() not in weekdays:
                continue
            base = datetime.combine(cand_date, st0.time())
            s, e = base - pre, base + dur + post
            occ = cand_date.isoformat()
            if e > now and self.last_done_date != occ:
                return (occ, s, e)
        return None

    def next_window(self, now: datetime, pre_pad_sec: int = 0, post_pad_sec: int = 0) -> Optional[Tuple[datetime, datetime]]:
        occ = self.next_occurrence(now, pre_pad_sec, post_pad_sec)
        return (occ[1], occ[2]) if occ else None


class WakeTimer:
    """Win32 Waitable Timer with fResume=TRUE so Windows wakes from Sleep/Hibernate for scheduled recordings."""

    LEAD_SEC = 40.0  # wake this long before the window opens

    def __init__(self) -> None:
        self._handle: Optional[int] = None
        self._k32 = None
        self.last_due_unix: Optional[float] = None
        if hasattr(ctypes, "windll"):
            k32 = ctypes.windll.kernel32
            k32.CreateWaitableTimerW.restype = ctypes.c_void_p
            k32.CreateWaitableTimerW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
            k32.SetWaitableTimer.restype = ctypes.c_int
            k32.SetWaitableTimer.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_longlong),
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_int,
            ]
            # Handles are pointer-sized: without argtypes ctypes would pass a 32-bit int.
            k32.CancelWaitableTimer.restype = ctypes.c_int
            k32.CancelWaitableTimer.argtypes = [ctypes.c_void_p]
            k32.CloseHandle.restype = ctypes.c_int
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            self._k32 = k32
            self._handle = k32.CreateWaitableTimerW(None, True, None)

    @classmethod
    def due_unix(cls, wake_at: datetime, now: datetime) -> float:
        """Absolute wake time: LEAD_SEC before the window, but never less than 5 s from now."""
        return max(now.timestamp() + 5.0, wake_at.timestamp() - cls.LEAD_SEC)

    def arm(self, wake_at: datetime, now: Optional[datetime] = None) -> bool:
        """
        Arm with an ABSOLUTE due time. A relative due time does not count time spent in
        sleep/hibernate on Windows 8 and later (SetWaitableTimer documentation), so a relative
        timer armed before the PC sleeps would fire late or not at all.
        """
        due = self.due_unix(wake_at, now or datetime.now())
        self.last_due_unix = due
        if not self._handle or self._k32 is None:
            return False
        ft = ctypes.c_longlong(filetime_from_unix(due))  # positive = absolute UTC FILETIME
        return bool(self._k32.SetWaitableTimer(self._handle, ctypes.byref(ft), 0, None, None, True))

    def cancel(self) -> None:
        self.last_due_unix = None
        if self._handle and self._k32 is not None:
            self._k32.CancelWaitableTimer(self._handle)

    def close(self) -> None:
        if self._handle and self._k32 is not None:
            self.cancel()
            self._k32.CloseHandle(self._handle)
            self._handle = None


class ScheduleController:
    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001
    ES_AWAYMODE_REQUIRED = 0x00000040

    def __init__(
        self,
        storage: StorageManager,
        on_start_job: Callable[[RecordingSchedule], None],
        on_stop_job: Callable[[RecordingSchedule, bool], None],
        on_sleep_timer_due: Callable[[], None],
        autostart: bool = True,
        now_fn: Callable[[], datetime] = datetime.now,
    ) -> None:
        """
        on_stop_job(job, cancelled): cancelled=True when the running job was deleted, disabled or
        edited away by the user - the recording must stop but the post action must NOT run.
        """
        self.storage = storage
        self.on_start_job = on_start_job
        self.on_stop_job = on_stop_job
        self.on_sleep_timer_due = on_sleep_timer_due
        self._now = now_fn
        self._lock = threading.RLock()
        self.schedules: List[RecordingSchedule] = []
        for d in storage.load_schedules_raw():
            try:
                item = RecordingSchedule(**{k: v for k, v in d.items() if k in RecordingSchedule.__dataclass_fields__})
            except TypeError:
                continue
            if item.is_valid():  # one malformed entry must not stop the scheduler thread
                self.schedules.append(item)
        self.active_job: Optional[RecordingSchedule] = None
        self.active_end_dt: Optional[datetime] = None
        self._active_occ: str = ""
        self.sleep_deadline: Optional[datetime] = None
        self._keep_awake_external = False
        self._awake_applied = False
        self._wake_timer = WakeTimer()
        self._running = True
        storage.key_remap_listeners.append(self.remap_channel_keys)
        with self._lock:
            if self._expire_once_locked(self._now()):
                self._save_locked()
            self._rearm_wake_timer()
        self._thread: Optional[threading.Thread] = None
        if autostart:
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()

    # --- persistence ---
    def _save_locked(self) -> None:
        self.storage.save_schedules_raw([asdict(s) for s in self.schedules])
        self._rearm_wake_timer()

    def save(self) -> None:
        with self._lock:
            self._save_locked()

    def _pads(self) -> Tuple[int, int]:
        return self.storage.settings.pre_padding_sec, self.storage.settings.post_padding_sec

    def _expire_once_locked(self, now: datetime) -> bool:
        """Switch off one-time schedules whose window has passed (they can never run again)."""
        pre, post = self._pads()
        changed = False
        for s in self.schedules:
            if s.enabled and s.repeat == "once" and s is not self.active_job:
                if s.next_occurrence(now, pre, post) is None:
                    s.enabled = False
                    changed = True
        return changed

    # --- queries ---
    def status_of(self, s: RecordingSchedule, now: Optional[datetime] = None) -> str:
        """'active' | 'waiting' | 'expired' | 'disabled'"""
        now = now or self._now()
        with self._lock:
            if self.active_job is not None and self.active_job.id == s.id:
                return "active"
            pre, post = self._pads()
            if s.repeat == "once" and s.next_occurrence(now, pre, post) is None:
                return "expired"
            return "waiting" if s.enabled else "disabled"

    def has_pending(self, now: Optional[datetime] = None) -> bool:
        """True when a job is running or an enabled schedule still has a future occurrence."""
        now = now or self._now()
        with self._lock:
            if self.active_job is not None:
                return True
            pre, post = self._pads()
            return any(s.enabled and s.next_occurrence(now, pre, post) is not None for s in self.schedules)

    def find_conflict(self, target: RecordingSchedule) -> Optional[str]:
        now = self._now()
        if not target.is_valid():
            return None
        w1 = target.next_window(now)
        if not w1:
            return None
        with self._lock:
            for other in self.schedules:
                if other.id == target.id or not other.enabled:
                    continue
                w2 = other.next_window(now)
                if not w2:
                    continue
                if w1[0] < w2[1] and w2[0] < w1[1]:
                    return f"기존 예약 '{other.title}' ({other.channel_label})과 시간이 겹칩니다."
        return None

    # --- edits (UI thread) ---
    def _cancel_active_locked(self) -> Optional[RecordingSchedule]:
        """Stop tracking the running job without marking a one-time schedule as completed."""
        job = self.active_job
        if job is None:
            return None
        job.last_done_date = self._active_occ
        self.active_job = None
        self.active_end_dt = None
        self._active_occ = ""
        return job

    def add_schedule(self, item: RecordingSchedule) -> Optional[str]:
        """Add schedule and return optional conflict warning message."""
        with self._lock:
            conflict = self.find_conflict(item)
            self.schedules.append(item)
            self._save_locked()
            return conflict

    def update_schedule(self, item: RecordingSchedule) -> Optional[str]:
        cancelled: Optional[RecordingSchedule] = None
        with self._lock:
            now = self._now()
            pre, post = self._pads()
            for idx, s in enumerate(self.schedules):
                if s.id != item.id:
                    continue
                same_timing = (
                    s.start_iso == item.start_iso
                    and s.end_iso == item.end_iso
                    and s.repeat == item.repeat
                    and s.weekdays == item.weekdays
                )
                if same_timing:  # only the title/mode/action changed: keep the run history
                    item.last_triggered_date = s.last_triggered_date
                    item.last_done_date = s.last_done_date
                self.schedules[idx] = item
                if self.active_job is s:
                    occ = item.next_occurrence(now, pre, post) if item.enabled else None
                    if occ and occ[1] <= now < occ[2]:
                        # still running under the edited times: follow the new end
                        self.active_job = item
                        self.active_end_dt = occ[2]
                        self._active_occ = occ[0]
                        item.last_triggered_date = occ[0]
                    else:
                        self.active_job = item
                        cancelled = self._cancel_active_locked()
                break
            conflict = self.find_conflict(item)
            self._save_locked()
        if cancelled is not None:
            self.on_stop_job(cancelled, True)
        return conflict

    def remove_schedule(self, sched_id: str) -> None:
        cancelled: Optional[RecordingSchedule] = None
        with self._lock:
            if self.active_job is not None and self.active_job.id == sched_id:
                cancelled = self._cancel_active_locked()
            self.schedules = [s for s in self.schedules if s.id != sched_id]
            self._save_locked()
        if cancelled is not None:
            self.on_stop_job(cancelled, True)

    def set_enabled(self, sched_id: str, enabled: bool) -> None:
        cancelled: Optional[RecordingSchedule] = None
        with self._lock:
            for s in self.schedules:
                if s.id != sched_id:
                    continue
                s.enabled = enabled
                if not enabled and self.active_job is s:
                    cancelled = self._cancel_active_locked()
                elif enabled and s.repeat != "once":
                    s.last_done_date = ""  # re-enabling a repeat lets today's occurrence run again
                break
            self._expire_once_locked(self._now())
            self._save_locked()
        if cancelled is not None:
            self.on_stop_job(cancelled, True)

    def abort_active(self, sched_id: str) -> None:
        """The UI could not start this job (channel gone, tuner unavailable): give the slot back."""
        with self._lock:
            if self.active_job is not None and self.active_job.id == sched_id:
                self._cancel_active_locked()
                self._save_locked()

    def remap_channel_keys(self, remap: Dict[str, str]) -> None:
        """Follow channels whose key changed when PSIP corrected their program number."""
        with self._lock:
            changed = False
            for s in self.schedules:
                if s.channel_key in remap:
                    s.channel_key = remap[s.channel_key]
                    changed = True
            if changed:
                self._save_locked()

    # --- sleep timer / keep-awake ---
    def set_sleep_timer(self, minutes: int) -> None:
        with self._lock:
            self.sleep_deadline = self._now() + timedelta(minutes=minutes) if minutes > 0 else None

    def remaining_sleep_seconds(self) -> Optional[int]:
        with self._lock:
            if not self.sleep_deadline:
                return None
            return max(0, int((self.sleep_deadline - self._now()).total_seconds()))

    def set_keep_awake(self, active: bool) -> None:
        """Keep the PC awake for a manual recording too (applied by the scheduler thread within 1 s)."""
        self._keep_awake_external = bool(active)

    def _rearm_wake_timer(self) -> None:
        now = self._now()
        pre, post = self._pads()
        upcoming = []
        for s in self.schedules:
            if not s.enabled:
                continue
            w = s.next_window(now, pre, post)
            if w and w[0] > now:
                upcoming.append(w[0])
        if upcoming:
            self._wake_timer.arm(min(upcoming), now)
        else:
            self._wake_timer.cancel()

    def _apply_awake(self, want: bool) -> None:
        # SetThreadExecutionState is per thread, so it is only ever called from the loop thread.
        if want == self._awake_applied:
            return
        self._awake_applied = want
        if hasattr(ctypes, "windll"):
            flags = (
                self.ES_CONTINUOUS | self.ES_SYSTEM_REQUIRED | self.ES_AWAYMODE_REQUIRED
                if want
                else self.ES_CONTINUOUS
            )
            ctypes.windll.kernel32.SetThreadExecutionState(flags)

    # --- main loop ---
    def tick(self, now: Optional[datetime] = None) -> None:
        """One scheduler step (the loop calls this every second; tests call it with a fixed time)."""
        now = now or self._now()
        start_cb: Optional[RecordingSchedule] = None
        stop_cb: Optional[RecordingSchedule] = None
        sleep_due = False

        with self._lock:
            if self.sleep_deadline and now >= self.sleep_deadline:
                self.sleep_deadline = None
                sleep_due = True

            dirty = self._expire_once_locked(now)

            job = self.active_job
            if job is not None and self.active_end_dt is not None and now >= self.active_end_dt:
                stop_cb = job
                job.last_done_date = self._active_occ
                if job.repeat == "once":
                    job.enabled = False
                self.active_job = None
                self.active_end_dt = None
                self._active_occ = ""
                dirty = True

            if self.active_job is None:
                pre, post = self._pads()
                for s in self.schedules:
                    if not s.enabled:
                        continue
                    occ = s.next_occurrence(now, pre, post)
                    if occ and occ[1] <= now < occ[2]:
                        # Mark the OCCURRENCE date, not today's date: a window that spans
                        # midnight and starts late must not swallow tonight's run.
                        s.last_triggered_date = occ[0]
                        self.active_job = s
                        self.active_end_dt = occ[2]
                        self._active_occ = occ[0]
                        dirty = True
                        start_cb = s
                        break

            if dirty:
                self._save_locked()
            want_awake = self.active_job is not None or self._keep_awake_external

        self._apply_awake(want_awake)
        if stop_cb:
            self.on_stop_job(stop_cb, False)
        if start_cb:
            self.on_start_job(start_cb)
        if sleep_due:
            self.on_sleep_timer_due()

    def _loop(self) -> None:
        while self._running:
            time.sleep(1.0)
            if not self._running:
                break
            try:
                self.tick()
            except Exception:
                # Never let one bad schedule or a failing callback end scheduled recording.
                continue
        self._apply_awake(False)

    @staticmethod
    def execute_power_action(action: str) -> None:
        if action == "hibernate":
            subprocess.Popen(["shutdown.exe", "/h"], creationflags=_no_window_flags())
        elif action == "sleep":
            if hasattr(ctypes, "windll"):
                ctypes.windll.PowrProf.SetSuspendState(0, 0, 0)
        elif action == "shutdown":
            subprocess.Popen(["shutdown.exe", "/s", "/t", "15", "/c", "SKYTV HD RED 예약 녹화 완료 후 종료"], creationflags=_no_window_flags())

    def shutdown(self) -> None:
        self._running = False
        try:
            self.storage.key_remap_listeners.remove(self.remap_channel_keys)
        except ValueError:
            pass
        self._wake_timer.close()
