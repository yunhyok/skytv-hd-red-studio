"""Helpers shared by the main-window tests (off-screen Qt, null video output, fake BDA daemon)."""
from __future__ import annotations

import os
import time

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_daemon.py")
EIT_PID = 0x1D00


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


def feed_eit(win, events, source_id: int = 1) -> None:
    """Hand the analyzer an EIT section for the mux being received, as the stream thread would."""
    import tsbuilder as tb

    an = win.engine.analyzer
    an._psi_pids.add(EIT_PID)      # normally learned from the MGT
    an.feed_chunk(tb.psi_packets(EIT_PID, tb.eit(source_id, events)))


def guide_titles(win) -> list:
    return [win.tbl_epg.item(r, 1).text() for r in range(win.tbl_epg.rowCount())]


class PlayerSpy:
    """Records what the window tells libmpv to do (the deterministic part of "is it playing")."""

    def __init__(self, win) -> None:
        self.calls: list = []
        self._mpv = win.mpv
        self._play = win.mpv.play
        self._command = win.mpv.command
        win.mpv.play = self._on_play
        win.mpv.command = self._on_command

    def _on_play(self, url):
        self.calls.append(("play", url))
        return self._play(url)

    def _on_command(self, *args):
        if args and args[0] != "loadfile":      # play() itself is implemented with "loadfile"
            self.calls.append(("command",) + tuple(args))
        return self._command(*args)

    @property
    def last(self):
        return self.calls[-1] if self.calls else None
