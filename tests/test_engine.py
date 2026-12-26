"""Broadcast engine against a fake BDA daemon (same protocol as skytv_bda.exe, no hardware)."""
from __future__ import annotations

import os
import queue
import sys
import threading
import time
import urllib.request

import pytest

import skytv.engine as engine_mod
from skytv.engine import BroadcastEngine, LiveTsHttpServer, align_ts
from skytv.psip import AudioTrackInfo, VirtualChannel
from skytv.storage import StorageManager

import tsbuilder as tb

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_daemon.py")


def channel(phys: int, name: str = "", audio=(0x14,)) -> VirtualChannel:
    return VirtualChannel(
        input_type="air", phys_channel=phys, major=phys, minor=1, name=name or f"CH{phys}",
        program_number=1, source_id=1, video_pid=0x11, pcr_pid=0x11,
        audio_tracks=[AudioTrackInfo(pid=p) for p in audio],
    )


def wait_for(cond, timeout: float = 8.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


class Env:
    def __init__(self, monkeypatch, tmp_path):
        self.monkeypatch = monkeypatch
        self.log = tmp_path / "daemon.log"
        monkeypatch.setenv("FAKE_DAEMON_LOG", str(self.log))
        monkeypatch.setattr(engine_mod, "TUNE_SETTLE_SEC", 0.05)
        self.errors: list = []
        self.finished: list = []
        self.engines: list = []
        self.daemon("ok")

    def daemon(self, mode: str) -> None:
        self.monkeypatch.setattr(engine_mod, "get_daemon_command", lambda: [sys.executable, FAKE, mode])

    def engine(self) -> BroadcastEngine:
        eng = BroadcastEngine(
            StorageManager(),
            on_error=self.errors.append,
            on_recording_finished=self.finished.append,
        )
        self.engines.append(eng)
        return eng

    def tune_lines(self) -> list:
        if not self.log.exists():
            return []
        return [ln for ln in self.log.read_text(encoding="utf-8").splitlines() if ln.startswith("TUNE")]

    def starts(self) -> int:
        return self.log.read_text(encoding="utf-8").splitlines().count("START") if self.log.exists() else 0


@pytest.fixture
def env(monkeypatch, tmp_path):
    e = Env(monkeypatch, tmp_path)
    yield e
    for eng in e.engines:
        eng.shutdown()


def start_in_thread(eng: BroadcastEngine, timeout: float):
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("result", eng.start_daemon()), daemon=True)
    t.start()
    t.join(timeout)
    return box.get("result", "NEVER RETURNED")


# ---- start-up failures (v1.0.0 froze the UI thread forever in the first case) ----

def test_start_returns_false_when_the_tuner_is_busy(env):
    env.daemon("busy")
    eng = env.engine()
    assert start_in_thread(eng, 8) is False
    assert len(env.errors) == 1 and "튜너" in env.errors[0]
    assert start_in_thread(eng, 8) is False          # and it can be tried again


def test_start_returns_false_when_the_daemon_exits_silently(env):
    env.daemon("silent")
    assert start_in_thread(env.engine(), 8) is False
    assert env.errors


def test_start_returns_false_on_unparseable_output(env):
    env.daemon("garbage")
    assert start_in_thread(env.engine(), 8) is False
    assert "해석" in env.errors[0]


def test_start_times_out_when_the_daemon_never_answers(env):
    env.daemon("hang")
    env.monkeypatch.setattr(engine_mod, "DAEMON_READY_TIMEOUT_SEC", 0.5)
    assert start_in_thread(env.engine(), 8) is False
    assert "응답" in env.errors[0]


def test_missing_daemon_executable_is_reported(env, tmp_path):
    env.monkeypatch.setattr(engine_mod, "get_daemon_command", lambda: [str(tmp_path / "nope.exe"), "--daemon"])
    assert start_in_thread(env.engine(), 8) is False
    assert "찾을 수 없습니다" in env.errors[0]


# ---- live reception ----

def test_tune_serves_a_single_program_stream_and_learns_the_channel(env):
    eng = env.engine()
    url = eng.tune_channel(channel(14, name="CH 14-1"))
    assert url.startswith("http://127.0.0.1:")
    with urllib.request.urlopen(url, timeout=8) as resp:
        data = resp.read(188 * 4)
    pids = [((data[i + 1] & 0x1F) << 8) | data[i + 2] for i in range(0, len(data), 188)]
    assert data[0] == 0x47 and pids[:2] == [0x0000, 0x0010]
    assert wait_for(lambda: any(c.name == "KBS14" for c in eng.storage.channels))
    assert env.tune_lines() == ["TUNE air 14 8vsb"]
    assert eng.last_tune_hr == 0 and env.errors == []


def test_second_channel_on_the_same_rf_does_not_retune(env):
    eng = env.engine()
    eng.tune_channel(channel(14))
    eng.tune_channel(channel(14))
    assert env.tune_lines() == ["TUNE air 14 8vsb"]
    eng.tune_channel(channel(15))
    assert env.tune_lines()[-1] == "TUNE air 15 8vsb"


def test_data_is_discarded_until_the_tune_is_acknowledged(env):
    eng = env.engine()
    eng._send_tune("air", 14, "8vsb")                 # no daemon: nothing will acknowledge it
    eng._process_chunk(tb.simple_mux(14, "STALE", 14))
    assert eng.analyzer.get_channels() == []         # late data of the previous mux is not parsed
    with eng._gate_lock:                              # the daemon's {"event":"tuned"} arrives
        eng._tune_acked = eng._tune_sent
        eng._last_ack_at = time.monotonic() - 1.0
    eng._process_chunk(tb.simple_mux(14, "FRESH", 14))
    assert [c.name for c in eng.analyzer.get_channels()] == ["FRESH"]


def test_gate_opens_by_timeout_when_a_daemon_never_acknowledges(env):
    env.monkeypatch.setattr(engine_mod, "TUNE_ACK_TIMEOUT_SEC", 0.2)
    eng = env.engine()
    eng._send_tune("air", 14, "8vsb")
    assert eng._gate_closed() is True
    time.sleep(0.3)
    assert eng._gate_closed() is False


def test_secondary_audio_found_while_watching_reaches_the_player_stream(env):
    # The second AC-3 PID shows up after tuning. v1.0.0 compared the new track list with an
    # object it had just updated itself, so the SPTS was never reconfigured.
    eng = env.engine()
    eng.tune_channel(channel(20))
    assert eng.spts.audio_pids == [0x14]
    assert wait_for(lambda: eng.spts.audio_pids == [0x14, 0x15])
    stored = eng.storage.find_channel(eng.current_channel.key)
    assert [t.pid for t in stored.audio_tracks] == [0x14, 0x15]


def test_stream_continues_after_the_daemon_drops_the_connection(env):
    eng = env.engine()
    eng.tune_channel(channel(98))                     # the fake daemon closes every TCP client
    assert wait_for(lambda: any(c.name == "KBS14" for c in eng.storage.channels))
    assert env.errors == []


def test_daemon_crash_is_reported_and_the_next_tune_restarts_it(env):
    eng = env.engine()
    eng.tune_channel(channel(14))
    assert eng.start_recording()
    eng.tune_channel(channel(99))                     # the fake daemon dies
    assert wait_for(lambda: any("종료" in e for e in env.errors))
    assert wait_for(lambda: not eng.is_recording)     # the recording was closed, not left open
    assert env.finished and env.finished[0]["reason"] == "error"
    assert eng.tune_channel(channel(14)) != ""
    assert wait_for(lambda: env.starts() == 2)


# ---- channel scan ----

def run_scan(eng, start, end, **kw):
    done = threading.Event()
    result = {}
    eng.scan_channels("air", start, end, on_done=lambda found: (result.setdefault("found", found), done.set()), **kw)
    assert done.wait(40)
    return result["found"]


def test_live_channel_is_retuned_after_a_scan(env):
    eng = env.engine()
    ch14 = channel(14)
    eng.tune_channel(ch14)
    found = run_scan(eng, 14, 15)
    assert sorted(c.name for c in found) == ["KBS14", "MBC15"]
    assert env.tune_lines()[-1] == "TUNE air 15 8vsb"   # the tuner was left on the last scanned RF
    eng.tune_channel(ch14)
    assert env.tune_lines()[-1] == "TUNE air 14 8vsb"   # v1.0.0 sent nothing here: no picture


def test_rebuild_scan_removes_vanished_channels_but_keeps_user_names(env):
    eng = env.engine()
    eng.storage.channels.extend([channel(50, name="GONE"), channel(14, name="내 KBS")])
    run_scan(eng, 14, 15, replace_existing_mode=True, preserve_names=True)
    assert sorted(c.name for c in eng.storage.channels) == ["MBC15", "내 KBS"]


def test_cancelled_rebuild_scan_never_wipes_the_list(env):
    eng = env.engine()
    eng.storage.channels.extend([channel(50, name="GONE"), channel(15, name="MBC15")])
    done = threading.Event()
    eng.scan_channels(
        "air", 14, 15, replace_existing_mode=True,
        on_progress=lambda *a: eng.cancel_scan(), on_done=lambda found: done.set(),
    )
    assert done.wait(40)
    assert {"GONE", "MBC15"} <= {c.name for c in eng.storage.channels}


def test_scan_is_refused_while_recording(env):
    eng = env.engine()
    eng.tune_channel(channel(14))
    assert eng.start_recording()
    assert run_scan(eng, 14, 15) == []
    assert eng.is_recording and any("녹화 중" in e for e in env.errors)


# ---- recording / timeshift ----

def test_recording_is_a_valid_single_program_ts_with_subtitles_off(env):
    eng = env.engine()
    eng.storage.settings.save_caption_sidecar = False
    eng.tune_channel(channel(14))
    path = eng.start_recording(custom_title='뉴스: "특집" <1/2>')
    assert path and os.path.basename(path).endswith("_뉴스_ _특집_ _1_2.ts")
    assert wait_for(lambda: eng.recording_bytes > 188 * 8)
    stopped, subs = eng.stop_recording()
    assert stopped == path and subs == []
    data = open(path, "rb").read()
    assert len(data) % 188 == 0 and data[0] == 0x47 and data[1] & 0x1F == 0 and data[2] == 0
    assert env.finished == []                          # manual stop: no "finished by itself" callback


def test_recording_without_any_data_leaves_no_empty_file(env):
    eng = env.engine()
    eng.tune_channel(channel(30))                     # no signal on this RF
    path = eng.start_recording()
    assert path and os.path.isfile(path)
    time.sleep(0.3)
    assert eng.stop_recording() == ("", [])
    assert not os.path.exists(path)


def test_timed_recording_stops_by_itself_and_reports_it(env):
    eng = env.engine()
    eng.tune_channel(channel(14))
    path = eng.start_recording(duration_minutes=1)
    assert wait_for(lambda: eng.recording_bytes > 0)
    eng.recording_auto_stop_at = time.time() + 0.2
    assert wait_for(lambda: bool(env.finished), 5)
    assert env.finished[0]["reason"] == "timer" and env.finished[0]["path"] == path
    assert not eng.is_recording


def test_unwritable_recording_folder_is_reported_instead_of_raising(env, tmp_path):
    eng = env.engine()
    blocker = tmp_path / "not_a_folder"
    blocker.write_text("x")
    eng.storage.settings.recording_dir = str(blocker)
    assert eng.start_recording() == ""
    assert not eng.is_recording and any("녹화 파일" in e for e in env.errors)


def test_two_recordings_in_the_same_second_do_not_overwrite_each_other(env):
    eng = env.engine()
    eng.tune_channel(channel(14))
    first = eng.start_recording(custom_title="same")
    wait_for(lambda: eng.recording_bytes > 0)
    eng.stop_recording()
    second = eng.start_recording(custom_title="same")
    eng.stop_recording()
    assert first != second or not os.path.exists(second)


def test_timeshift_buffer_is_deleted_when_no_longer_used(env):
    eng = env.engine()
    eng.tune_channel(channel(14))
    path = eng.start_timeshift()
    assert path and wait_for(lambda: eng.timeshift_bytes > 0)
    eng.stop_timeshift()
    eng.cleanup_timeshift_file()
    assert not os.path.exists(path)


def test_remux_failure_leaves_no_partial_output(tmp_path):
    src = tmp_path / "rec.ts"
    src.write_bytes(b"\x47" + b"\x00" * 187)
    dst = tmp_path / "rec.mp4"
    failing = [sys.executable, "-c", "import sys; sys.exit(1)"]
    assert BroadcastEngine._remux_recording(failing[0], str(src), str(dst)) is False
    assert sorted(p.name for p in tmp_path.iterdir()) == ["rec.ts"]


# ---- small helpers ----

def test_align_ts_skips_leading_garbage():
    pkts = tb.payload_packet(0x11, b"\x01" * 184) * 3
    assert align_ts(b"\x00\x47\x13" + pkts) == pkts
    assert align_ts(pkts) == pkts


def test_end_marker_reaches_a_client_whose_queue_is_full():
    srv = LiveTsHttpServer()
    q: "queue.Queue" = queue.Queue(maxsize=2)
    q.put(b"a")
    q.put(b"b")
    srv._clients.append(q)
    srv.reset_stream()
    items = []
    while not q.empty():
        items.append(q.get_nowait())
    assert items[-1] is None                           # otherwise its handler thread waits forever


def test_live_url_changes_with_every_tune(env):
    eng = env.engine()
    first = eng.tune_channel(channel(14))
    second = eng.tune_channel(channel(14))
    assert first != second


def test_daemon_that_cannot_load_its_dlls_is_reported_as_such():
    from skytv.engine import describe_daemon_early_exit

    # Windows reports STATUS_DLL_NOT_FOUND either unsigned (subprocess) or signed (cmd, PowerShell)
    for code in (0xC0000135, -1073741515):
        msg = describe_daemon_early_exit(code)
        assert "DLL" in msg and "0xC0000135" in msg and "다시 설치" in msg
    assert "TV 카드" in describe_daemon_early_exit(1)
    assert "TV 카드" in describe_daemon_early_exit(None)
