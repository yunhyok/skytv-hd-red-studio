"""
Hardware-independent self test of an installed (or source) copy:

    SkyTvHdRedStudio.exe --selftest <result.json> [--media <sample.ts>]

It never touches the user's data (a temporary data folder is used) and needs no TV card.
The release workflow runs it against the installed program on a clean Windows machine; a windowed
build has no console, so the outcome is written to <result.json> and returned as the exit code
(0 = every required check passed).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import traceback
from typing import Callable, Dict, List, Optional

from . import __version__

WATCHDOG_SEC = 180.0
LEGACY_DUAL_MONO_FILTER = "pan=stereo|c0=c0|c1=c0"  # v1.0.0 syntax, kept only to document the defect


class _Report:
    def __init__(self, out_path: str) -> None:
        self.out_path = out_path
        self.data: Dict[str, object] = {
            "version": __version__,
            "frozen": bool(getattr(sys, "frozen", False)),
            "python": sys.version.split()[0],
            "platform": sys.platform,
            "executable": sys.executable,
            "ok": False,
            "checks": [],
        }

    def run(self, name: str, fn: Callable[[Dict[str, object]], bool], required: bool = True) -> bool:
        detail: Dict[str, object] = {}
        started = time.monotonic()
        try:
            ok = bool(fn(detail))
        except Exception:
            ok = False
            detail["exception"] = traceback.format_exc()
        self.data["checks"].append(  # type: ignore[union-attr]
            {
                "name": name,
                "ok": ok,
                "required": required,
                "seconds": round(time.monotonic() - started, 2),
                "detail": detail,
            }
        )
        self.write()
        return ok

    def write(self) -> None:
        checks: List[dict] = self.data["checks"]  # type: ignore[assignment]
        self.data["ok"] = bool(checks) and all(c["ok"] for c in checks if c["required"])
        tmp = self.out_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.out_path)


def _arg_value(argv: List[str], flag: str) -> Optional[str]:
    if flag in argv:
        idx = argv.index(flag)
        if idx + 1 < len(argv):
            return argv[idx + 1]
    return None


def _wait(predicate: Callable[[], bool], timeout: float, pump: Optional[Callable[[], None]] = None) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pump:
            pump()
        try:
            if predicate():
                return True
        except Exception:
            pass
        time.sleep(0.05)
    return False


def run_selftest(argv: List[str]) -> int:
    out_path = _arg_value(argv, "--selftest")
    if not out_path:
        return 2
    out_path = os.path.abspath(out_path)
    media = _arg_value(argv, "--media")
    if media:
        media = os.path.abspath(media)

    report = _Report(out_path)
    report.data["media"] = media or ""
    report.write()

    def watchdog() -> None:
        time.sleep(WATCHDOG_SEC)
        report.data["timeout"] = f"self test did not finish within {int(WATCHDOG_SEC)} s"
        report.data["checks"].append(  # type: ignore[union-attr]
            {"name": "watchdog", "ok": False, "required": True, "seconds": WATCHDOG_SEC, "detail": {}}
        )
        try:
            report.write()
        finally:
            os._exit(3)

    threading.Thread(target=watchdog, daemon=True).start()

    data_dir = tempfile.mkdtemp(prefix="skytv_selftest_")
    os.environ["SKYTV_DATA_DIR"] = data_dir
    report.data["data_dir"] = data_dir

    # ---- 1. libmpv loads and accepts every option the application sets
    def check_libmpv(d: Dict[str, object]) -> bool:
        from .main_window import MainWindow, _prepare_libmpv_path

        _prepare_libmpv_path()
        import mpv

        m = mpv.MPV(vo="null", ao="null", keep_open="yes", sub_auto="exact", deinterlace="yes")
        try:
            d["mpv_version"] = str(m.mpv_version)
            d["ffmpeg_version"] = str(m.ffmpeg_version)
            m.keepaspect = True
            m.video_aspect_override = "16:9"
            m.video_aspect_override = "-1"
            m.aid = "auto"
            m.sub_visibility = False
            accepted = {}
            for mode, flt in MainWindow.DUAL_MONO_FILTERS.items():
                m.af = flt
                accepted[mode] = flt
            m.af = ""
            d["dual_mono_filters"] = accepted
            try:
                m.af = LEGACY_DUAL_MONO_FILTER
                d["legacy_filter_syntax_rejected"] = False
            except Exception as exc:
                d["legacy_filter_syntax_rejected"] = True
                d["legacy_filter_error"] = str(exc)[:200]
        finally:
            m.terminate()
        return True

    report.run("libmpv_options", check_libmpv)

    # ---- 2. the bundled libmpv really decodes a broadcast-style TS (MPEG-2 video + AC-3 audio)
    if media:

        def check_media(d: Dict[str, object]) -> bool:
            from .main_window import MainWindow

            import mpv

            if not os.path.isfile(media):
                d["error"] = f"media file not found: {media}"
                return False
            m = mpv.MPV(vo="null", ao="null", keep_open="yes")
            try:
                m.play(media)
                if not _wait(lambda: bool(m.width) and (m.time_pos or 0) > 0.2, 30.0):
                    d["error"] = "playback did not start"
                    return False
                tracks = m.track_list or []
                d["video"] = f"{m.width}x{m.height} {m.video_codec or ''}"
                d["audio_codec"] = str(m.audio_codec_name or "")
                d["audio_tracks"] = sum(1 for t in tracks if t.get("type") == "audio")
                for mode in ("left", "right", "stereo"):
                    m.af = MainWindow.DUAL_MONO_FILTERS[mode]
                    time.sleep(0.15)
                pos = m.time_pos or 0
                _wait(lambda: (m.time_pos or 0) > pos, 5.0)
                m.aid = 2
                time.sleep(0.2)
                d["second_audio_selected"] = m.aid == 2
                m.aid = "auto"
            finally:
                m.terminate()
            return bool(d.get("audio_tracks"))

        report.run("media_decode", check_media)

    # ---- 3. native BDA engine starts and enumerates (an empty list without a TV card)
    if sys.platform == "win32":

        def check_enum(d: Dict[str, object]) -> bool:
            from .engine import BroadcastEngine, get_bda_exe_path

            d["exe"] = get_bda_exe_path()
            res = BroadcastEngine.enumerate_hardware()
            d["result"] = res
            if getattr(sys, "frozen", False):
                # the daemon must not depend on a Visual C++ redistributable installed on the PC
                bin_dir = os.path.dirname(get_bda_exe_path())
                missing = [
                    n for n in ("MSVCP140.dll", "VCRUNTIME140.dll", "VCRUNTIME140_1.dll")
                    if not os.path.isfile(os.path.join(bin_dir, n))
                ]
                d["vc_runtime_beside_daemon"] = not missing
                if missing:
                    d["error"] = "missing next to skytv_bda.exe: " + ", ".join(missing)
                    return False
            return isinstance(res.get("tuners"), list) and "error" not in res

        report.run("bda_enumerate", check_enum)

    # ---- 4. starting the engine without a usable tuner must fail cleanly instead of freezing
    def check_daemon(d: Dict[str, object]) -> bool:
        from .engine import BroadcastEngine
        from .storage import StorageManager

        errors: List[str] = []
        engine = BroadcastEngine(StorageManager(), on_error=errors.append)
        box: Dict[str, object] = {}
        t = threading.Thread(target=lambda: box.setdefault("returned", engine.start_daemon()), daemon=True)
        t.start()
        t.join(40.0)
        d["returned"] = box.get("returned", "NEVER RETURNED")
        d["errors"] = errors
        if t.is_alive():
            return False
        engine.shutdown()
        return True

    report.run("engine_start_returns", check_daemon)

    # ---- 5. bundled driver package: file hashes + catalog signature
    if sys.platform == "win32":

        def check_driver(d: Dict[str, object]) -> bool:
            from .driver_manager import diagnose_driver, get_driver_script_path

            d["script"] = get_driver_script_path()
            res = diagnose_driver()
            d["result"] = res
            return bool(res.get("PackageValid"))

        report.run("driver_package", check_driver)

    # ---- 6. the main window opens, survives a missing tuner, plays a file and shuts down
    def check_window(d: Dict[str, object]) -> bool:
        from PySide6.QtWidgets import QApplication

        from .psip import AudioTrackInfo, VirtualChannel
        from .storage import StorageManager

        seed = StorageManager()
        seed.channels = [
            VirtualChannel(
                input_type="air", phys_channel=14, major=6, minor=1, name="SELFTEST",
                program_number=1, video_pid=0x11, pcr_pid=0x11, audio_tracks=[AudioTrackInfo(pid=0x14)],
            )
        ]
        seed.save_channels()
        seed.save_settings()

        slot_errors: List[str] = []
        prev_hook = sys.excepthook
        sys.excepthook = lambda et, ev, tb: slot_errors.append("".join(traceback.format_exception(et, ev, tb)))
        app = QApplication.instance() or QApplication(sys.argv[:1])
        try:
            from .main_window import MainWindow
            from .theme import apply_spectrum_theme

            apply_spectrum_theme(app)
            win = MainWindow()
            win.show()
            pump = app.processEvents
            # auto-tune fires after 350 ms and must come back even though no tuner answers
            _wait(lambda: False, 3.0, pump)
            d["status_after_autotune"] = win.lbl_st_mode.text()
            d["channels_listed"] = win.tbl_channels.rowCount() if hasattr(win, "tbl_channels") else -1
            # Layout with this PC's real fonts: the splitter must be able to hand width to the side
            # panel (in v1.1.0 the one-row control bar left the video pane no room to shrink).
            sizes = win.splitter.sizes()
            bar_height = win.ctrl_bar.height()
            left_min = win.splitter.widget(0).minimumSizeHint().width()
            win.splitter.setSizes([left_min, sum(sizes) - left_min])
            _wait(lambda: False, 0.3, pump)
            narrow = win.splitter.sizes()
            screen = app.primaryScreen().size() if app.primaryScreen() is not None else None
            d["layout"] = {
                "screen": [screen.width(), screen.height()] if screen is not None else [],
                "window": [win.width(), win.height()],
                "splitter_default": sizes,
                "splitter_narrowest_video": narrow,
                "control_bar_one_row_width": win.ctrl_bar.sizeHint().width(),
                "control_bar_height_default_and_narrow": [bar_height, win.ctrl_bar.height()],
            }
            win.splitter.setSizes(sizes)
            if len(sizes) != 2 or len(narrow) != 2 or narrow[1] <= sizes[1]:
                d["error"] = "the splitter cannot give width to the side panel"
                return False

            if media and os.path.isfile(media):
                win.play_recorded_file(media)
                started = _wait(lambda: bool(win.mpv.width) and (win.mpv.time_pos or 0) > 0.2, 20.0, pump)
                d["window_playback_started"] = started  # informational: needs a working GPU/VO
                d["window_vo"] = str(win.mpv.current_vo or "")
                applied = {}
                for idx in range(win.cmb_dual_mono.count()):
                    win.cmb_dual_mono.setCurrentIndex(idx)
                    win._apply_audio_channel_mode(save=False)
                    _wait(lambda: False, 0.2, pump)
                    applied[str(win.cmb_dual_mono.currentData())] = str(win.mpv.af)
                d["dual_mono_applied"] = applied
                win.cmb_dual_mono.setCurrentIndex(0)
                win._apply_audio_channel_mode(save=False)
                _wait(lambda: False, 0.3, pump)
                if not (applied.get("left") not in ("", "[]") and applied.get("right") not in ("", "[]")):
                    d["error"] = "dual-mono filter was not applied"
                    return False
            # Closing the window while a schedule is pending: the app stays (tray), the player stops,
            # and opening the window again brings it back.
            from datetime import datetime, timedelta

            from PySide6.QtWidgets import QSystemTrayIcon

            from .scheduler import RecordingSchedule

            start = (datetime.now() + timedelta(hours=6)).replace(microsecond=0)
            job = RecordingSchedule(
                title="selftest", channel_key=seed.channels[0].key, channel_label="6-1",
                start_iso=start.isoformat(), end_iso=(start + timedelta(minutes=30)).isoformat(),
            )
            win.scheduler.add_schedule(job)
            win.close()
            tray = {
                "tray_available": bool(QSystemTrayIcon.isSystemTrayAvailable()),
                "hidden": not win.isVisible(),
                "still_running": not win._cleaned_up,
                "player_idle": _wait(lambda: bool(win.mpv.idle_active), 5.0, pump),
            }
            win._restore_from_tray()
            _wait(lambda: False, 0.5, pump)
            tray["visible_again"] = bool(win.isVisible())
            tray["status_after_reopen"] = win.lbl_st_mode.text()
            d["closed_to_tray"] = tray
            win.scheduler.remove_schedule(job.id)
            if not (tray["hidden"] and tray["still_running"] and tray["player_idle"] and tray["visible_again"]):
                d["error"] = "closing to the tray did not stop the player or the window did not come back"
                return False

            win._quitting = True
            win.close()
            _wait(lambda: False, 0.5, pump)
            d["cleaned_up"] = bool(win._cleaned_up)
        finally:
            sys.excepthook = prev_hook
        d["slot_errors"] = slot_errors
        return bool(d.get("cleaned_up")) and not slot_errors

    report.run("main_window", check_window)

    report.write()
    shutil.rmtree(data_dir, ignore_errors=True)
    return 0 if report.data["ok"] else 1
