"""
SKYTV HD RED Broadcast Engine:
- Spawns & controls native skytv_bda.exe daemon
- Reads aligned 188-byte MPEG-2 TS packets over localhost TCP
- Runs real-time PSIP/EPG analyzer, Korean CEA-708 Hangul caption decoder,
  SPTS HTTP Live server, Rolling Timeshift file manager, Lossless .ts Recorder (+ .srt/.smi + optional MP4/MKV remux),
  and Fast Physical Channel Scanner.

Threading model
- UI thread: tune_channel / start_recording / stop_recording / timeshift / scan start.
- Stream thread (_tcp_ts_reader): parses and forwards every TS chunk.
- Event thread (_stdout_reader): daemon JSON events (signal, tuned).
- Housekeeping thread: signal polling and timed recording stop.
`_pipe_lock` makes "process one chunk" and "reconfigure for another channel" mutually exclusive, so a
chunk of the previous channel can never be parsed, served or recorded as part of the new one.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import threading
import time
from typing import Callable, List, Optional, Tuple

from .captions import KoreanCaptionDecoder, SubtitleRecorder
from .psip import EpgEvent, SptsRewriter, TsStreamAnalyzer, VirtualChannel
from .storage import StorageManager, get_app_root

DAEMON_READY_TIMEOUT_SEC = 12.0   # BDA graph construction normally takes about a second
TUNE_ACK_TIMEOUT_SEC = 3.0        # fallback when a daemon never acknowledges a TUNE
TUNE_SETTLE_SEC = 0.20            # data right after the ack may still belong to the previous mux
RECONNECT_ATTEMPTS = 5

_DAEMON_ERROR_KO = {
    "BDA tuner device not available or busy": (
        "SKYTV HD RED 튜너를 찾을 수 없거나 다른 프로그램이 사용 중입니다. "
        "드라이버 설치 상태와 PotPlayer 등 다른 TV 프로그램 실행 여부를 확인하십시오."
    ),
    "Failed to bind local TS socket": "BDA 엔진이 로컬 TS 소켓을 열지 못했습니다.",
}

STATUS_DLL_NOT_FOUND = 0xC0000135
STATUS_ENTRYPOINT_NOT_FOUND = 0xC0000139


def describe_daemon_early_exit(returncode: Optional[int]) -> str:
    """Message for a daemon that ended before printing anything."""
    code = None if returncode is None else returncode & 0xFFFFFFFF
    if code in (STATUS_DLL_NOT_FOUND, STATUS_ENTRYPOINT_NOT_FOUND):
        # Windows could not load the exe at all (e.g. missing Visual C++ runtime DLLs)
        return (
            "BDA 엔진(skytv_bda.exe)을 시작할 수 없습니다. 실행에 필요한 구성 요소(DLL)가 없거나 "
            f"손상되었습니다 (코드 0x{code:08X}). 프로그램을 다시 설치하십시오."
        )
    suffix = "" if code is None else f" (종료 코드 {returncode})"
    return (
        "BDA 튜너 초기화에 실패했습니다. 다른 프로그램(PotPlayer 등)이 "
        f"TV 카드를 사용 중인지 확인하십시오.{suffix}"
    )


def no_window_flags() -> int:
    """CREATE_NO_WINDOW exists only on Windows; elsewhere (tests) no flag is needed."""
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def get_bda_exe_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    cands = [
        os.path.join(here, "bin", "skytv_bda.exe"),
        os.path.join(get_app_root(), "bin", "skytv_bda.exe"),
        os.path.join(get_app_root(), "_internal", "skytv", "bin", "skytv_bda.exe"),
    ]
    for p in cands:
        if os.path.isfile(p):
            return p
    return cands[0]


def get_daemon_command() -> List[str]:
    """Command line of the BDA daemon (a seam for the automated tests' fake daemon)."""
    return [get_bda_exe_path(), "--daemon"]


def find_ffmpeg() -> Optional[str]:
    for cand in (os.path.join(get_app_root(), "ffmpeg.exe"), os.path.join(get_app_root(), "_internal", "ffmpeg.exe")):
        if os.path.isfile(cand):
            return cand
    return shutil.which("ffmpeg")


def sanitize_filename(s: str) -> str:
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s).strip(" ._")
    return clean[:80] if clean else "TV"


def align_ts(buf: bytes) -> bytes:
    """Drop leading bytes until three consecutive 0x47 sync bytes line up (or as many as fit)."""
    n = len(buf)
    for i in range(min(n, 188 * 3)):
        if buf[i] != 0x47:
            continue
        if i + 188 < n and buf[i + 188] != 0x47:
            continue
        if i + 376 < n and buf[i + 376] != 0x47:
            continue
        return buf[i:]
    return buf[-187:] if n > 187 else buf


class LiveTsHttpServer:
    """Streams Single-Program TS chunks over http://127.0.0.1:<port>/live.ts?gen=<n> to libmpv."""

    def __init__(self) -> None:
        self._clients: List[queue.Queue[Optional[bytes]]] = []
        self._lock = threading.Lock()
        self._ring: deque[bytes] = deque(maxlen=24)  # ~1.5 MB quick-start burst
        self.port: int = 0
        self._httpd: Optional[ThreadingHTTPServer] = None

    def start(self) -> int:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.send_header("Cache-Control", "no-cache, no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                q: queue.Queue[Optional[bytes]] = queue.Queue(maxsize=256)
                with outer._lock:
                    for warm in outer._ring:
                        try:
                            q.put_nowait(warm)
                        except queue.Full:
                            break
                    outer._clients.append(q)
                try:
                    while True:
                        chunk = q.get()
                        if chunk is None:
                            break
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    with outer._lock:
                        if q in outer._clients:
                            outer._clients.remove(q)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        return self.port

    @staticmethod
    def _put_sentinel(q: "queue.Queue[Optional[bytes]]") -> None:
        # The end marker must always get through, even when a slow client's queue is full;
        # otherwise its handler thread would wait on q.get() forever.
        while True:
            try:
                q.put_nowait(None)
                return
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass

    def reset_stream(self) -> None:
        with self._lock:
            self._ring.clear()
            old = list(self._clients)
            self._clients.clear()
        for q in old:
            self._put_sentinel(q)

    def broadcast(self, spts_chunk: bytes) -> None:
        if not spts_chunk:
            return
        with self._lock:
            self._ring.append(spts_chunk)
            clients = list(self._clients)
        for q in clients:
            try:
                q.put_nowait(spts_chunk)
            except queue.Full:
                # Drop oldest chunk if slow consumer
                try:
                    q.get_nowait()
                    q.put_nowait(spts_chunk)
                except Exception:
                    pass

    def stop(self) -> None:
        self.reset_stream()
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None


class BroadcastEngine:
    def __init__(
        self,
        storage: StorageManager,
        on_caption: Optional[Callable[[str, int], None]] = None,
        on_channels_discovered: Optional[Callable[[List[VirtualChannel]], None]] = None,
        on_epg_updated: Optional[Callable[[int], None]] = None,
        on_signal_updated: Optional[Callable[[dict], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
        on_recording_finished: Optional[Callable[[dict], None]] = None,
    ) -> None:
        self.storage = storage
        self.on_caption_cb = on_caption
        self.on_channels_discovered_cb = on_channels_discovered
        self.on_epg_updated_cb = on_epg_updated
        self.on_signal_updated_cb = on_signal_updated
        self.on_error_cb = on_error
        # Called when a recording ends WITHOUT a direct stop_recording() call from the UI
        # (timer expiry, write error, daemon loss): {"path", "subtitles", "reason", "message"}.
        self.on_recording_finished_cb = on_recording_finished

        self.http = LiveTsHttpServer()
        self.http.start()

        self.analyzer = TsStreamAnalyzer(
            on_channels_updated=self._handle_analyzer_channels,
            on_epg_updated=self._handle_analyzer_epg,
        )
        self.spts = SptsRewriter()
        self.captions = KoreanCaptionDecoder(on_caption=self._handle_caption)
        self.sub_recorder = SubtitleRecorder()

        self._proc: Optional[subprocess.Popen] = None
        self._proc_lock = threading.RLock()
        self._tcp_port: int = 0
        self._running = False
        self._daemon_gen: int = 0
        self._reader_thread: Optional[threading.Thread] = None
        self._stream_gen: int = 0

        # One chunk at a time vs. channel reconfiguration (see module docstring)
        self._pipe_lock = threading.RLock()
        # TUNE acknowledgement gate
        self._gate_lock = threading.Lock()
        self._tune_sent: int = 0
        self._tune_acked: int = 0
        self._tune_sent_at: float = 0.0
        self._last_ack_at: float = 0.0
        self._tuned_rf: Optional[Tuple[str, int, str]] = None  # what the tuner is really set to
        self.last_tune_hr: Optional[int] = None
        self._last_stream_error_at: float = 0.0
        self.stream_error_count: int = 0

        self.current_channel: Optional[VirtualChannel] = None
        self._active_video_pid: int = 0x11

        # Recording state
        self._rec_lock = threading.Lock()
        self._rec_file = None
        self.recording_path: str = ""
        self.recording_bytes: int = 0
        self.recording_started_at: float = 0.0
        self.recording_auto_stop_at: Optional[float] = None
        self.recording_stealth: bool = False
        self._remux_threads: List[threading.Thread] = []

        # Timeshift state
        self._ts_lock = threading.Lock()
        self._ts_file = None
        self.timeshift_path: str = ""
        self.timeshift_active: bool = False
        self.timeshift_started_at: float = 0.0
        self.timeshift_bytes: int = 0
        self.timeshift_full: bool = False

        # Scanner flag
        self.scanning: bool = False
        self._scan_cancel = threading.Event()
        self._latest_signal: dict = {"locked": False, "present": False, "quality": 0, "strength": 0}

        self.cleanup_timeshift_file()  # a previous run may have crashed and left its buffer behind

    # --- Helpers ---
    def _report_error(self, msg: str) -> None:
        if self.on_error_cb:
            try:
                self.on_error_cb(msg)
            except Exception:
                pass

    def _alive(self, gen: int) -> bool:
        return self._running and self._daemon_gen == gen

    @staticmethod
    def enumerate_hardware() -> dict:
        exe = get_bda_exe_path()
        if not os.path.isfile(exe):
            return {"tuners": [], "receivers": [], "error": f"BDA 엔진이 없습니다: {exe}"}
        try:
            out = subprocess.check_output(
                [exe, "--enum"],
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
                creationflags=no_window_flags(),
            )
            return json.loads(out.strip())
        except Exception as exc:
            return {"tuners": [], "receivers": [], "error": str(exc)}

    # --- Daemon lifecycle ---
    @staticmethod
    def _read_first_line(proc: subprocess.Popen, timeout: float) -> Optional[str]:
        """First stdout line of the daemon, '' on EOF, None when nothing arrived in time."""
        box: "queue.Queue[str]" = queue.Queue(maxsize=1)

        def rd() -> None:
            try:
                box.put(proc.stdout.readline() if proc.stdout else "")
            except Exception:
                box.put("")

        threading.Thread(target=rd, daemon=True).start()
        try:
            return box.get(timeout=timeout).strip()
        except queue.Empty:
            return None

    @staticmethod
    def _terminate_proc(proc: Optional[subprocess.Popen], graceful: bool = True) -> None:
        if proc is None:
            return
        if proc.poll() is None:
            try:
                if graceful and proc.stdin:
                    proc.stdin.write("QUIT\n")
                    proc.stdin.flush()
                    proc.wait(timeout=3)
                else:
                    proc.kill()
                    proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=3)
                except Exception:
                    pass
        for pipe in (proc.stdin, proc.stdout):
            try:
                if pipe:
                    pipe.close()
            except Exception:
                pass

    def _teardown_locked(self) -> None:
        """Caller holds _proc_lock. Invalidates all worker threads of the current daemon."""
        self._running = False
        self._daemon_gen += 1
        self._tuned_rf = None
        proc, self._proc = self._proc, None
        self._terminate_proc(proc)

    @property
    def daemon_running(self) -> bool:
        """True while the BDA daemon of this engine is up (it is stopped when nothing needs the tuner)."""
        return self._running

    def start_daemon(self) -> bool:
        error_msg = ""
        with self._proc_lock:
            reader_ok = self._reader_thread is not None and self._reader_thread.is_alive()
            if self._proc is not None and self._proc.poll() is None and self._running and reader_ok:
                return True
            self._teardown_locked()

            cmd = get_daemon_command()
            if not os.path.isfile(cmd[0]):
                error_msg = f"BDA 엔진 실행파일을 찾을 수 없습니다: {cmd[0]}"
            else:
                try:
                    proc = subprocess.Popen(
                        cmd,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        bufsize=1,
                        creationflags=no_window_flags(),
                    )
                except OSError as exc:
                    proc = None
                    error_msg = f"BDA 엔진을 실행할 수 없습니다: {exc}"
                if proc is not None:
                    first_line = self._read_first_line(proc, DAEMON_READY_TIMEOUT_SEC)
                    port = 0
                    if first_line is None:
                        error_msg = (
                            f"BDA 엔진이 {int(DAEMON_READY_TIMEOUT_SEC)}초 안에 응답하지 않았습니다. "
                            "TV 카드 드라이버 상태를 확인하십시오."
                        )
                    elif not first_line:
                        try:
                            early_code: Optional[int] = proc.wait(timeout=2.0)
                        except (subprocess.TimeoutExpired, OSError):
                            early_code = None
                        error_msg = describe_daemon_early_exit(early_code)
                    else:
                        try:
                            msg = json.loads(first_line)
                            if not isinstance(msg, dict):
                                raise ValueError("not an object")
                        except ValueError:
                            error_msg = f"BDA 엔진 응답을 해석할 수 없습니다: {first_line[:120]}"
                        else:
                            if msg.get("event") == "ready":
                                try:
                                    port = int(msg.get("port", 0))
                                except (TypeError, ValueError):
                                    port = 0
                                if not 0 < port < 65536:
                                    error_msg = "BDA 엔진이 올바른 TS 포트를 알려주지 않았습니다."
                            else:
                                raw = str(msg.get("message") or "BDA 장치 열기 실패")
                                error_msg = _DAEMON_ERROR_KO.get(raw, raw)
                    if error_msg:
                        self._terminate_proc(proc, graceful=False)
                    else:
                        self._proc = proc
                        self._tcp_port = port
                        self._running = True
                        self._daemon_gen += 1
                        gen = self._daemon_gen
                        with self._gate_lock:
                            self._tune_sent = self._tune_acked = 0
                            self._last_ack_at = 0.0
                        self._reader_thread = threading.Thread(
                            target=self._tcp_ts_reader, args=(port, gen), daemon=True
                        )
                        threading.Thread(target=self._stdout_reader, args=(proc, gen), daemon=True).start()
                        self._reader_thread.start()
                        threading.Thread(target=self._housekeeping, args=(gen,), daemon=True).start()
                        return True
        # Reported outside the lock: the callback may call back into the engine.
        self._report_error(error_msg)
        return False

    def _send_cmd(self, line: str) -> None:
        with self._proc_lock:
            if self._proc and self._proc.poll() is None and self._proc.stdin:
                try:
                    self._proc.stdin.write(line.rstrip("\n") + "\n")
                    self._proc.stdin.flush()
                except (OSError, ValueError):
                    pass

    def _send_tune(self, input_type: str, phys: int, modulation: str) -> None:
        with self._gate_lock:
            self._tune_sent += 1
            self._tune_sent_at = time.monotonic()
        self._send_cmd(f"TUNE {input_type} {phys} {modulation}")
        self._tuned_rf = (input_type, phys, modulation)

    def _gate_closed(self) -> bool:
        """True while incoming TS must be discarded: a TUNE is unacknowledged or has just been acked."""
        now = time.monotonic()
        with self._gate_lock:
            if self._tune_acked < self._tune_sent:
                if now - self._tune_sent_at < TUNE_ACK_TIMEOUT_SEC:
                    return True
                self._tune_acked = self._tune_sent  # daemon without acks: do not block forever
                # Clearly past the settle time: "now - (now - SETTLE) < SETTLE" is decided by
                # floating-point rounding and came out true for most clock values.
                self._last_ack_at = now - 2 * TUNE_SETTLE_SEC
            return now - self._last_ack_at < TUNE_SETTLE_SEC

    def _stdout_reader(self, proc: subprocess.Popen, gen: int) -> None:
        try:
            if proc.stdout:
                for raw in proc.stdout:
                    ln = raw.strip()
                    if not ln.startswith("{"):
                        continue
                    try:
                        ev = json.loads(ln)
                    except ValueError:
                        continue
                    if not isinstance(ev, dict):
                        continue
                    kind = ev.get("event")
                    if kind == "signal":
                        self._latest_signal = ev
                        if self.on_signal_updated_cb:
                            self.on_signal_updated_cb(ev)
                    elif kind == "tuned":
                        try:
                            self.last_tune_hr = int(ev.get("hr", 0))
                        except (TypeError, ValueError):
                            self.last_tune_hr = None
                        with self._gate_lock:
                            if self._tune_acked < self._tune_sent:
                                self._tune_acked += 1
                            self._last_ack_at = time.monotonic()
                    elif kind == "error":
                        raw_msg = str(ev.get("message") or "BDA 엔진 오류")
                        self._report_error(_DAEMON_ERROR_KO.get(raw_msg, raw_msg))
        except (OSError, ValueError):
            pass
        self._on_daemon_exit(gen)

    def _on_daemon_exit(self, gen: int) -> None:
        """The daemon's stdout closed. If nobody asked for that, clean up and tell the user."""
        with self._proc_lock:
            if not self._alive(gen):
                return
            self._teardown_locked()
        self._finish_recording("error", "BDA 엔진이 종료되어 녹화를 마감했습니다.")
        self.stop_timeshift()
        self._report_error("BDA 엔진이 예기치 않게 종료되었습니다. 채널을 다시 선택하면 재시작합니다.")

    def _housekeeping(self, gen: int) -> None:
        tick = 0
        while self._alive(gen):
            time.sleep(0.5)
            if not self._alive(gen):
                break
            tick += 1
            if tick % 3 == 0 and not self.scanning and self.current_channel is not None:
                self._send_cmd("SIGNAL")
            stop_at = self.recording_auto_stop_at
            if self.is_recording and stop_at and time.time() >= stop_at:
                self._finish_recording("timer")

    def _tcp_ts_reader(self, port: int, gen: int) -> None:
        failures = 0
        while self._alive(gen):
            try:
                sock = socket.create_connection(("127.0.0.1", port), timeout=5.0)
            except OSError:
                failures += 1
                if failures >= RECONNECT_ATTEMPTS:
                    break
                time.sleep(0.3 * failures)
                continue
            try:
                sock.settimeout(1.0)
                got_data = self._pump_socket(sock, gen)
            finally:
                try:
                    sock.close()
                except OSError:
                    pass
            if not self._alive(gen):
                return
            # The daemon drops a client whose socket stays full for 250 ms; reconnect instead of
            # leaving the application without a stream until restart.
            failures = 0 if got_data else failures + 1
            if failures >= RECONNECT_ATTEMPTS:
                break
            time.sleep(0.2)
        if self._alive(gen):
            self._report_error("BDA 엔진의 TS 스트림 연결이 끊어졌습니다. 채널을 다시 선택하십시오.")

    def _pump_socket(self, sock: socket.socket, gen: int) -> bool:
        rem = b""
        got_data = False
        while self._alive(gen):
            try:
                data = sock.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data:
                break
            got_data = True
            buf = rem + data if rem else data
            if buf[0] != 0x47:
                buf = align_ts(buf)
            usable = (len(buf) // 188) * 188
            chunk = buf[:usable]
            rem = buf[usable:]
            if not chunk:
                continue
            try:
                self._process_chunk(chunk)
            except Exception as exc:  # one bad chunk must never end live TV
                self._note_stream_error(exc)
        return got_data

    def _note_stream_error(self, exc: Exception) -> None:
        self.stream_error_count += 1
        now = time.monotonic()
        if now - self._last_stream_error_at > 30.0:
            self._last_stream_error_at = now
            self._report_error(f"스트림 처리 중 오류가 발생해 해당 구간을 건너뜁니다: {type(exc).__name__}: {exc}")

    def _process_chunk(self, chunk: bytes) -> None:
        rec_error: Optional[str] = None
        with self._pipe_lock:
            if self._gate_closed():
                return
            self.analyzer.feed_chunk(chunk)
            if self.scanning:
                return
            # Closed captions for active video PID
            self.captions.feed_ts_chunk(chunk, self._active_video_pid)
            spts_chunk = self.spts.process_chunk(chunk)
            if spts_chunk:
                self.http.broadcast(spts_chunk)
                self._write_timeshift(spts_chunk)
                rec_error = self._write_recording(spts_chunk)
        if rec_error is not None:
            self._finish_recording("error", f"녹화 파일 쓰기 실패(디스크 공간/권한 확인): {rec_error}")

    def tune_channel(self, ch: VirtualChannel) -> str:
        """Tune physical/virtual channel and return localhost live SPTS URL."""
        if not self.start_daemon():
            return ""
        rf = (ch.input_type, ch.phys_channel, (ch.modulation or "8vsb").lower())
        with self._pipe_lock:
            # Compare with what the tuner is really set to: after a channel scan it sits on the
            # last scanned RF even though current_channel did not change.
            same_rf = self._tuned_rf == rf
            self.current_channel = ch
            self._active_video_pid = ch.video_pid
            self.captions.reset()
            self.captions.target_service = self.storage.settings.caption_service
            self.spts.configure(
                ch.video_pid, ch.video_stream_type, ch.audio_tracks, reset_sync=True, pcr_pid=ch.pcr_pid
            )
            self.http.reset_stream()
            if self.timeshift_active:
                self.stop_timeshift()
            if not same_rf:
                self.analyzer.reset(ch.input_type, ch.phys_channel)
                self._send_tune(*rf)
            self._stream_gen += 1
        self.storage.settings.last_channel_key = ch.key
        self.storage.save_settings()
        return self.live_url

    @property
    def live_url(self) -> str:
        return f"http://127.0.0.1:{self.http.port}/live.ts?gen={self._stream_gen}"

    def _handle_analyzer_channels(self, discovered: List[VirtualChannel]) -> None:
        if self.scanning:
            return
        updated = self.storage.merge_discovered_channels(discovered, preserve_names=True, respect_deleted=True)
        cur = self.current_channel
        if cur is not None:
            for d in discovered:
                if not (
                    d.input_type == cur.input_type
                    and d.phys_channel == cur.phys_channel
                    and d.video_pid == cur.video_pid
                ):
                    continue
                # `cur` normally IS the stored object the merge just updated; these assignments
                # only matter for a detached copy (e.g. after the list was rebuilt by a scan).
                if d.audio_tracks and len(d.audio_tracks) >= len(cur.audio_tracks):
                    cur.audio_tracks = d.audio_tracks
                if d.pcr_pid:
                    cur.pcr_pid = d.pcr_pid
                if d.psip_named:
                    cur.source_id = d.source_id
                    if d.major:
                        cur.major = d.major
                        cur.minor = d.minor
                # Compare with what the SPTS currently carries (not with `cur`, which the merge may
                # already have changed) so a newly found secondary audio PID really goes on air.
                want_pids = [t.pid for t in cur.audio_tracks]
                if want_pids and (want_pids != self.spts.audio_pids or cur.pcr_pid != self.spts.pcr_pid):
                    self.spts.configure(
                        cur.video_pid,
                        cur.video_stream_type,
                        cur.audio_tracks,
                        reset_sync=False,
                        pcr_pid=cur.pcr_pid,
                    )
                    updated = True
                break
        if updated and self.on_channels_discovered_cb:
            self.on_channels_discovered_cb(self.storage.channels)

    def _handle_analyzer_epg(self, source_id: int) -> None:
        if self.on_epg_updated_cb:
            self.on_epg_updated_cb(source_id)

    def _handle_caption(self, text: str, service: int) -> None:
        if self.is_recording and self.storage.settings.save_caption_sidecar:
            self.sub_recorder.push(time.time(), text)
        if self.on_caption_cb:
            self.on_caption_cb(text, service)

    # --- EPG (always per physical mux: source_id alone is not unique across muxes) ---
    def epg_events_for(self, ch: Optional[VirtualChannel]) -> List[EpgEvent]:
        if not ch or not ch.source_id:
            return []
        return self.analyzer.get_epg_events(ch.source_id, ch.input_type, ch.phys_channel)

    def find_epg_event(self, ch: Optional[VirtualChannel], event_id: int) -> Optional[EpgEvent]:
        if not ch or not ch.source_id:
            return None
        return self.analyzer.find_epg_event(ch.source_id, event_id, ch.input_type, ch.phys_channel)

    def current_and_next_epg(self, ch: Optional[VirtualChannel] = None) -> tuple[Optional[EpgEvent], Optional[EpgEvent]]:
        target = ch or self.current_channel
        now_ts = int(time.time())
        cur_ev = None
        nxt_ev = None
        for ev in self.epg_events_for(target):
            if ev.start_unix <= now_ts < ev.end_unix:
                cur_ev = ev
            elif ev.start_unix >= now_ts and nxt_ev is None:
                nxt_ev = ev
                break
        return cur_ev, nxt_ev

    # --- Recording ---
    @property
    def is_recording(self) -> bool:
        return self._rec_file is not None

    @property
    def pending_remux(self) -> int:
        self._remux_threads = [t for t in self._remux_threads if t.is_alive()]
        return len(self._remux_threads)

    def start_recording(
        self,
        custom_title: str = "",
        duration_minutes: int = 0,
        stealth: bool = False,
    ) -> str:
        """Start recording the current channel. Returns the file path, or "" when the file cannot be created."""
        error_msg = ""
        with self._rec_lock:
            if self._rec_file is not None:
                return self.recording_path
            now = datetime.now()
            month_dir = os.path.join(self.storage.settings.recording_dir, now.strftime("%Y_%m"))
            ch_name = self.current_channel.name if self.current_channel else "DTV"
            if not custom_title:
                cur_ev, _ = self.current_and_next_epg()
                if cur_ev:
                    custom_title = cur_ev.title
            suffix = f"_{sanitize_filename(custom_title)}" if custom_title else ""
            stem = f"{sanitize_filename(ch_name)}_{now.strftime('%Y%m%d_%H%M%S')}{suffix}"
            try:
                os.makedirs(month_dir, exist_ok=True)
                full_path = os.path.join(month_dir, stem + ".ts")
                n = 2
                while os.path.exists(full_path):  # never overwrite an existing recording
                    full_path = os.path.join(month_dir, f"{stem}_{n}.ts")
                    n += 1
                self._rec_file = open(full_path, "wb", buffering=256 * 1024)
            except OSError as exc:
                error_msg = f"녹화 파일을 만들 수 없습니다: {exc}"
            else:
                self.recording_path = full_path
                self.recording_bytes = 0
                self.recording_started_at = time.time()
                self.recording_auto_stop_at = (
                    self.recording_started_at + duration_minutes * 60 if duration_minutes > 0 else None
                )
                self.recording_stealth = stealth
                if self.storage.settings.save_caption_sidecar:
                    self.sub_recorder.start(self.recording_started_at)
                return full_path
        self._report_error(error_msg)
        return ""

    def _write_recording(self, spts_chunk: bytes) -> Optional[str]:
        """Append to the recording. Returns an error text when the write failed, else None."""
        with self._rec_lock:
            if self._rec_file is None:
                return None
            try:
                self._rec_file.write(spts_chunk)
            except OSError as exc:
                return str(exc)
            self.recording_bytes += len(spts_chunk)
            return None

    def stop_recording(self) -> tuple[str, List[str]]:
        """Stop on user request. Returns (path, subtitle files); path is "" when nothing was recorded."""
        return self._finish_recording("manual")

    def _finish_recording(self, reason: str, message: str = "", notify: bool = True) -> tuple[str, List[str]]:
        with self._rec_lock:
            if self._rec_file is None:
                return "", []
            f = self._rec_file
            self._rec_file = None
            rec_path = self.recording_path
            rec_bytes = self.recording_bytes
            was_stealth = self.recording_stealth
            self.recording_path = ""
            self.recording_auto_stop_at = None
            self.recording_stealth = False
            try:
                f.flush()
            except OSError:
                pass
            try:
                f.close()
            except OSError:
                pass
            base_no_ext = os.path.splitext(rec_path)[0]
            subs: List[str] = []
            try:
                subs = self.sub_recorder.finish(time.time(), base_no_ext, write_smi=True)
            except OSError:
                subs = []

        if rec_bytes == 0:
            # No signal for the whole recording: do not leave an empty file behind.
            try:
                os.remove(rec_path)
            except OSError:
                pass
            for s in subs:
                try:
                    os.remove(s)
                except OSError:
                    pass
            rec_path, subs = "", []
            message = message or "수신된 방송 데이터가 없어 녹화 파일을 만들지 않았습니다."

        fmt = self.storage.settings.remux_format.lower()
        if rec_path and fmt in ("mp4", "mkv") and os.path.isfile(rec_path):
            ffmpeg = find_ffmpeg()
            if ffmpeg:
                out_path = base_no_ext + f".{fmt}"
                t = threading.Thread(
                    target=self._remux_recording,
                    args=(ffmpeg, rec_path, out_path),
                    daemon=True,
                )
                self._remux_threads.append(t)
                t.start()
            else:
                self._report_error(
                    f"FFmpeg(ffmpeg.exe)을 찾을 수 없어 {fmt.upper()} 리먹싱을 건너뜁니다. 원본 .ts는 저장되었습니다."
                )
        if notify and reason != "manual" and self.on_recording_finished_cb:
            try:
                self.on_recording_finished_cb(
                    {
                        "path": rec_path,
                        "subtitles": subs,
                        "reason": reason,
                        "message": message,
                        "stealth": was_stealth,  # the picture was off: the UI decides whether to show it again
                    }
                )
            except Exception:
                pass
        return rec_path, subs

    @staticmethod
    def _remux_recording(ffmpeg: str, src_ts: str, dst_path: str) -> bool:
        """Lossless remux into a temp file that is renamed only on success (no half-written output)."""
        base, ext = os.path.splitext(dst_path)
        tmp_path = f"{base}.remuxing{ext}"
        try:
            size_mb = os.path.getsize(src_ts) / (1024 * 1024)
        except OSError:
            size_mb = 0.0
        ok = False
        try:
            proc = subprocess.run(
                [ffmpeg, "-y", "-i", src_ts, "-map", "0:v?", "-map", "0:a?", "-c", "copy", tmp_path],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=max(900.0, size_mb * 2.0),  # allow 0.5 MB/s in the worst case
                creationflags=no_window_flags(),
            )
            if proc.returncode == 0 and os.path.isfile(tmp_path) and os.path.getsize(tmp_path) > 0:
                os.replace(tmp_path, dst_path)
                ok = True
        except Exception:
            ok = False
        if not ok:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
        return ok

    # --- Timeshift ---
    def _timeshift_file_path(self) -> str:
        return os.path.join(self.storage.settings.timeshift_dir, "skytv_timeshift_live.ts")

    def start_timeshift(self) -> str:
        """Start buffering to the timeshift file. Returns its path, or "" when it cannot be created."""
        error_msg = ""
        with self._ts_lock:
            if self._ts_file is not None:
                return self.timeshift_path
            try:
                os.makedirs(self.storage.settings.timeshift_dir, exist_ok=True)
                path = self._timeshift_file_path()
                self._ts_file = open(path, "wb", buffering=128 * 1024)
            except OSError as exc:
                error_msg = f"타임시프트 파일을 만들 수 없습니다: {exc}"
            else:
                self.timeshift_path = path
                self.timeshift_active = True
                self.timeshift_started_at = time.time()
                self.timeshift_bytes = 0
                self.timeshift_full = False
                return path
        self._report_error(error_msg)
        return ""

    def _write_timeshift(self, spts_chunk: bytes) -> None:
        failed = ""
        with self._ts_lock:
            if self._ts_file is None:
                return
            max_bytes = max(256, self.storage.settings.timeshift_minutes * 85) * 1024 * 1024
            if self.timeshift_bytes >= max_bytes:
                self.timeshift_full = True
                return
            try:
                self._ts_file.write(spts_chunk)
                self.timeshift_bytes += len(spts_chunk)
            except OSError as exc:
                failed = str(exc)
                try:
                    self._ts_file.close()
                except OSError:
                    pass
                self._ts_file = None
                self.timeshift_full = True
        if failed:
            self._report_error(f"타임시프트 버퍼 쓰기 실패(디스크 공간 확인): {failed}")

    def stop_timeshift(self) -> None:
        with self._ts_lock:
            self.timeshift_active = False
            self.timeshift_full = False
            if self._ts_file is not None:
                try:
                    self._ts_file.close()
                except OSError:
                    pass
                self._ts_file = None

    def cleanup_timeshift_file(self) -> None:
        """Delete the timeshift buffer when it is not in use (it can be several GB)."""
        with self._ts_lock:
            if self._ts_file is not None:
                return
            try:
                path = self._timeshift_file_path()
                if os.path.isfile(path):
                    os.remove(path)
            except OSError:
                pass  # still open in the player: removed on the next start

    # --- Channel Scanner ---
    def cancel_scan(self) -> None:
        self._scan_cancel.set()

    def scan_channels(
        self,
        input_type: str,
        ch_start: int,
        ch_end: int,
        modulation: str = "8vsb",
        replace_existing_mode: bool = False,
        preserve_names: bool = True,
        on_progress: Optional[Callable[[int, int, int, str], None]] = None,
        on_done: Optional[Callable[[List[VirtualChannel]], None]] = None,
    ) -> None:
        if self.scanning:
            return
        if self.is_recording:
            self._report_error("녹화 중에는 채널 검색을 할 수 없습니다. 녹화를 먼저 중지하십시오.")
            if on_done:
                on_done([])
            return
        if not self.start_daemon():
            if on_done:
                on_done([])
            return
        self._scan_cancel.clear()
        with self._pipe_lock:
            self.scanning = True
            if self.timeshift_active:
                self.stop_timeshift()
            self.http.reset_stream()

        def worker():
            found_all: List[VirtualChannel] = []
            total = max(1, ch_end - ch_start + 1)
            completed = False
            try:
                for idx, phys in enumerate(range(ch_start, ch_end + 1), 1):
                    if self._scan_cancel.is_set() or not self._running:
                        break
                    if on_progress:
                        on_progress(idx, total, phys, f"{input_type.upper()} 물리채널 {phys}번 신호 확인 중...")
                    with self._pipe_lock:
                        self.analyzer.reset(input_type, phys)
                        self._latest_signal = {"locked": False, "quality": 0}
                        self._send_tune(input_type, phys, modulation)
                    time.sleep(0.60)
                    self._send_cmd("SIGNAL")
                    time.sleep(0.20)
                    if not self._latest_signal.get("locked"):
                        continue

                    if on_progress:
                        on_progress(idx, total, phys, f"채널 {phys}번 신호 락(품질 {self._latest_signal.get('quality', 0)}%) — PSIP/다중음성 분석 중...")
                    # Collect PAT/PMT/TVCT + secondary AC-3 PIDs
                    for _ in range(16):
                        if self._scan_cancel.is_set():
                            break
                        time.sleep(0.12)
                        chs = self.analyzer.get_channels()
                        # psip_named = the VCT arrived (major/minor/name are real, not guesses)
                        if chs and all(c.psip_named and c.audio_tracks for c in chs):
                            break
                    # Extra 0.4s to ensure unreferenced secondary AC-3 PES frames arrive
                    time.sleep(0.40)
                    chs = self.analyzer.get_channels()
                    for c in chs:
                        c.modulation = modulation
                        found_all.append(c)
                        if on_progress:
                            on_progress(idx, total, phys, f"발견: {c.channel_number_str} {c.name} (음성 {len(c.audio_tracks)}채널)")
                else:
                    completed = True

                if found_all:
                    # "Rebuild the list" only applies after a COMPLETE scan. A cancelled or
                    # broken-off scan just adds/updates, so it can never wipe the channel list.
                    rebuild = replace_existing_mode and completed
                    if rebuild and not preserve_names:
                        self.storage.prune_channels(input_type, set())  # start from scratch
                    self.storage.merge_discovered_channels(found_all, preserve_names=preserve_names)
                    if rebuild and preserve_names:
                        # keep names/favourites of channels that still exist, drop the rest
                        self.storage.prune_channels(input_type, {c.key for c in found_all})
            finally:
                self.scanning = False
                if on_done:
                    on_done(found_all)

        threading.Thread(target=worker, daemon=True).start()

    def stop_daemon(self) -> None:
        self._finish_recording("shutdown", notify=False)
        self.stop_timeshift()
        with self._proc_lock:
            self._teardown_locked()
        # End the live stream for the player as well: no stale picture from the quick-start buffer
        # when the tuner is started again later (the window can stay closed for hours).
        self.http.reset_stream()

    def shutdown(self) -> None:
        self.stop_daemon()
        self.http.stop()
        self.cleanup_timeshift_file()
