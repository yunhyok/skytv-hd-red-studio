"""
ATSC / Korean Digital TV MPEG-2 TS Analyzer (PAT, PMT, PSIP MGT/TVCT/CVCT/STT/EIT/ETT),
Korean Secondary Audio (주음성/부음성/화면해설/듀얼모노) Auto-Discovery,
Single-Program TS (SPTS) Synthesizer, and PotPlayer Registry Channel Importer.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
import struct
import threading
import time
from typing import Callable, Dict, List, Optional, Set, Tuple

GPS_EPOCH_UNIX = 315964800  # 1980-01-06 00:00:00 UTC

# Precomputed MPEG-2 PSI CRC-32 table (poly 0x04C11DB7, MSB-first)
_CRC32_TABLE = []
for _i in range(256):
    _c = _i << 24
    for _ in range(8):
        _c = ((_c << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if (_c & 0x80000000) else ((_c << 1) & 0xFFFFFFFF)
    _CRC32_TABLE.append(_c)


def mpeg_crc32(data: bytes | bytearray) -> int:
    crc = 0xFFFFFFFF
    for b in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ _CRC32_TABLE[((crc >> 24) ^ b) & 0xFF]
    return crc


def decode_mss(mss: bytes) -> str:
    """Decode ATSC A/65 Multiple String Structure (UTF-16BE 0x3F + Korean CP949 0x00/0x03)."""
    if not mss:
        return ""
    n_str = mss[0]
    pos = 1
    results: List[str] = []
    for _ in range(n_str):
        if pos + 4 > len(mss):
            break
        n_seg = mss[pos + 3]
        pos += 4
        segs: List[str] = []
        for _ in range(n_seg):
            if pos + 3 > len(mss):
                break
            comp, mode, n_bytes = mss[pos], mss[pos + 1], mss[pos + 2]
            raw = mss[pos + 3 : pos + 3 + n_bytes]
            pos += 3 + n_bytes
            if not raw:
                continue
            if comp == 0:
                if mode == 0x3F:
                    segs.append(raw.decode("utf-16be", errors="ignore"))
                elif mode in (0x00, 0x03):
                    try:
                        segs.append(raw.decode("cp949"))
                    except UnicodeDecodeError:
                        segs.append(raw.decode("utf-8", errors="ignore") or raw.decode("latin1", errors="ignore"))
                elif 0x01 <= mode <= 0x33:
                    # Unicode page prefix
                    chars = "".join(chr((mode << 8) | b) for b in raw)
                    segs.append(chars)
                else:
                    segs.append(raw.decode("cp949", errors="ignore"))
            else:
                # Fallback for compressed segments if encountered
                segs.append(raw.decode("ascii", errors="ignore"))
        txt = "".join(segs).strip("\x00").strip()
        if txt:
            results.append(txt)
    return results[0] if results else ""


def parse_korean_title_badges(raw_title: str) -> Tuple[str, List[str]]:
    """Extract Korean DTV accessibility badges (#=자막, (삼)/(다)=다중음성, (화)/(해)=화면해설, (수)=수어, (재)=재방)."""
    badges: List[str] = []
    t = raw_title.strip()
    if t.startswith("#"):
        badges.append("자막")
        t = t.lstrip("#").strip()
    tag_map = [
        (r"\((?:삼|다|영)\)", "다중음성"),
        (r"\((?:화|해)\)", "화면해설"),
        (r"\(수\)", "수어"),
        (r"\((?:재|전주재방)\)", "재방"),
    ]
    for pat, label in tag_map:
        if re.search(pat, t):
            if label not in badges:
                badges.append(label)
    return t, badges


@dataclass
class AudioTrackInfo:
    pid: int
    stream_type: int = 0x81  # 0x81 = ATSC AC-3, 0x03/0x04 = MP2, 0x0F = AAC
    lang: str = "kor"
    label: str = "주음성 (한국어)"
    bitrate_kbps: int = 0
    acmod: int = 2  # 0 = 1+1 Dual-Mono, 1 = Mono, 2 = Stereo, 7 = 5.1ch
    bsmod: int = 0  # 0 = Main, 2 = Visually Impaired (화면해설), 3+ = Commentary/Sub

    @classmethod
    def from_dict(cls, d: dict) -> "AudioTrackInfo":
        """Tolerant loader: unknown keys (written by a newer version) are ignored."""
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**known)

    @property
    def is_dual_mono(self) -> bool:
        return self.acmod == 0

    @property
    def display_name(self) -> str:
        ch_map = {0: "1+1 듀얼모노", 1: "1.0 모노", 2: "2.0 스테레오", 6: "5.0ch", 7: "5.1ch"}
        ch_desc = ch_map.get(self.acmod, f"acmod={self.acmod}")
        br = f" {self.bitrate_kbps}kbps" if self.bitrate_kbps else ""
        return f"{self.label} [0x{self.pid:02X}, {ch_desc}{br}]"


@dataclass
class VirtualChannel:
    input_type: str  # "cable" | "air"
    phys_channel: int
    major: int
    minor: int
    name: str
    extended_name: str = ""
    program_number: int = 1
    source_id: int = 0
    video_pid: int = 0x11
    video_stream_type: int = 0x02
    pcr_pid: int = 0x11
    audio_tracks: List[AudioTrackInfo] = field(default_factory=list)
    access_controlled: bool = False
    modulation: str = "8vsb"
    favorite: bool = False
    # True only when name / major-minor / source_id came from a received VCT (not persisted).
    # Without it those three are placeholders guessed from the RF and program number.
    psip_named: bool = False

    @property
    def channel_number_str(self) -> str:
        if self.major > 0 and self.minor > 0:
            return f"{self.major}-{self.minor}"
        return f"CH {self.phys_channel}"

    @property
    def key(self) -> str:
        return f"{self.input_type}:{self.phys_channel}:{self.program_number}:{self.video_pid}"

    def to_dict(self) -> dict:
        return {
            "input_type": self.input_type,
            "phys_channel": self.phys_channel,
            "major": self.major,
            "minor": self.minor,
            "name": self.name,
            "extended_name": self.extended_name,
            "program_number": self.program_number,
            "source_id": self.source_id,
            "video_pid": self.video_pid,
            "video_stream_type": self.video_stream_type,
            "pcr_pid": self.pcr_pid,
            "audio_tracks": [
                {
                    "pid": a.pid,
                    "stream_type": a.stream_type,
                    "lang": a.lang,
                    "label": a.label,
                    "bitrate_kbps": a.bitrate_kbps,
                    "acmod": a.acmod,
                    "bsmod": a.bsmod,
                }
                for a in self.audio_tracks
            ],
            "access_controlled": self.access_controlled,
            "modulation": self.modulation,
            "favorite": self.favorite,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "VirtualChannel":
        tracks = [AudioTrackInfo.from_dict(t) for t in d.get("audio_tracks", []) if isinstance(t, dict)]
        return cls(
            input_type=d.get("input_type", "cable"),
            phys_channel=int(d["phys_channel"]),
            major=int(d.get("major", d["phys_channel"])),
            minor=int(d.get("minor", 1)),
            name=d.get("name", f"CH {d['phys_channel']}"),
            extended_name=d.get("extended_name", ""),
            program_number=int(d.get("program_number", 1)),
            source_id=int(d.get("source_id", 0)),
            video_pid=int(d.get("video_pid", 0x11)),
            video_stream_type=int(d.get("video_stream_type", 0x02)),
            pcr_pid=int(d.get("pcr_pid", d.get("video_pid", 0x11))),
            audio_tracks=tracks,
            access_controlled=bool(d.get("access_controlled", False)),
            modulation=d.get("modulation", "8vsb"),
            favorite=bool(d.get("favorite", False)),
        )


@dataclass
class EpgEvent:
    source_id: int
    event_id: int
    start_unix: int
    duration_sec: int
    raw_title: str
    title: str
    badges: List[str] = field(default_factory=list)
    description: str = ""
    rating: str = ""

    @property
    def end_unix(self) -> int:
        return self.start_unix + self.duration_sec


# AC-3 bitrate lookup table by frmsizecod // 2 (kbps)
_AC3_BITRATES = [32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384, 448, 512, 576, 640]


class TsStreamAnalyzer:
    """
    Real-time ATSC MPEG-2 TS section & PES analyzer.
    Extracts PAT, PMT, VCT (TVCT/CVCT), MGT, STT, EIT (EPG), ETT (Synopsis),
    and unreferenced Korean secondary AC-3 audio PIDs (e.g. 0x15 / 0x25).
    """

    def __init__(
        self,
        input_type: str = "cable",
        phys_channel: int = 0,
        on_channels_updated: Optional[Callable[[List[VirtualChannel]], None]] = None,
        on_epg_updated: Optional[Callable[[int], None]] = None,
    ) -> None:
        self.input_type = input_type
        self.phys_channel = phys_channel
        self.on_channels_updated = on_channels_updated
        self.on_epg_updated = on_epg_updated
        self._lock = threading.RLock()
        # EPG is kept per physical mux so it survives channel changes and is never mixed between
        # two muxes that happen to reuse the same source_id.
        self._epg_stores: Dict[Tuple[str, int], Dict[int, Dict[int, EpgEvent]]] = {}
        self._ett_stores: Dict[Tuple[str, int], Dict[Tuple[int, int], str]] = {}
        self.reset(input_type, phys_channel)

    def reset(self, input_type: Optional[str] = None, phys_channel: Optional[int] = None) -> None:
        with self._lock:
            if input_type is not None:
                self.input_type = input_type
            if phys_channel is not None:
                self.phys_channel = phys_channel
            self._psi_pids: Set[int] = {0x0000, 0x1FFB}
            self._eit_pids: Set[int] = set()
            self._ett_pids: Set[int] = set()
            self._sec_bufs: Dict[int, bytearray] = {}
            # (pid, table_id, id bytes incl. section number) -> CRC of the last parsed section.
            # Keyed by content, not by version_number: a recurring version or a different mux
            # with the same version must still be parsed.
            self._last_section_crc: Dict[Tuple[int, int, bytes], bytes] = {}
            self._tsid: Optional[int] = None
            self._pat_programs: Dict[int, int] = {}  # program_number -> pmt_pid
            self._pmt_info: Dict[int, dict] = {}
            self._vct_info: Dict[int, dict] = {}
            self._ac3_probed: Dict[int, Tuple[int, int, int]] = {}  # pid -> (bitrate_kbps, acmod, bsmod)
            self.gps_utc_offset: int = 18
            self.channels: Dict[int, VirtualChannel] = {}  # program_number -> VirtualChannel
            mux = (self.input_type, self.phys_channel)
            self.epg_by_source: Dict[int, Dict[int, EpgEvent]] = self._epg_stores.setdefault(mux, {})
            self._ett_texts: Dict[Tuple[int, int], str] = self._ett_stores.setdefault(mux, {})
            self._prune_epg(self.epg_by_source, self._ett_texts)

    @staticmethod
    def _prune_epg(store: Dict[int, Dict[int, "EpgEvent"]], ett: Dict[Tuple[int, int], str]) -> None:
        """Forget programmes that ended more than 3 hours ago (bounds memory on long sessions)."""
        cutoff = int(time.time()) - 3 * 3600
        for src_id, events in store.items():
            for ev_id in [k for k, ev in events.items() if ev.end_unix < cutoff]:
                del events[ev_id]
                ett.pop((src_id, ev_id), None)

    def _clear_psi_state(self) -> None:
        """Drop everything learned from PAT/PMT/VCT (used when the transport stream itself changes)."""
        self._psi_pids = {0x0000, 0x1FFB}
        self._eit_pids = set()
        self._ett_pids = set()
        self._sec_bufs = {}
        self._last_section_crc = {}
        self._pat_programs = {}
        self._pmt_info = {}
        self._vct_info = {}
        self._ac3_probed = {}
        self.channels = {}

    def feed_chunk(self, chunk: bytes) -> None:
        mv = memoryview(chunk)
        n = len(mv)
        for i in range(0, n - 187, 188):
            if mv[i] == 0x47:
                self.feed_packet(bytes(mv[i : i + 188]))

    def feed_packet(self, pkt: bytes) -> None:
        if len(pkt) < 188 or pkt[0] != 0x47:
            return
        if pkt[1] & 0x80:  # transport_error_indicator
            return
        pusi = (pkt[1] >> 6) & 1
        pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
        if pid == 0x1FFF:
            return
        afc = (pkt[3] >> 4) & 3
        if afc == 2:
            return
        off = 4 + (1 + pkt[4] if afc == 3 else 0)
        if off >= 188:
            return
        pay = pkt[off:]

        with self._lock:
            if pid in self._psi_pids:
                self._reassemble_psi(pid, pusi, pay)
            elif pusi and pid not in self._ac3_probed and len(pay) >= 16:
                # Detect Korean secondary AC-3 PES streams (e.g. 0x15 / 0x25) even if omitted from PMT
                if pay[0] == 0x00 and pay[1] == 0x00 and pay[2] == 0x01 and pay[3] == 0xBD:
                    hdr_len = 9 + pay[8]
                    es = pay[hdr_len:]
                    ac3_pos = es.find(b"\x0b\x77")
                    if 0 <= ac3_pos <= 64 and ac3_pos + 7 <= len(es):
                        fscod_frm = es[ac3_pos + 4]
                        frm_idx = (fscod_frm & 0x3F) // 2
                        br = _AC3_BITRATES[frm_idx] if frm_idx < len(_AC3_BITRATES) else 0
                        bsmod = es[ac3_pos + 5] & 0x07
                        acmod = (es[ac3_pos + 6] >> 5) & 0x07
                        self._ac3_probed[pid] = (br, acmod, bsmod)
                        self._rebuild_channels()

    def _reassemble_psi(self, pid: int, pusi: int, pay: bytes) -> None:
        if pusi:
            if not pay:
                return
            ptr = pay[0]
            if pid in self._sec_bufs and ptr > 0:
                self._sec_bufs[pid].extend(pay[1 : 1 + ptr])
                self._drain_sections(pid)
            self._sec_bufs[pid] = bytearray(pay[1 + ptr :])
        else:
            if pid not in self._sec_bufs:
                return
            self._sec_bufs[pid].extend(pay)
        self._drain_sections(pid)

    def _drain_sections(self, pid: int) -> None:
        buf = self._sec_bufs.get(pid)
        if not buf:
            return
        while len(buf) >= 3:
            if buf[0] == 0xFF:
                buf.clear()
                break
            slen = 3 + (((buf[1] & 0x0F) << 8) | buf[2])
            if slen > 4096:
                buf.clear()
                break
            if len(buf) < slen:
                break
            sec = bytes(buf[:slen])
            del buf[:slen]
            if mpeg_crc32(sec) != 0:
                continue
            if len(sec) < 12:
                continue
            tid = sec[0]
            if tid != 0xCD:  # STT changes every second and is cheap; everything else is deduplicated
                # id = table_id_extension + section_number (+ ETM_id for ETT); version byte excluded
                ident = sec[3:5] + sec[6:7] + (sec[9:13] if tid == 0xCC else b"")
                slot = (pid, tid, ident)
                crc = sec[-4:]
                if self._last_section_crc.get(slot) == crc:
                    continue
                self._last_section_crc[slot] = crc
            try:
                self._parse_section(pid, sec)
            except (IndexError, struct.error):
                # A CRC-valid but structurally short section must never stop the stream thread.
                continue

    def _parse_section(self, pid: int, s: bytes) -> None:
        tid = s[0]
        if tid == 0x00 and pid == 0x0000:  # PAT
            tsid = (s[3] << 8) | s[4]
            if self._tsid is not None and tsid != self._tsid:
                # Another transport stream is arriving on this RF (late data of the previous mux
                # was parsed first): forget what was learned and start over with this one.
                keep_crc = (pid, tid, s[3:5] + s[6:7])
                self._clear_psi_state()
                self._last_section_crc[keep_crc] = s[-4:]
            self._tsid = tsid
            pos = 8
            changed = False
            while pos + 4 <= len(s) - 4:
                pnum = (s[pos] << 8) | s[pos + 1]
                ppid = ((s[pos + 2] & 0x1F) << 8) | s[pos + 3]
                pos += 4
                if pnum != 0 and self._pat_programs.get(pnum) != ppid:
                    self._pat_programs[pnum] = ppid
                    self._psi_pids.add(ppid)
                    changed = True
            if changed:
                self._rebuild_channels()

        elif tid == 0x02:  # PMT
            pnum = (s[3] << 8) | s[4]
            pcr_pid = ((s[8] & 0x1F) << 8) | s[9]
            pilen = ((s[10] & 0x0F) << 8) | s[11]
            pos = 12 + pilen
            v_pid, v_type = 0, 0x02
            audios: List[AudioTrackInfo] = []
            while pos + 5 <= len(s) - 4:
                stype = s[pos]
                epid = ((s[pos + 1] & 0x1F) << 8) | s[pos + 2]
                eslen = ((s[pos + 3] & 0x0F) << 8) | s[pos + 4]
                descs = s[pos + 5 : pos + 5 + eslen]
                pos += 5 + eslen
                if stype in (0x02, 0x1B, 0x24) and v_pid == 0:
                    v_pid, v_type = epid, stype
                elif stype in (0x81, 0x87, 0x03, 0x04, 0x0F, 0x11):
                    lang = self._parse_iso639(descs) or ("kor" if not audios else "sub")
                    lbl = "주음성 (한국어)" if not audios else f"부음성 ({lang})"
                    audios.append(AudioTrackInfo(pid=epid, stream_type=stype, lang=lang, label=lbl))
            self._pmt_info[pnum] = {
                "pcr_pid": pcr_pid,
                "video_pid": v_pid,
                "video_type": v_type,
                "audios": audios,
            }
            self._rebuild_channels()

        elif tid == 0xC7 and pid == 0x1FFB:  # MGT
            n_tables = (s[9] << 8) | s[10]
            pos = 11
            for _ in range(n_tables):
                if pos + 11 > len(s) - 4:
                    break
                ttype = (s[pos] << 8) | s[pos + 1]
                tpid = ((s[pos + 2] & 0x1F) << 8) | s[pos + 3]
                dlen = ((s[pos + 9] & 0x0F) << 8) | s[pos + 10]
                pos += 11 + dlen
                if 0x0100 <= ttype <= 0x017F:  # EIT-0..127
                    self._eit_pids.add(tpid)
                    self._psi_pids.add(tpid)
                elif 0x0200 <= ttype <= 0x027F:  # ETT-0..127
                    self._ett_pids.add(tpid)
                    self._psi_pids.add(tpid)

        elif tid in (0xC8, 0xC9) and pid == 0x1FFB:  # TVCT / CVCT
            nch = s[9]
            pos = 10
            for _ in range(nch):
                if pos + 32 > len(s) - 4:
                    break
                sname = s[pos : pos + 14].decode("utf-16be", errors="ignore").rstrip("\x00").strip()
                num_part = struct.unpack(">I", s[pos + 14 : pos + 18])[0]
                major = (num_part >> 18) & 0x3FF
                minor = (num_part >> 8) & 0x3FF
                prog = struct.unpack(">H", s[pos + 24 : pos + 26])[0]
                flags = s[pos + 26]
                access_ctrl = bool((flags >> 5) & 1)
                stype = s[pos + 27] & 0x3F
                src_id = struct.unpack(">H", s[pos + 28 : pos + 30])[0]
                dlen = struct.unpack(">H", s[pos + 30 : pos + 32])[0] & 0x3FF
                descs = s[pos + 32 : pos + 32 + dlen]
                pos += 32 + dlen
                if stype not in (0x02, 0x00) and prog == 0:
                    continue
                ext_name, sld_vpid, sld_audios = self._parse_vct_descriptors(descs)
                self._vct_info[prog] = {
                    "from_vct": True,
                    "major": major,
                    "minor": minor,
                    "name": sname or ext_name or f"CH {self.phys_channel}-{prog}",
                    "ext_name": ext_name,
                    "source_id": src_id,
                    "access_controlled": access_ctrl,
                    "sld_vpid": sld_vpid,
                    "sld_audios": sld_audios,
                }
            self._rebuild_channels()

        elif tid == 0xCD and pid == 0x1FFB:  # STT
            if len(s) >= 15:
                self.gps_utc_offset = s[13] or 18

        elif tid == 0xCB:  # EIT
            src_id = (s[3] << 8) | s[4]
            nev = s[9]
            pos = 10
            src_events = self.epg_by_source.setdefault(src_id, {})
            updated = False
            for _ in range(nev):
                if pos + 10 > len(s) - 4:
                    break
                ev_id = ((s[pos] & 0x3F) << 8) | s[pos + 1]
                st_gps = struct.unpack(">I", s[pos + 2 : pos + 6])[0]
                dur = ((s[pos + 6] & 0x0F) << 16) | (s[pos + 7] << 8) | s[pos + 8]
                tlen = s[pos + 9]
                raw_title = decode_mss(s[pos + 10 : pos + 10 + tlen])
                pos += 10 + tlen
                if pos + 2 > len(s) - 4:
                    break
                dlen = ((s[pos] & 0x0F) << 8) | s[pos + 1]
                descs = s[pos + 2 : pos + 2 + dlen]
                pos += 2 + dlen

                clean_title, badges = parse_korean_title_badges(raw_title)
                rating = self._parse_rating_descriptor(descs)
                st_unix = GPS_EPOCH_UNIX + st_gps - self.gps_utc_offset
                desc = self._ett_texts.get((src_id, ev_id), "")
                if ev_id in src_events and src_events[ev_id].description and not desc:
                    desc = src_events[ev_id].description
                src_events[ev_id] = EpgEvent(
                    source_id=src_id,
                    event_id=ev_id,
                    start_unix=st_unix,
                    duration_sec=dur,
                    raw_title=raw_title,
                    title=clean_title or raw_title or "(제목 없음)",
                    badges=badges,
                    description=desc,
                    rating=rating,
                )
                updated = True
            if updated and self.on_epg_updated:
                self.on_epg_updated(src_id)

        elif tid == 0xCC:  # ETT
            if len(s) < 17:
                return
            etm_id = struct.unpack(">I", s[9:13])[0]
            if (etm_id & 0x03) == 0x02:  # Event ETM
                src_id = (etm_id >> 16) & 0xFFFF
                ev_id = (etm_id >> 2) & 0x3FFF
                txt = decode_mss(s[13:-4])
                if txt:
                    self._ett_texts[(src_id, ev_id)] = txt
                    ev = self.epg_by_source.get(src_id, {}).get(ev_id)
                    if ev and ev.description != txt:
                        ev.description = txt
                        if self.on_epg_updated:
                            self.on_epg_updated(src_id)

    @staticmethod
    def _parse_iso639(descs: bytes) -> str:
        p = 0
        while p + 2 <= len(descs):
            t, l = descs[p], descs[p + 1]
            b = descs[p + 2 : p + 2 + l]
            p += 2 + l
            if t == 0x0A and len(b) >= 3:
                return b[:3].decode("ascii", errors="ignore").strip("\x00")
            if t == 0x81 and len(b) >= 8:
                # ATSC AC-3 audio_stream_descriptor may end with 3-byte lang code
                tail = b[-3:]
                if all(0x61 <= c <= 0x7A for c in tail):
                    return tail.decode("ascii")
        return ""

    @staticmethod
    def _parse_vct_descriptors(descs: bytes) -> Tuple[str, int, List[AudioTrackInfo]]:
        ext_name = ""
        v_pid = 0
        audios: List[AudioTrackInfo] = []
        p = 0
        while p + 2 <= len(descs):
            t, l = descs[p], descs[p + 1]
            b = descs[p + 2 : p + 2 + l]
            p += 2 + l
            if t == 0xA0:  # Extended Channel Name
                ext_name = decode_mss(b)
            elif t == 0xA1 and len(b) >= 3:  # Service Location Descriptor
                nel = b[2]
                ep = 3
                for _ in range(nel):
                    if ep + 6 > len(b):
                        break
                    st = b[ep]
                    epid = ((b[ep + 1] & 0x1F) << 8) | b[ep + 2]
                    lang = b[ep + 3 : ep + 6].decode("ascii", errors="ignore").strip("\x00") or "kor"
                    ep += 6
                    if st in (0x02, 0x1B, 0x24) and v_pid == 0:
                        v_pid = epid
                    elif st in (0x81, 0x87, 0x03, 0x04, 0x0F):
                        lbl = "주음성 (한국어)" if not audios else f"부음성 ({lang})"
                        audios.append(AudioTrackInfo(pid=epid, stream_type=st, lang=lang, label=lbl))
        return ext_name, v_pid, audios

    @staticmethod
    def _parse_rating_descriptor(descs: bytes) -> str:
        p = 0
        while p + 2 <= len(descs):
            t, l = descs[p], descs[p + 1]
            b = descs[p + 2 : p + 2 + l]
            p += 2 + l
            if t == 0x87 and len(b) >= 1:
                # A/65 content_advisory_descriptor: for each region
                #   rating_region(8) rated_dimensions(8) {dimension(8) reserved(4) value(4)}*
                #   rating_description_length(8) rating_description_text(MSS)
                q = 1
                for _ in range(b[0] & 0x3F):
                    if q + 2 > len(b):
                        break
                    dims = b[q + 1]
                    q += 2 + 2 * dims
                    if q >= len(b):
                        break
                    dlen = b[q]
                    txt = decode_mss(b[q + 1 : q + 1 + dlen]) if dlen else ""
                    q += 1 + dlen
                    if txt:
                        return txt
        return ""

    def _rebuild_channels(self) -> None:
        progs = set(self._pat_programs.keys()) | set(self._pmt_info.keys()) | set(self._vct_info.keys())
        progs.discard(0)
        changed = False

        # PIDs declared by each program (PMT + VCT service location). The "main audio PID + 1"
        # heuristic below must never steal a PID that belongs to a different program.
        declared: Dict[int, Set[int]] = {}
        for pnum in progs:
            pmt = self._pmt_info.get(pnum, {})
            vct = self._vct_info.get(pnum, {})
            pids = {t.pid for t in pmt.get("audios", [])} | {t.pid for t in vct.get("sld_audios", [])}
            for vp in (pmt.get("video_pid"), vct.get("sld_vpid"), pmt.get("pcr_pid")):
                if vp:
                    pids.add(vp)
            declared[pnum] = pids
        declared_elsewhere: Dict[int, Set[int]] = {
            pnum: set().union(*[p for other, p in declared.items() if other != pnum]) if len(declared) > 1 else set()
            for pnum in progs
        }

        for pnum in sorted(progs):
            pmt = self._pmt_info.get(pnum, {})
            vct = self._vct_info.get(pnum, {})
            v_pid = pmt.get("video_pid") or vct.get("sld_vpid") or 0
            if v_pid == 0:
                continue
            v_type = pmt.get("video_type", 0x02)
            pcr_pid = pmt.get("pcr_pid") or v_pid

            # Merge PMT audios + VCT SLD audios + Korean unreferenced secondary AC-3 PID (main_pid + 1)
            track_by_pid: Dict[int, AudioTrackInfo] = {}
            for src_list in (pmt.get("audios", []), vct.get("sld_audios", [])):
                for tr in src_list:
                    if tr.pid not in track_by_pid:
                        track_by_pid[tr.pid] = AudioTrackInfo(
                            pid=tr.pid,
                            stream_type=tr.stream_type,
                            lang=tr.lang,
                            label=tr.label,
                        )

            if track_by_pid:
                main_pid = next(iter(track_by_pid.keys()))
                sub_cand = main_pid + 1
                if (
                    sub_cand in self._ac3_probed
                    and sub_cand not in track_by_pid
                    and sub_cand not in declared_elsewhere.get(pnum, set())
                ):
                    br, acmod, bsmod = self._ac3_probed[sub_cand]
                    sub_lbl = "부음성 (화면해설)" if bsmod == 2 else "부음성 (외국어/화면해설)"
                    track_by_pid[sub_cand] = AudioTrackInfo(
                        pid=sub_cand,
                        stream_type=0x81,
                        lang="eng" if bsmod != 2 else "kor",
                        label=sub_lbl,
                        bitrate_kbps=br,
                        acmod=acmod,
                        bsmod=bsmod,
                    )

            for pid, tr in track_by_pid.items():
                if pid in self._ac3_probed:
                    br, acmod, bsmod = self._ac3_probed[pid]
                    tr.bitrate_kbps = br
                    tr.acmod = acmod
                    tr.bsmod = bsmod

            ch = VirtualChannel(
                input_type=self.input_type,
                phys_channel=self.phys_channel,
                major=vct.get("major", self.phys_channel),
                minor=vct.get("minor", pnum),
                name=vct.get("name", f"CH {self.phys_channel}-{pnum}"),
                extended_name=vct.get("ext_name", ""),
                program_number=pnum,
                # 0 = unknown: without a VCT there is no source_id, so no EPG can be matched
                source_id=vct.get("source_id", 0),
                video_pid=v_pid,
                video_stream_type=v_type,
                pcr_pid=pcr_pid,
                audio_tracks=list(track_by_pid.values()),
                access_controlled=vct.get("access_controlled", False),
                psip_named=bool(vct.get("from_vct")),
            )
            prev = self.channels.get(pnum)
            if prev != ch:
                self.channels[pnum] = ch
                changed = True

        if changed and self.on_channels_updated:
            self.on_channels_updated(self.get_channels())

    def get_channels(self) -> List[VirtualChannel]:
        with self._lock:
            return sorted(self.channels.values(), key=lambda c: (c.major, c.minor, c.program_number))

    def _epg_store_for(self, input_type: Optional[str], phys_channel: Optional[int]) -> Dict[int, Dict[int, EpgEvent]]:
        if input_type is None or phys_channel is None:
            return self.epg_by_source
        return self._epg_stores.get((input_type, phys_channel), {})

    def get_epg_events(
        self,
        source_id: int,
        input_type: Optional[str] = None,
        phys_channel: Optional[int] = None,
    ) -> List[EpgEvent]:
        """Events of one source on one mux (default: the mux being received), sorted by start time."""
        with self._lock:
            evs = list(self._epg_store_for(input_type, phys_channel).get(source_id, {}).values())
            return sorted(evs, key=lambda e: e.start_unix)

    def find_epg_event(
        self,
        source_id: int,
        event_id: int,
        input_type: Optional[str] = None,
        phys_channel: Optional[int] = None,
    ) -> Optional[EpgEvent]:
        with self._lock:
            return self._epg_store_for(input_type, phys_channel).get(source_id, {}).get(event_id)


class SptsRewriter:
    """
    Filters a Multi-Program TS (MPTS) into a clean Single-Program TS (SPTS)
    for instant zero-skew playback and multi-audio track exposure in libmpv.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._video_pid: int = 0x11
        self._video_type: int = 0x02
        self._audio_tracks: List[AudioTrackInfo] = []
        self._keep_pids: Set[int] = {0x11, 0x14, 0x15}
        self._pat_sec: bytes = b""
        self._pmt_sec: bytes = b""
        self._cc_pat: int = 0
        self._cc_pmt: int = 0
        self._pkt_counter: int = 0
        self._synced_keyframe: bool = False
        self._pcr_pid: int = 0x11
        self._pmt_version: int = 0
        self._pmt_body: bytes = b""
        self.configure(0x11, 0x02, [AudioTrackInfo(pid=0x14, lang="kor"), AudioTrackInfo(pid=0x15, lang="eng", label="부음성")])

    @property
    def audio_pids(self) -> List[int]:
        with self._lock:
            return [t.pid for t in self._audio_tracks]

    @property
    def video_pid(self) -> int:
        return self._video_pid

    @property
    def pcr_pid(self) -> int:
        return self._pcr_pid

    def configure(
        self,
        video_pid: int,
        video_type: int,
        audio_tracks: List[AudioTrackInfo],
        reset_sync: bool = True,
        pcr_pid: int = 0,
    ) -> None:
        with self._lock:
            self._video_pid = video_pid
            self._video_type = video_type or 0x02
            self._audio_tracks = list(audio_tracks) if audio_tracks else [AudioTrackInfo(pid=video_pid + 3)]
            # Broadcasters may carry the PCR on its own PID; it must be kept and declared as such.
            self._pcr_pid = pcr_pid if 0x10 <= pcr_pid < 0x1FFF else video_pid
            self._keep_pids = {video_pid, self._pcr_pid} | {t.pid for t in self._audio_tracks}
            if reset_sync:
                self._synced_keyframe = False

            pat = bytearray([0x00, 0xB0, 0x0D, 0x00, 0x01, 0xC1, 0x00, 0x00, 0x00, 0x01, 0xE0, 0x10])
            pat.extend(mpeg_crc32(pat).to_bytes(4, "big"))
            self._pat_sec = bytes(pat)

            es = bytearray([self._video_type, 0xE0 | ((video_pid >> 8) & 0x1F), video_pid & 0xFF, 0xF0, 0x00])
            for idx, tr in enumerate(self._audio_tracks):
                lang_str = (tr.lang if len(tr.lang) == 3 else ("kor" if idx == 0 else "eng")).encode("ascii", "ignore")
                if len(lang_str) != 3:
                    lang_str = b"kor" if idx == 0 else b"eng"
                audio_type_byte = 0x03 if tr.bsmod == 2 else 0x00
                es.extend([
                    tr.stream_type,
                    0xE0 | ((tr.pid >> 8) & 0x1F),
                    tr.pid & 0xFF,
                    0xF0,
                    0x06,
                    0x0A,
                    0x04,
                    lang_str[0],
                    lang_str[1],
                    lang_str[2],
                    audio_type_byte,
                ])
            slen = 9 + len(es) + 4
            body = bytes([self._pcr_pid >> 8, self._pcr_pid & 0xFF]) + bytes(es)
            if self._pmt_body and body != self._pmt_body:
                # version_number must change whenever the PMT content changes (ISO/IEC 13818-1)
                self._pmt_version = (self._pmt_version + 1) & 0x1F
            self._pmt_body = body
            pmt = bytearray([
                0x02,
                0xB0 | ((slen >> 8) & 0x0F),
                slen & 0xFF,
                0x00,
                0x01,
                0xC1 | (self._pmt_version << 1),
                0x00,
                0x00,
                0xE0 | ((self._pcr_pid >> 8) & 0x1F),
                self._pcr_pid & 0xFF,
                0xF0,
                0x00,
            ]) + es
            pmt.extend(mpeg_crc32(pmt).to_bytes(4, "big"))
            self._pmt_sec = bytes(pmt)

    @staticmethod
    def _wrap_psi(pid: int, cc: int, sec: bytes) -> bytes:
        hdr = bytearray([0x47, 0x40 | ((pid >> 8) & 0x1F), pid & 0xFF, 0x10 | (cc & 0x0F), 0x00])
        body = hdr + sec
        return bytes(body + b"\xFF" * (188 - len(body)))

    def process_chunk(self, chunk: bytes) -> bytes:
        out = bytearray()
        mv = memoryview(chunk)
        n = len(mv)
        with self._lock:
            vpid = self._video_pid
            keep = self._keep_pids
            pat_sec = self._pat_sec
            pmt_sec = self._pmt_sec

            for i in range(0, n - 187, 188):
                if mv[i] != 0x47:
                    continue
                pkt = bytes(mv[i : i + 188])
                pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
                if pid not in keep:
                    continue
                if not self._synced_keyframe:
                    if pid == vpid and (pkt[1] & 0x40):
                        self._synced_keyframe = True
                        out.extend(self._wrap_psi(0x0000, self._cc_pat, pat_sec)); self._cc_pat += 1
                        out.extend(self._wrap_psi(0x0010, self._cc_pmt, pmt_sec)); self._cc_pmt += 1
                    else:
                        continue

                if self._pkt_counter % 250 == 0:
                    out.extend(self._wrap_psi(0x0000, self._cc_pat, pat_sec)); self._cc_pat += 1
                    out.extend(self._wrap_psi(0x0010, self._cc_pmt, pmt_sec)); self._cc_pmt += 1
                self._pkt_counter += 1
                out.extend(pkt)
        return bytes(out)


def import_potplayer_channels() -> List[VirtualChannel]:
    """Import existing BDA DTV channels from PotPlayer registry if available on Windows."""
    try:
        import winreg
    except ImportError:
        return []
    channels: List[VirtualChannel] = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\DAUM\PotPlayer64\BdaTvChlList") as key:
            idx = 0
            while True:
                try:
                    _, val, _ = winreg.EnumValue(key, idx)
                except OSError:
                    break
                idx += 1
                if not isinstance(val, str) or "," not in val:
                    continue
                # Format: "-1,phys_ch,v_pid,a_pid,0,0,freq_khz,0,0,0,Name"
                parts = val.split(",")
                if len(parts) < 11:
                    continue
                try:
                    phys = int(parts[1])
                    vpid = int(parts[2])
                    apid = int(parts[3])
                    freq = int(parts[6])
                    name = ",".join(parts[10:]).strip() or f"CH {phys}"
                except ValueError:
                    continue
                # Cable frequencies for ch 14..19 are ~121250..151250 kHz; Air UHF 14+ >= 470000 kHz
                inp = "air" if freq >= 470000 else "cable"
                prog = 2 if vpid >= 0x20 else 1
                tracks = [AudioTrackInfo(pid=apid, stream_type=0x81, lang="kor", label="주음성 (한국어)")]
                channels.append(
                    VirtualChannel(
                        input_type=inp,
                        phys_channel=phys,
                        major=phys,
                        minor=prog,
                        name=name,
                        program_number=prog,
                        source_id=prog,
                        video_pid=vpid,
                        pcr_pid=vpid,
                        audio_tracks=tracks,
                    )
                )
    except OSError:
        return []
    return channels
