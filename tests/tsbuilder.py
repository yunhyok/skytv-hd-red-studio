"""Builds small synthetic ATSC transport streams (PAT/PMT/TVCT/STT/EIT, AC-3 PES, video) for tests."""
from __future__ import annotations

import struct
from typing import Dict, Iterable, Sequence, Tuple

from skytv.psip import mpeg_crc32

GPS_EPOCH_UNIX = 315964800


def _finish(table_id: int, body: bytes, private: bool) -> bytes:
    """Prefix table_id + section_length and append the CRC-32."""
    slen = len(body) + 4
    flags = 0xB0 if not private else 0xF0
    sec = bytes([table_id, flags | ((slen >> 8) & 0x0F), slen & 0xFF]) + body
    return sec + mpeg_crc32(sec).to_bytes(4, "big")


def pat(tsid: int, programs: Dict[int, int], version: int = 0) -> bytes:
    body = struct.pack(">H", tsid) + bytes([0xC1 | (version << 1), 0, 0])
    for pnum, pid in programs.items():
        body += struct.pack(">HH", pnum, 0xE000 | pid)
    return _finish(0x00, body, private=False)


def pmt(pnum: int, pcr_pid: int, streams: Sequence[Tuple[int, int, bytes]], version: int = 0) -> bytes:
    body = struct.pack(">H", pnum) + bytes([0xC1 | (version << 1), 0, 0])
    body += struct.pack(">HH", 0xE000 | pcr_pid, 0xF000)
    for stype, pid, descs in streams:
        body += bytes([stype]) + struct.pack(">HH", 0xE000 | pid, 0xF000 | len(descs)) + descs
    return _finish(0x02, body, private=False)


def lang_desc(code: str) -> bytes:
    return bytes([0x0A, 0x04]) + code.encode("ascii") + b"\x00"


def tvct(tsid: int, channels: Iterable[dict], version: int = 0, claim_channels: int = -1) -> bytes:
    chans = list(channels)
    body = struct.pack(">H", tsid) + bytes([0xC1 | (version << 1), 0, 0, 0])
    body += bytes([len(chans) if claim_channels < 0 else claim_channels])
    for c in chans:
        name = c["name"].encode("utf-16be")[:14].ljust(14, b"\x00")
        num = (0xF << 28) | (c["major"] << 18) | (c["minor"] << 8) | 0x04
        descs = c.get("descs", b"")
        body += name + struct.pack(">I", num) + struct.pack(">I", 0) + struct.pack(">H", tsid)
        body += struct.pack(">H", c["program"])
        body += bytes([0x0D | (0x20 if c.get("access_controlled") else 0), 0xC0 | 0x02])
        body += struct.pack(">H", c["source_id"]) + struct.pack(">H", 0xFC00 | len(descs)) + descs
    body += struct.pack(">H", 0xFC00)
    return _finish(0xC8, body, private=True)


def stt(gps_utc_offset: int = 18, system_time: int = 0) -> bytes:
    body = bytes([0, 0, 0xC1, 0, 0, 0]) + struct.pack(">I", system_time) + bytes([gps_utc_offset, 0x60, 0x00])
    return _finish(0xCD, body, private=True)


def mss(text: str) -> bytes:
    """ATSC multiple_string_structure with one UTF-16 segment."""
    raw = text.encode("utf-16be")
    return bytes([1]) + b"kor" + bytes([1, 0x00, 0x3F, len(raw)]) + raw


def eit(source_id: int, events: Sequence[Tuple[int, int, int, str]], version: int = 0) -> bytes:
    """events: (event_id, start_unix, duration_sec, title). Assumes GPS-UTC offset 18."""
    body = struct.pack(">H", source_id) + bytes([0xC1 | (version << 1), 0, 0, 0, len(events)])
    for ev_id, start_unix, dur, title in events:
        t = mss(title)
        start_gps = start_unix - GPS_EPOCH_UNIX + 18
        body += struct.pack(">H", 0xC000 | ev_id) + struct.pack(">I", start_gps)
        body += bytes([0xC0 | ((dur >> 16) & 0x0F), (dur >> 8) & 0xFF, dur & 0xFF, len(t)]) + t
        body += struct.pack(">H", 0xF000)
    return _finish(0xCB, body, private=True)


def psi_packets(pid: int, section: bytes, cc: int = 0) -> bytes:
    """Wrap one section into as many 188-byte TS packets as needed."""
    data = b"\x00" + section
    out = bytearray()
    first = True
    while data:
        chunk, data = data[:184], data[184:]
        hdr = bytes([0x47, (0x40 if first else 0x00) | ((pid >> 8) & 0x1F), pid & 0xFF, 0x10 | (cc & 0x0F)])
        out += hdr + chunk.ljust(184, b"\xFF")
        cc += 1
        first = False
    return bytes(out)


def payload_packet(pid: int, payload: bytes, pusi: bool = False, cc: int = 0) -> bytes:
    assert len(payload) <= 184
    hdr = bytes([0x47, (0x40 if pusi else 0x00) | ((pid >> 8) & 0x1F), pid & 0xFF, 0x10 | (cc & 0x0F)])
    return hdr + payload.ljust(184, b"\xFF")


def ac3_pes_packet(pid: int, acmod: int = 2, bsmod: int = 0, frmsizecod: int = 0x1C) -> bytes:
    """First TS packet of a private_stream_1 PES that starts with an AC-3 sync frame header."""
    pes = b"\x00\x00\x01\xBD\x00\x00\x80\x80\x05" + b"\x21\x00\x01\x00\x01"
    ac3 = b"\x0B\x77\x00\x00" + bytes([frmsizecod, (8 << 3) | bsmod, acmod << 5]) + b"\x00" * 16
    return payload_packet(pid, pes + ac3, pusi=True)


def video_packets(pid: int, es: bytes, cc: int = 0) -> bytes:
    """Video elementary stream as one PES spread over TS packets."""
    data = b"\x00\x00\x01\xE0\x00\x00\x80\x00\x00" + es
    out = bytearray()
    first = True
    while data:
        chunk, data = data[:184], data[184:]
        if len(chunk) < 184:  # stuff with an adaptation field so no filler reaches the ES
            pad = 184 - len(chunk)
            af = bytes([pad - 1]) + (b"\x00" + b"\xFF" * (pad - 2) if pad > 1 else b"")
            hdr = bytes([0x47, (0x40 if first else 0) | ((pid >> 8) & 0x1F), pid & 0xFF, 0x30 | (cc & 0x0F)])
            out += hdr + af + chunk
        else:
            hdr = bytes([0x47, (0x40 if first else 0) | ((pid >> 8) & 0x1F), pid & 0xFF, 0x10 | (cc & 0x0F)])
            out += hdr + chunk
        cc += 1
        first = False
    return bytes(out)


def dtvcc_packet(service_payload: bytes, service: int = 1) -> bytes:
    """CEA-708 caption channel packet holding one service block."""
    blk = bytes([(service << 5) | len(service_payload)]) + service_payload
    words = (1 + len(blk) + 1) // 2
    pkt = bytes([words & 0x3F]) + blk
    return pkt + (b"\x00" if len(pkt) % 2 else b"")


def caption_text_payload(text: str) -> bytes:
    """DefineWindow 1 (visible) + form feed + KS X 5005-1 P16 characters + ETX."""
    out = bytearray([0x99, 0x20, 0xD5, 0x32, 0x02, 0x26, 0x11, 0x0C])
    for ch in text:
        enc = ch.encode("cp949")
        out += bytes([0x18]) + (enc if len(enc) == 2 else b"\x00" + enc)
    out.append(0x03)
    return bytes(out)


def mpeg2_picture(temporal_ref: int, coding_type: int, dtvcc: bytes = b"", filler: int = 64) -> bytes:
    """MPEG-2 picture header + optional GA94 user data carrying one DTVCC packet + slice filler."""
    es = b"\x00\x00\x01\x00" + bytes([(temporal_ref >> 2) & 0xFF, ((temporal_ref & 3) << 6) | (coding_type << 3)])
    es += b"\xFF\xF8"
    if dtvcc:
        triplets = bytearray()
        for i in range(0, len(dtvcc), 2):
            triplets += bytes([0xFF if i == 0 else 0xFE, dtvcc[i], dtvcc[i + 1]])
        cc_count = len(triplets) // 3
        es += b"\x00\x00\x01\xB2" + b"GA94\x03" + bytes([0x40 | cc_count, 0xFF]) + bytes(triplets) + b"\xFF"
    return es + b"\x00\x00\x01\x01" + b"\x55" * filler


def simple_mux(tsid: int, name: str, major: int, source_id: int = 1, second_audio: bool = False) -> bytes:
    """One-program mux: video 0x11, audio 0x14 (and unreferenced AC-3 on 0x15 when second_audio)."""
    out = bytearray()
    out += psi_packets(0x0000, pat(tsid, {1: 0x30}))
    out += psi_packets(0x0030, pmt(1, 0x11, [(0x02, 0x11, b""), (0x81, 0x14, lang_desc("kor"))]))
    out += psi_packets(0x1FFB, tvct(tsid, [dict(name=name, major=major, minor=1, program=1, source_id=source_id)]))
    out += payload_packet(0x11, b"\x00\x00\x01\xE0\x00\x00\x80\x00\x00" + b"\x00\x00\x01\x00\x00\x0F\xFF\xF8", pusi=True)
    out += payload_packet(0x11, b"\x55" * 184)
    out += ac3_pes_packet(0x14)
    if second_audio:
        out += ac3_pes_packet(0x15, bsmod=2)
    return bytes(out)
