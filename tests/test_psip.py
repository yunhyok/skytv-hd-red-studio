"""PSIP / PSI analyzer and SPTS rewriter (synthetic streams, no hardware)."""
from __future__ import annotations

import time

from skytv.psip import AudioTrackInfo, SptsRewriter, TsStreamAnalyzer, mpeg_crc32, parse_korean_title_badges

import tsbuilder as tb


def feed(an: TsStreamAnalyzer, *chunks: bytes) -> None:
    for c in chunks:
        an.feed_chunk(c)


def two_program_mux(tsid: int = 100) -> bytes:
    return (
        tb.psi_packets(0x0000, tb.pat(tsid, {1: 0x30, 2: 0x40}))
        + tb.psi_packets(0x0030, tb.pmt(1, 0x11, [(0x02, 0x11, b""), (0x81, 0x14, tb.lang_desc("kor"))]))
        + tb.psi_packets(0x0040, tb.pmt(2, 0x21, [(0x02, 0x21, b""), (0x81, 0x24, tb.lang_desc("kor"))]))
        + tb.psi_packets(
            0x1FFB,
            tb.tvct(tsid, [
                dict(name="EBS1", major=10, minor=1, program=1, source_id=1),
                dict(name="EBS2", major=10, minor=2, program=2, source_id=2),
            ]),
        )
    )


def test_crc32_matches_the_mpeg2_reference_value():
    # CRC-32/MPEG-2 check value for the ASCII string "123456789"
    assert mpeg_crc32(b"123456789") == 0x0376E6E7


def test_multi_program_mux_is_split_into_virtual_channels():
    an = TsStreamAnalyzer("air", 18)
    feed(an, two_program_mux())
    chs = an.get_channels()
    assert [(c.channel_number_str, c.name, c.program_number, c.source_id) for c in chs] == [
        ("10-1", "EBS1", 1, 1),
        ("10-2", "EBS2", 2, 2),
    ]
    assert all(c.psip_named for c in chs)
    assert [t.pid for t in chs[0].audio_tracks] == [0x14]
    assert chs[0].pcr_pid == 0x11 and chs[1].video_pid == 0x21


def test_numbers_without_vct_are_marked_as_guesses():
    an = TsStreamAnalyzer("air", 18)
    feed(
        an,
        tb.psi_packets(0x0000, tb.pat(7, {3: 0x30})),
        tb.psi_packets(0x0030, tb.pmt(3, 0x11, [(0x02, 0x11, b""), (0x81, 0x14, b"")])),
    )
    (ch,) = an.get_channels()
    assert ch.psip_named is False
    assert ch.source_id == 0  # unknown, so it can never be matched to another channel's EPG


def test_unreferenced_secondary_audio_is_added_to_its_program():
    an = TsStreamAnalyzer("air", 18)
    feed(an, two_program_mux(), tb.ac3_pes_packet(0x15, bsmod=2))
    by_prog = {c.program_number: c for c in an.get_channels()}
    assert [t.pid for t in by_prog[1].audio_tracks] == [0x14, 0x15]
    assert by_prog[1].audio_tracks[1].label == "부음성 (화면해설)"
    assert [t.pid for t in by_prog[2].audio_tracks] == [0x24]


def test_secondary_audio_guess_never_takes_another_programs_pid():
    # Program 2 really owns PID 0x15; program 1 (main audio 0x14) must not claim it as "0x14 + 1".
    an = TsStreamAnalyzer("air", 18)
    feed(
        an,
        tb.psi_packets(0x0000, tb.pat(5, {1: 0x30, 2: 0x40})),
        tb.psi_packets(0x0030, tb.pmt(1, 0x11, [(0x02, 0x11, b""), (0x81, 0x14, b"")])),
        tb.psi_packets(0x0040, tb.pmt(2, 0x21, [(0x02, 0x21, b""), (0x81, 0x15, b"")])),
        tb.ac3_pes_packet(0x15),
    )
    by_prog = {c.program_number: c for c in an.get_channels()}
    assert [t.pid for t in by_prog[1].audio_tracks] == [0x14]
    assert [t.pid for t in by_prog[2].audio_tracks] == [0x15]


def test_new_transport_stream_id_discards_programs_of_the_previous_mux():
    an = TsStreamAnalyzer("air", 18)
    feed(an, two_program_mux(tsid=100))
    assert len(an.get_channels()) == 2
    feed(
        an,
        tb.psi_packets(0x0000, tb.pat(200, {5: 0x50})),
        tb.psi_packets(0x0050, tb.pmt(5, 0x31, [(0x02, 0x31, b""), (0x81, 0x34, b"")])),
    )
    assert [c.program_number for c in an.get_channels()] == [5]


def test_changed_table_with_the_same_version_number_is_parsed():
    an = TsStreamAnalyzer("air", 18)
    feed(
        an,
        tb.psi_packets(0x0000, tb.pat(1, {1: 0x30})),
        tb.psi_packets(0x0030, tb.pmt(1, 0x11, [(0x02, 0x11, b""), (0x81, 0x14, b"")], version=3)),
    )
    feed(an, tb.psi_packets(0x0030, tb.pmt(1, 0x11, [(0x02, 0x11, b""), (0x81, 0x16, b"")], version=3)))
    assert [t.pid for t in an.get_channels()[0].audio_tracks] == [0x16]


def test_epg_is_kept_per_mux_and_survives_channel_changes():
    now = int(time.time())
    an = TsStreamAnalyzer("air", 14)
    feed(an, tb.psi_packets(0x1FFB, tb.stt()), tb.psi_packets(0x1D00, tb.eit(1, [(10, now, 3600, "뉴스 A")])))
    assert an.get_epg_events(1) == []  # EIT PID is unknown until the MGT announces it
    an._psi_pids.add(0x1D00)
    feed(an, tb.psi_packets(0x1D00, tb.eit(1, [(10, now, 3600, "뉴스 A")])))
    assert [e.title for e in an.get_epg_events(1)] == ["뉴스 A"]

    an.reset("air", 15)  # another mux that reuses source_id 1
    an._psi_pids.add(0x1D00)
    feed(an, tb.psi_packets(0x1D00, tb.eit(1, [(10, now, 1800, "드라마 B")])))
    assert [e.title for e in an.get_epg_events(1)] == ["드라마 B"]
    assert [e.title for e in an.get_epg_events(1, "air", 14)] == ["뉴스 A"]

    an.reset("air", 14)  # back again: the earlier guide is still there
    assert [e.title for e in an.get_epg_events(1)] == ["뉴스 A"]
    ev = an.find_epg_event(1, 10, "air", 15)
    assert ev is not None and ev.duration_sec == 1800 and ev.start_unix == now


def test_structurally_short_section_with_valid_crc_is_ignored():
    an = TsStreamAnalyzer("air", 18)
    # claims 5 channels but carries none: must not raise in the stream thread
    feed(an, tb.psi_packets(0x1FFB, tb.tvct(9, [], claim_channels=5)))
    assert an.get_channels() == []


def test_korean_title_badges():
    title, badges = parse_korean_title_badges("뉴스데스크")
    assert title == "뉴스데스크" and badges == []


def test_spts_rewriter_declares_new_audio_and_bumps_pmt_version():
    rw = SptsRewriter()
    rw.configure(0x11, 0x02, [AudioTrackInfo(pid=0x14, lang="kor")], pcr_pid=0x11)
    first_pmt = rw._pmt_sec
    assert rw.audio_pids == [0x14]

    mux = (
        tb.payload_packet(0x14, b"\x01" * 184)                 # before the first video start: dropped
        + tb.payload_packet(0x11, b"\x00\x00\x01\xE0", pusi=True)
        + tb.payload_packet(0x14, b"\x02" * 184)
        + tb.payload_packet(0x15, b"\x03" * 184)                 # not part of the program yet
        + tb.payload_packet(0x99, b"\x04" * 184)
    )
    out = rw.process_chunk(mux)
    pids = [((out[i + 1] & 0x1F) << 8) | out[i + 2] for i in range(0, len(out), 188)]
    assert pids[:2] == [0x0000, 0x0010]      # PAT + PMT are sent first
    assert 0x15 not in pids and 0x99 not in pids
    assert pids.count(0x14) == 1

    rw.configure(
        0x11, 0x02,
        [AudioTrackInfo(pid=0x14, lang="kor"), AudioTrackInfo(pid=0x15, lang="eng")],
        reset_sync=False, pcr_pid=0x11,
    )
    assert rw.audio_pids == [0x14, 0x15]
    new_pmt = rw._pmt_sec
    assert mpeg_crc32(new_pmt) == 0
    assert (new_pmt[5] >> 1) & 0x1F == ((first_pmt[5] >> 1) & 0x1F) + 1  # version_number changed
    out2 = rw.process_chunk(tb.payload_packet(0x15, b"\x03" * 184))
    assert len(out2) == 188  # passes at once, no wait for a new video start (reset_sync=False)


def test_spts_rewriter_keeps_a_separate_pcr_pid():
    rw = SptsRewriter()
    rw.configure(0x31, 0x02, [AudioTrackInfo(pid=0x34)], pcr_pid=0x30)
    assert rw.pcr_pid == 0x30
    pmt = rw._pmt_sec
    assert ((pmt[8] & 0x1F) << 8 | pmt[9]) == 0x30
    out = rw.process_chunk(tb.payload_packet(0x31, b"\x00\x00\x01\xE0", pusi=True) + tb.payload_packet(0x30, b"\x00" * 184))
    pids = [((out[i + 1] & 0x1F) << 8) | out[i + 2] for i in range(0, len(out), 188)]
    assert 0x30 in pids
