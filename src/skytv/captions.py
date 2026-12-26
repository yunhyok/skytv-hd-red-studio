"""
Korean Digital TV Closed Caption Decoder (KS X 5005-1 / CEA-708 DTVCC + EIA-608)
and real-time SRT / SMI subtitle sidecar writer.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import threading
from typing import Callable, Dict, List, Optional, Tuple


@dataclass
class CaptionWindow:
    defined: bool = False
    visible: bool = False
    row_count: int = 4
    anchor_v: int = 75
    anchor_h: int = 50
    row: int = 0
    col: int = 0
    rows: List[List[str]] = field(default_factory=lambda: [[] for _ in range(16)])

    def clear(self) -> None:
        self.rows = [[] for _ in range(16)]
        self.row = 0
        self.col = 0

    def put_char(self, ch: str) -> None:
        if not ch:
            return
        r = max(0, min(15, self.row))
        line = self.rows[r]
        if self.col < len(line):
            line[self.col] = ch
        else:
            while len(line) < self.col:
                line.append(" ")
            line.append(ch)
        self.col += 1

    def backspace(self) -> None:
        r = max(0, min(15, self.row))
        if self.col > 0:
            self.col -= 1
            if self.col < len(self.rows[r]):
                self.rows[r][self.col] = " "

    def carriage_return(self) -> None:
        self.col = 0
        limit = max(1, min(16, self.row_count))
        if self.row + 1 < limit:
            self.row += 1
        else:
            # Scroll window rows up by 1 within defined row_count
            for i in range(limit - 1):
                self.rows[i] = self.rows[i + 1]
            self.rows[limit - 1] = []
            self.row = limit - 1

    def text(self) -> str:
        lines = []
        for r in range(16):
            s = "".join(self.rows[r]).strip()
            if s:
                lines.append(s)
        return "\n".join(lines)


class SubtitleRecorder:
    """Collects timestamped captions during recording and writes .srt / .smi files."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.entries: List[Tuple[float, float, str]] = []
        self._active_text: str = ""
        self._active_start: float = 0.0
        self._t0: Optional[float] = None

    def start(self, now: float) -> None:
        with self._lock:
            self.entries = []
            self._active_text = ""
            self._active_start = 0.0
            self._t0 = now

    def push(self, now: float, text: str) -> None:
        with self._lock:
            if self._t0 is None:
                return
            rel = max(0.0, now - self._t0)
            clean = text.strip()
            if clean == self._active_text:
                return
            if self._active_text and rel > self._active_start + 0.05:
                self.entries.append((self._active_start, rel, self._active_text))
            self._active_text = clean
            self._active_start = rel

    def finish(self, now: float, base_path_no_ext: str, write_smi: bool = True) -> List[str]:
        with self._lock:
            if self._t0 is None:
                return []
            rel = max(0.0, now - self._t0)
            if self._active_text and rel > self._active_start + 0.05:
                self.entries.append((self._active_start, rel, self._active_text))
            self._active_text = ""
            self._t0 = None
            entries = list(self.entries)
            self.entries = []
        if not entries:
            return []
        return self._write_files(entries, base_path_no_ext, write_smi)

    def _write_files(self, entries: List[Tuple[float, float, str]], base_path_no_ext: str, write_smi: bool) -> List[str]:
        written = []
        srt_path = base_path_no_ext + ".srt"
        with open(srt_path, "w", encoding="utf-8-sig") as f:
            for idx, (st, et, txt) in enumerate(entries, 1):
                f.write(f"{idx}\n{self._fmt_srt(st)} --> {self._fmt_srt(et)}\n{txt}\n\n")
        written.append(srt_path)

        if write_smi:
            smi_path = base_path_no_ext + ".smi"
            with open(smi_path, "w", encoding="utf-8-sig") as f:
                f.write(
                    "<SAMI>\n<HEAD>\n<TITLE>SKYTV HD RED Caption</TITLE>\n"
                    "<STYLE TYPE=\"text/css\">\n<!--\n"
                    "P { margin-left:8pt; margin-right:8pt; font-size:18pt; "
                    "font-family:'Malgun Gothic',sans-serif; color:white; }\n"
                    ".KRCC { Name:한국어; lang:ko-KR; SAMIType:CC; }\n-->\n"
                    "</STYLE>\n</HEAD>\n<BODY>\n"
                )
                for st, et, txt in entries:
                    html_txt = txt.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<BR>")
                    f.write(f"<SYNC Start={int(st * 1000)}><P Class=KRCC>{html_txt}\n")
                    f.write(f"<SYNC Start={int(et * 1000)}><P Class=KRCC>&nbsp;\n")
                f.write("</BODY>\n</SAMI>\n")
            written.append(smi_path)
        return written

    @staticmethod
    def _fmt_srt(sec: float) -> str:
        ms = int(round(sec * 1000))
        h, rem = divmod(ms, 3_600_000)
        m, rem = divmod(rem, 60_000)
        s, ms = divmod(rem, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


class KoreanCaptionDecoder:
    """
    Extracts ATSC A/53 GA94 closed captions from MPEG-2 / H.264 video TS packets,
    reorders MPEG-2 pictures into GOP display order, and decodes KS X 5005-1 CEA-708 Hangul.
    """

    PARSE_STEP = 32768          # look for complete pictures every 32 KB of new video ES
    MAX_ES_BUFFER = 4 * 1024 * 1024  # hard cap for one undelimited stretch of ES data

    G2_MAP = {
        0x20: " ", 0x21: "\u00a0", 0x25: "…", 0x2A: "Š", 0x2C: "Œ",
        0x30: "█", 0x31: "‘", 0x32: "’", 0x33: "“", 0x34: "”", 0x35: "•",
        0x39: "™", 0x3A: "š", 0x3C: "œ", 0x3D: "℠", 0x3F: "Ÿ",
        0x76: "⅛", 0x77: "⅜", 0x78: "⅝", 0x79: "⅞", 0x7A: "♪",
    }

    def __init__(self, on_caption: Optional[Callable[[str, int], None]] = None) -> None:
        self.on_caption = on_caption
        self.target_service: int = 1
        self.available_services: set[int] = set()
        # reset() arrives from the UI thread while the stream thread is feeding packets.
        self._lock = threading.RLock()
        self._es_buf = bytearray()
        self._next_parse_at: int = self.PARSE_STEP
        self._held_ref_cc: Optional[Tuple[int, bytes]] = None
        self._dtvcc_pkt = bytearray()
        self._dtvcc_expected = 0
        self._windows: Dict[int, List[CaptionWindow]] = {}
        self._cur_win: Dict[int, int] = {}
        self._last_emitted: str = ""
        self._eia608_line = bytearray()

    def reset(self) -> None:
        with self._lock:
            self._es_buf.clear()
            self._next_parse_at = self.PARSE_STEP
            self._held_ref_cc = None
            self._dtvcc_pkt.clear()
            self._dtvcc_expected = 0
            self._windows.clear()
            self._cur_win.clear()
            self._last_emitted = ""
            self._eia608_line.clear()
            self.available_services.clear()

    def feed_ts_chunk(self, chunk: bytes, video_pid: int) -> None:
        """Feed every packet of `video_pid` found in an aligned 188-byte TS chunk."""
        mv = memoryview(chunk)
        with self._lock:
            for i in range(0, len(mv) - 187, 188):
                if mv[i] == 0x47 and (((mv[i + 1] & 0x1F) << 8) | mv[i + 2]) == video_pid:
                    self._feed_ts_packet_locked(bytes(mv[i : i + 188]))

    def feed_ts_packet(self, pkt: bytes) -> None:
        with self._lock:
            self._feed_ts_packet_locked(pkt)

    def _feed_ts_packet_locked(self, pkt: bytes) -> None:
        if len(pkt) < 188 or pkt[0] != 0x47:
            return
        afc = (pkt[3] >> 4) & 3
        if afc == 2:
            return
        off = 4 + (1 + pkt[4] if afc == 3 else 0)
        if off >= 188:
            return
        pusi = (pkt[1] >> 6) & 1
        pay = pkt[off:]
        if pusi and len(pay) >= 9 and pay[0] == 0 and pay[1] == 0 and pay[2] == 1:
            # Strip PES header so start codes aren't split or polluted by PTS bytes
            pes_hdr_len = 9 + pay[8]
            if pes_hdr_len < len(pay):
                pay = pay[pes_hdr_len:]
        self._es_buf.extend(pay)
        if len(self._es_buf) >= self._next_parse_at:
            self._parse_es_buffer()
            # Parse again only after another PARSE_STEP of data: a large picture is then scanned
            # a handful of times instead of once per TS packet.
            self._next_parse_at = len(self._es_buf) + self.PARSE_STEP

    def flush_es(self) -> None:
        with self._lock:
            self._parse_es_buffer(force=True)
            self._next_parse_at = len(self._es_buf) + self.PARSE_STEP

    def _parse_es_buffer(self, force: bool = False) -> None:
        buf = self._es_buf
        # Scan MPEG-2 Picture start codes (00 00 01 00) & GOP start codes (00 00 01 B8)
        # Keep the last picture open unless force=True so user_data after 00 00 01 00 is complete.
        pic_positions: List[int] = []
        pos = 0
        limit = len(buf) - 6
        while pos < limit:
            idx = buf.find(b"\x00\x00\x01", pos)
            if idx == -1 or idx + 4 > len(buf):
                break
            sc = buf[idx + 3]
            if sc in (0x00, 0xB8):
                pic_positions.append(idx)
            pos = idx + 4

        if len(pic_positions) >= 2:
            end_consume = pic_positions[-1]
            for i in range(len(pic_positions) - 1):
                s, e = pic_positions[i], pic_positions[i + 1]
                sc = buf[s + 3]
                if sc == 0xB8:
                    # GOP boundary: flush held I/P reference frame captions
                    if self._held_ref_cc is not None:
                        self._process_ga94_triplets(self._held_ref_cc[1])
                        self._held_ref_cc = None
                elif sc == 0x00 and s + 6 <= e:
                    tr = ((buf[s + 4] << 2) | (buf[s + 5] >> 6)) & 0x3FF
                    coding_type = (buf[s + 5] >> 3) & 0x07  # 1=I, 2=P, 3=B
                    triplets = self._extract_ga94_from_slice(buf[s:e])
                    if coding_type == 3:  # B-frame -> immediate display order
                        if self._held_ref_cc is not None and self._held_ref_cc[0] < tr:
                            self._process_ga94_triplets(self._held_ref_cc[1])
                            self._held_ref_cc = None
                        if triplets:
                            self._process_ga94_triplets(triplets)
                    elif coding_type in (1, 2):  # I/P reference frame -> emit previous ref first
                        if self._held_ref_cc is not None:
                            self._process_ga94_triplets(self._held_ref_cc[1])
                        self._held_ref_cc = (tr, triplets) if triplets else None
            del buf[:end_consume]
        elif (not pic_positions and len(buf) > 262144) or len(buf) > self.MAX_ES_BUFFER or force:
            # Fallback for H.264 SEI (no 00 00 01 00 MPEG-2 picture headers).
            # A single open MPEG-2 picture larger than 256 KB (HD I-frames often are) is NOT
            # handled here: it stays buffered until the next picture header completes it.
            triplets = self._extract_ga94_from_slice(buf)
            if triplets:
                self._process_ga94_triplets(triplets)
            keep = buf[-16:] if not force else b""
            buf.clear()
            buf.extend(keep)

    @staticmethod
    def _extract_ga94_from_slice(chunk: bytes | bytearray) -> bytes:
        out = bytearray()
        idx = 0
        while True:
            p = chunk.find(b"GA94\x03", idx)
            if p == -1 or p + 7 > len(chunk):
                break
            hdr = chunk[p + 5]
            if hdr & 0x40:  # process_cc_data_flag
                cc_count = hdr & 0x1F
                start = p + 7
                end = start + cc_count * 3
                if end <= len(chunk):
                    out.extend(chunk[start:end])
            idx = p + 5
        return bytes(out)

    def _process_ga94_triplets(self, triplets: bytes) -> None:
        for i in range(0, len(triplets) - 2, 3):
            b0, b1, b2 = triplets[i], triplets[i + 1], triplets[i + 2]
            cc_valid = (b0 >> 2) & 1
            cc_type = b0 & 3
            if cc_type == 3:
                if self._dtvcc_pkt:
                    self._decode_dtvcc_packet(bytes(self._dtvcc_pkt))
                    self._dtvcc_pkt.clear()
                if cc_valid:
                    size_code = b1 & 0x3F
                    self._dtvcc_expected = 128 if size_code == 0 else size_code * 2
                    self._dtvcc_pkt.extend((b1, b2))
            elif cc_type == 2:
                if cc_valid and self._dtvcc_expected > 0:
                    self._dtvcc_pkt.extend((b1, b2))
                    if len(self._dtvcc_pkt) >= self._dtvcc_expected:
                        self._decode_dtvcc_packet(bytes(self._dtvcc_pkt[: self._dtvcc_expected]))
                        self._dtvcc_pkt.clear()
                        self._dtvcc_expected = 0
            elif cc_type == 0 and cc_valid and not self.available_services:
                # EIA-608 Field 1 fallback when no CEA-708 services exist
                self._feed_eia608(b1 & 0x7F, b2 & 0x7F)

    def _decode_dtvcc_packet(self, pkt: bytes) -> None:
        if len(pkt) < 2:
            return
        pos = 1
        while pos < len(pkt):
            sh = pkt[pos]
            pos += 1
            if sh == 0:
                break
            svc = (sh >> 5) & 0x07
            bsz = sh & 0x1F
            if svc == 7:
                if bsz == 0 or pos >= len(pkt):
                    break
                svc = pkt[pos] & 0x3F
                pos += 1
            block = pkt[pos : pos + bsz]
            pos += bsz
            if svc > 0 and block:
                self.available_services.add(svc)
                self._decode_service_block(svc, block)

    def _decode_service_block(self, svc: int, block: bytes) -> None:
        wins = self._windows.setdefault(svc, [CaptionWindow() for _ in range(8)])
        cur_idx = self._cur_win.get(svc, 0)
        dirty = False
        i = 0
        n = len(block)

        while i < n:
            b = block[i]
            i += 1
            if b <= 0x1F:  # C0 control codes
                if b == 0x00:
                    continue
                elif b == 0x03:  # ETX
                    dirty = True
                elif b == 0x08:  # BS
                    wins[cur_idx].backspace()
                    dirty = True
                elif b == 0x0C:  # FF
                    wins[cur_idx].clear()
                    dirty = True
                elif b == 0x0D:  # CR
                    wins[cur_idx].carriage_return()
                    dirty = True
                elif b == 0x0E:  # HCR
                    wins[cur_idx].rows[max(0, min(15, wins[cur_idx].row))] = []
                    wins[cur_idx].col = 0
                    dirty = True
                elif b == 0x10:  # EXT1 (C2/C3/G2/G3)
                    if i >= n:
                        break
                    eb = block[i]
                    i += 1
                    if eb <= 0x07:
                        pass
                    elif eb <= 0x0F:
                        i += 1
                    elif eb <= 0x17:
                        i += 2
                    elif eb <= 0x1F:
                        i += 3
                    elif eb <= 0x7F:
                        ch = self.G2_MAP.get(eb, "")
                        if ch:
                            wins[cur_idx].put_char(ch)
                            dirty = True
                    elif eb <= 0x87:
                        i += 4
                    elif eb <= 0x8F:
                        i += 5
                    elif eb <= 0x9F:
                        if i < n:
                            cnt = block[i] & 0x3F
                            i += 1 + cnt
                    else:
                        if eb == 0xA0:
                            wins[cur_idx].put_char("[CC]")
                            dirty = True
                elif b == 0x18:  # P16 - Korean KS X 5005-1 16-bit character!
                    if i + 1 >= n:
                        break
                    hi, lo = block[i], block[i + 1]
                    i += 2
                    if hi == 0x00:
                        if 0x20 <= lo <= 0x7E:
                            wins[cur_idx].put_char(chr(lo))
                            dirty = True
                    else:
                        ch = bytes((hi, lo)).decode("cp949", errors="ignore")
                        if ch:
                            wins[cur_idx].put_char(ch)
                            dirty = True
                elif 0x11 <= b <= 0x17:
                    i += 1
                elif 0x19 <= b <= 0x1F:
                    i += 2
            elif b <= 0x7F:  # G0 printable ASCII
                wins[cur_idx].put_char("♪" if b == 0x7F else chr(b))
                dirty = True
            elif b <= 0x9F:  # C1 window/pen commands
                if 0x80 <= b <= 0x87:  # CW0..CW7
                    cur_idx = b - 0x80
                elif b == 0x88:  # CLW
                    if i < n:
                        mask = block[i]; i += 1
                        for w in range(8):
                            if mask & (1 << w):
                                wins[w].clear()
                        dirty = True
                elif b == 0x89:  # DSW
                    if i < n:
                        mask = block[i]; i += 1
                        for w in range(8):
                            if mask & (1 << w):
                                wins[w].visible = True
                        dirty = True
                elif b == 0x8A:  # HDW
                    if i < n:
                        mask = block[i]; i += 1
                        for w in range(8):
                            if mask & (1 << w):
                                wins[w].visible = False
                        dirty = True
                elif b == 0x8B:  # TGW
                    if i < n:
                        mask = block[i]; i += 1
                        for w in range(8):
                            if mask & (1 << w):
                                wins[w].visible = not wins[w].visible
                        dirty = True
                elif b == 0x8C:  # DLW
                    if i < n:
                        mask = block[i]; i += 1
                        for w in range(8):
                            if mask & (1 << w):
                                wins[w] = CaptionWindow()
                        dirty = True
                elif b == 0x8D:  # DLY
                    i += 1
                elif b in (0x8E,):  # DLC
                    pass
                elif b == 0x8F:  # RST
                    for w in range(8):
                        wins[w] = CaptionWindow()
                    cur_idx = 0
                    dirty = True
                elif b == 0x90:  # SPA (2 bytes)
                    i += 2
                elif b == 0x91:  # SPC (3 bytes)
                    i += 3
                elif b == 0x92:  # SPL (2 bytes)
                    if i + 1 < n:
                        wins[cur_idx].row = block[i] & 0x0F
                        wins[cur_idx].col = block[i + 1] & 0x3F
                    i += 2
                elif b == 0x97:  # SWA (4 bytes)
                    i += 4
                elif 0x98 <= b <= 0x9F:  # DF0..DF7 (6 bytes)
                    wid = b - 0x98
                    if i + 5 < n:
                        a0, a1, a2, a3 = block[i], block[i + 1], block[i + 2], block[i + 3]
                        win = wins[wid]
                        if not win.defined:
                            win.defined = True
                        win.visible = bool(a0 & 0x20)
                        win.anchor_v = a1 & 0x7F
                        win.anchor_h = a2
                        win.row_count = (a3 & 0x0F) + 1
                        cur_idx = wid
                        dirty = True
                    i += 6
            else:  # 0xA0..0xFF: Raw EUC-KR 2-byte fallback or G1 Latin-1
                if 0xA1 <= b <= 0xFE and i < n and 0xA1 <= block[i] <= 0xFE:
                    ch = bytes((b, block[i])).decode("cp949", errors="ignore")
                    i += 1
                    if ch:
                        wins[cur_idx].put_char(ch)
                        dirty = True
                elif b == 0xA0:
                    wins[cur_idx].put_char(" ")
                    dirty = True
                else:
                    wins[cur_idx].put_char(chr(b))
                    dirty = True

        self._cur_win[svc] = cur_idx
        if svc == self.target_service and dirty:
            self._emit_visible_text(svc)

    def _emit_visible_text(self, svc: int) -> None:
        wins = self._windows.get(svc, [])
        parts = []
        for w in wins:
            if w.defined and (w.visible or all(not x.visible for x in wins if x.defined)):
                # Only render visible windows; if broadcaster omits DSW and sets visible in DF, w.visible is True
                if w.visible:
                    t = w.text()
                    if t:
                        parts.append(t)
        combined = "\n".join(parts).strip()
        if combined != self._last_emitted:
            self._last_emitted = combined
            if self.on_caption:
                self.on_caption(combined, svc)

    def _feed_eia608(self, c1: int, c2: int) -> None:
        if 0x10 <= c1 <= 0x1F:
            if c1 in (0x14, 0x1C) and c2 in (0x2C, 0x2F):  # EDM / EOC
                txt = self._eia608_line.decode("ascii", errors="ignore").strip()
                if c2 == 0x2C:
                    self._eia608_line.clear()
                    txt = ""
                if txt != self._last_emitted:
                    self._last_emitted = txt
                    if self.on_caption:
                        self.on_caption(txt, 0)
            return
        for c in (c1, c2):
            if 0x20 <= c <= 0x7E:
                self._eia608_line.append(c)
                if len(self._eia608_line) > 96:
                    del self._eia608_line[:32]
