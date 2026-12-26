"""
SKYTV HD RED Broadcast Engine:
- Spawns & controls native skytv_bda.exe daemon
- Reads aligned 188-byte MPEG-2 TS packets over localhost TCP
- Runs real-time PSIP/EPG analyzer, Korean CEA-708 Hangul caption decoder,
  SPTS HTTP Live server, Rolling Timeshift file manager, Lossless .ts Recorder (+ .srt/.smi + optional MP4/MKV remux),
  and Fast Physical Channel Scanner.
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
from typing import Callable, List, Optional

from .captions import KoreanCaptionDecoder, SubtitleRecorder
from .psip import AudioTrackInfo, EpgEvent, SptsRewriter, TsStreamAnalyzer, VirtualChannel
from .storage import StorageManager, get_app_root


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


def sanitize_filename(s: str) -> str:
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s).strip(" ._")
    return clean[:80] if clean else "TV"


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

    def reset_stream(self) -> None:
        with self._lock:
            self._ring.clear()
            old = list(self._clients)
            self._clients.clear()
        for q in old:
            try:
                q.put_nowait(None)
            except queue.Full:
                pass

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
    ) -> None:
        self.storage = storage
        self.on_caption_cb = on_caption
        self.on_channels_discovered_cb = on_channels_discovered
        self.on_epg_updated_cb = on_epg_updated
        self.on_signal_updated_cb = on_signal_updated
        self.on_error_cb = on_error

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
        self._proc_lock = threading.Lock()
        self._tcp_port: int = 0
        self._running = False
        self._stream_gen: int = 0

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

        # Timeshift state
        self._ts_lock = threading.Lock()
        self._ts_file = None
        self.timeshift_path: str = ""
        self.timeshift_active: bool = False
        self.timeshift_started_at: float = 0.0
        self.timeshift_bytes: int = 0

        # Scanner flag
        self.scanning: bool = False
        self._scan_cancel = threading.Event()
        self._latest_signal: dict = {"locked": False, "present": False, "quality": 0, "strength": 0}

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
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            return json.loads(out.strip())
        except Exception as exc:
            return {"tuners": [], "receivers": [], "error": str(exc)}

    def start_daemon(self) -> bool:
        with self._proc_lock:
            if self._proc and self._proc.poll() is None:
                return True
            exe = get_bda_exe_path()
            if not os.path.isfile(exe):
                if self.on_error_cb:
                    self.on_error_cb(f"BDA 엔진 실행파일을 찾을 수 없습니다: {exe}")
                return False
            self._proc = subprocess.Popen(
                [exe, "--daemon"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            first_line = self._proc.stdout.readline().strip() if self._proc.stdout else ""
            if not first_line:
                if self.on_error_cb:
                    self.on_error_cb("BDA 튜너 초기화에 실패했습니다. 다른 프로그램(PotPlayer 등)이 TV 카드를 사용 중인지 확인하십시오.")
                self.stop_daemon()
                return False
            msg = json.loads(first_line)
            if msg.get("event") != "ready":
                if self.on_error_cb:
                    self.on_error_cb(msg.get("message", "BDA 장치 열기 실패"))
                self.stop_daemon()
                return False
            self._tcp_port = int(msg["port"])
            self._running = True
            threading.Thread(target=self._stdout_reader, daemon=True).start()
            threading.Thread(target=self._tcp_ts_reader, daemon=True).start()
            threading.Thread(target=self._signal_poller, daemon=True).start()
            return True

    def _send_cmd(self, line: str) -> None:
        with self._proc_lock:
            if self._proc and self._proc.poll() is None and self._proc.stdin:
                try:
                    self._proc.stdin.write(line.rstrip("\n") + "\n")
                    self._proc.stdin.flush()
                except OSError:
                    pass

    def _stdout_reader(self) -> None:
        proc = self._proc
        if not proc or not proc.stdout:
            return
        for raw in proc.stdout:
            ln = raw.strip()
            if not ln.startswith("{"):
                continue
            try:
                ev = json.loads(ln)
            except ValueError:
                continue
            if ev.get("event") == "signal":
                self._latest_signal = ev
                if self.on_signal_updated_cb:
                    self.on_signal_updated_cb(ev)

    def _signal_poller(self) -> None:
        while self._running:
            time.sleep(1.5)
            if not self.scanning and self.current_channel is not None:
                self._send_cmd("SIGNAL")
            if self.is_recording and self.recording_auto_stop_at and time.time() >= self.recording_auto_stop_at:
                self.stop_recording()

    def _tcp_ts_reader(self) -> None:
        try:
            sock = socket.create_connection(("127.0.0.1", self._tcp_port), timeout=5.0)
            sock.settimeout(1.0)
        except OSError:
            return
        rem = b""
        try:
            while self._running:
                try:
                    data = sock.recv(65536)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not data:
                    break
                buf = rem + data
                usable = (len(buf) // 188) * 188
                chunk = buf[:usable]
                rem = buf[usable:]
                if not chunk:
                    continue

                self.analyzer.feed_chunk(chunk)
                if self.scanning:
                    continue

                # Closed captions for active video PID
                vpid = self._active_video_pid
                mv = memoryview(chunk)
                for i in range(0, len(mv) - 187, 188):
                    if mv[i] == 0x47 and (((mv[i + 1] & 0x1F) << 8) | mv[i + 2]) == vpid:
                        self.captions.feed_ts_packet(bytes(mv[i : i + 188]))

                spts_chunk = self.spts.process_chunk(chunk)
                if spts_chunk:
                    self.http.broadcast(spts_chunk)
                    self._write_timeshift(spts_chunk)
                    self._write_recording(spts_chunk)
        finally:
            try:
                sock.close()
            except OSError:
                pass

    def tune_channel(self, ch: VirtualChannel) -> str:
        """Tune physical/virtual channel and return localhost live SPTS URL."""
        if not self.start_daemon():
            return ""
        prev = self.current_channel
        same_rf = (
            prev is not None
            and prev.input_type == ch.input_type
            and prev.phys_channel == ch.phys_channel
        )
        self.current_channel = ch
        self._active_video_pid = ch.video_pid
        self.captions.reset()
        self.captions.target_service = self.storage.settings.caption_service
        self.spts.configure(ch.video_pid, ch.video_stream_type, ch.audio_tracks, reset_sync=True)
        self.http.reset_stream()
        if self.timeshift_active:
            self.stop_timeshift()

        if not same_rf:
            self.analyzer.reset(ch.input_type, ch.phys_channel)
            self._send_cmd(f"TUNE {ch.input_type} {ch.phys_channel} {ch.modulation or '8vsb'}")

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
        updated = self.storage.merge_discovered_channels(discovered, preserve_names=True)
        # If current channel gained newly discovered secondary audio PID (e.g. 0x15 / 0x25), live-update SPTS PMT!
        if self.current_channel:
            for d in discovered:
                if (
                    d.phys_channel == self.current_channel.phys_channel
                    and d.video_pid == self.current_channel.video_pid
                ):
                    if len(d.audio_tracks) > len(self.current_channel.audio_tracks):
                        self.current_channel.audio_tracks = d.audio_tracks
                        self.spts.configure(
                            self.current_channel.video_pid,
                            self.current_channel.video_stream_type,
                            self.current_channel.audio_tracks,
                            reset_sync=False,
                        )
                        updated = True
                    if d.source_id:
                        self.current_channel.source_id = d.source_id
                    if d.major:
                        self.current_channel.major = d.major
                        self.current_channel.minor = d.minor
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

    def current_and_next_epg(self, ch: Optional[VirtualChannel] = None) -> tuple[Optional[EpgEvent], Optional[EpgEvent]]:
        target = ch or self.current_channel
        if not target or not target.source_id:
            return None, None
        now_ts = int(time.time())
        events = self.analyzer.get_epg_events(target.source_id)
        cur_ev = None
        nxt_ev = None
        for ev in events:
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

    def start_recording(
        self,
        custom_title: str = "",
        duration_minutes: int = 0,
        stealth: bool = False,
    ) -> str:
        with self._rec_lock:
            if self._rec_file is not None:
                return self.recording_path
            now = datetime.now()
            month_dir = os.path.join(self.storage.settings.recording_dir, now.strftime("%Y_%m"))
            os.makedirs(month_dir, exist_ok=True)
            ch_name = self.current_channel.name if self.current_channel else "DTV"
            if not custom_title:
                cur_ev, _ = self.current_and_next_epg()
                if cur_ev:
                    custom_title = cur_ev.title
            suffix = f"_{sanitize_filename(custom_title)}" if custom_title else ""
            fname = f"{sanitize_filename(ch_name)}_{now.strftime('%Y%m%d_%H%M%S')}{suffix}.ts"
            full_path = os.path.join(month_dir, fname)
            self._rec_file = open(full_path, "wb", buffering=256 * 1024)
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

    def _write_recording(self, spts_chunk: bytes) -> None:
        with self._rec_lock:
            if self._rec_file is not None:
                self._rec_file.write(spts_chunk)
                self.recording_bytes += len(spts_chunk)

    def stop_recording(self) -> tuple[str, List[str]]:
        with self._rec_lock:
            if self._rec_file is None:
                return "", []
            f = self._rec_file
            self._rec_file = None
            rec_path = self.recording_path
            self.recording_path = ""
            self.recording_auto_stop_at = None
            self.recording_stealth = False
            try:
                f.flush()
                f.close()
            except OSError:
                pass
            base_no_ext = os.path.splitext(rec_path)[0]
            subs = self.sub_recorder.finish(time.time(), base_no_ext, write_smi=True)

        fmt = self.storage.settings.remux_format.lower()
        if fmt in ("mp4", "mkv") and os.path.isfile(rec_path):
            ffmpeg = shutil.which("ffmpeg")
            if ffmpeg:
                out_path = base_no_ext + f".{fmt}"
                threading.Thread(
                    target=self._remux_recording,
                    args=(ffmpeg, rec_path, out_path),
                    daemon=True,
                ).start()
        return rec_path, subs

    @staticmethod
    def _remux_recording(ffmpeg: str, src_ts: str, dst_path: str) -> None:
        try:
            subprocess.run(
                [ffmpeg, "-y", "-i", src_ts, "-map", "0:v", "-map", "0:a", "-c", "copy", dst_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=600,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except Exception:
            pass

    # --- Timeshift ---
    def start_timeshift(self) -> str:
        with self._ts_lock:
            if self._ts_file is not None:
                return self.timeshift_path
            ts_dir = self.storage.settings.timeshift_dir
            os.makedirs(ts_dir, exist_ok=True)
            path = os.path.join(ts_dir, "skytv_timeshift_live.ts")
            self._ts_file = open(path, "wb", buffering=128 * 1024)
            self.timeshift_path = path
            self.timeshift_active = True
            self.timeshift_started_at = time.time()
            self.timeshift_bytes = 0
            return path

    def _write_timeshift(self, spts_chunk: bytes) -> None:
        with self._ts_lock:
            if self._ts_file is not None:
                max_bytes = max(256, self.storage.settings.timeshift_minutes * 85) * 1024 * 1024
                if self.timeshift_bytes < max_bytes:
                    self._ts_file.write(spts_chunk)
                    self.timeshift_bytes += len(spts_chunk)

    def stop_timeshift(self) -> None:
        with self._ts_lock:
            self.timeshift_active = False
            if self._ts_file is not None:
                try:
                    self._ts_file.close()
                except OSError:
                    pass
                self._ts_file = None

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
        if not self.start_daemon():
            if on_done:
                on_done([])
            return
        self._scan_cancel.clear()
        self.scanning = True

        def worker():
            found_all: List[VirtualChannel] = []
            total = max(1, ch_end - ch_start + 1)
            try:
                for idx, phys in enumerate(range(ch_start, ch_end + 1), 1):
                    if self._scan_cancel.is_set():
                        break
                    if on_progress:
                        on_progress(idx, total, phys, f"{input_type.upper()} 물리채널 {phys}번 신호 확인 중...")
                    self.analyzer.reset(input_type, phys)
                    self._latest_signal = {"locked": False, "quality": 0}
                    self._send_cmd(f"TUNE {input_type} {phys} {modulation}")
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
                        if chs and all(c.major > 0 and c.audio_tracks for c in chs):
                            break
                    # Extra 0.4s to ensure unreferenced secondary AC-3 PES frames arrive
                    time.sleep(0.40)
                    chs = self.analyzer.get_channels()
                    for c in chs:
                        c.modulation = modulation
                        found_all.append(c)
                        if on_progress:
                            on_progress(idx, total, phys, f"발견: {c.channel_number_str} {c.name} (음성 {len(c.audio_tracks)}채널)")

                if found_all:
                    if replace_existing_mode:
                        self.storage.channels = [
                            c for c in self.storage.channels if c.input_type != input_type
                        ]
                    self.storage.merge_discovered_channels(found_all, preserve_names=preserve_names)
            finally:
                self.scanning = False
                if on_done:
                    on_done(found_all)

        threading.Thread(target=worker, daemon=True).start()

    def stop_daemon(self) -> None:
        self.stop_recording()
        self.stop_timeshift()
        self._running = False
        with self._proc_lock:
            proc = self._proc
            self._proc = None
            if proc and proc.poll() is None:
                try:
                    if proc.stdin:
                        proc.stdin.write("QUIT\n")
                        proc.stdin.flush()
                    proc.wait(timeout=3)
                except Exception:
                    proc.kill()

    def shutdown(self) -> None:
        self.stop_daemon()
        self.http.stop()
