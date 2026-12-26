"""CEA-708 / KS X 5005-1 caption decoding and subtitle sidecar files."""
from __future__ import annotations

import os

from skytv.captions import KoreanCaptionDecoder, SubtitleRecorder

import tsbuilder as tb


def test_p16_hangul_packet_is_decoded():
    received = []
    dec = KoreanCaptionDecoder(on_caption=lambda txt, svc: received.append((svc, txt)))
    dec._decode_dtvcc_packet(tb.dtvcc_packet(tb.caption_text_payload("한글")))
    assert received[-1] == (1, "한글")


def test_captions_are_extracted_from_video_ts_packets():
    received = []
    dec = KoreanCaptionDecoder(on_caption=lambda txt, svc: received.append(txt))
    es = (
        tb.mpeg2_picture(0, 3, tb.dtvcc_packet(tb.caption_text_payload("가")))
        + tb.mpeg2_picture(1, 3, tb.dtvcc_packet(tb.caption_text_payload("나")))
        + tb.mpeg2_picture(2, 3)
    )
    ts = tb.video_packets(0x11, es) + tb.payload_packet(0x14, b"\x00" * 184)
    dec.feed_ts_chunk(ts, 0x11)
    dec.flush_es()
    assert received == ["가", "나"]


def test_reference_picture_larger_than_256kb_keeps_display_order():
    # Coded order I(tr=2) B(tr=0) B(tr=1): captions must come out in display order B, B, I.
    # v1.0.0 flushed a picture as soon as 256 KB had accumulated, which emitted the I picture's
    # caption first whenever an HD I-frame was that large.
    received = []
    dec = KoreanCaptionDecoder(on_caption=lambda txt, svc: received.append(txt))
    es = (
        tb.mpeg2_picture(2, 1, tb.dtvcc_packet(tb.caption_text_payload("다")), filler=300_000)
        + tb.mpeg2_picture(0, 3, tb.dtvcc_packet(tb.caption_text_payload("가")))
        + tb.mpeg2_picture(1, 3, tb.dtvcc_packet(tb.caption_text_payload("나")))
        + tb.mpeg2_picture(5, 2)
        + tb.mpeg2_picture(3, 3)
    )
    ts = tb.video_packets(0x11, es)
    for i in range(0, len(ts), 188 * 64):  # arrives in chunks, like from the socket
        dec.feed_ts_chunk(ts[i : i + 188 * 64], 0x11)
    dec.flush_es()
    assert received == ["가", "나", "다"]


def test_reset_from_another_thread_does_not_break_feeding():
    # tune_channel() resets the decoder from the UI thread while the stream thread is feeding it
    import threading
    import time

    dec = KoreanCaptionDecoder()
    ts = tb.video_packets(0x11, tb.mpeg2_picture(0, 3, filler=20_000) * 3)
    stop = threading.Event()
    errors = []

    def feeder():
        try:
            while not stop.is_set():
                dec.feed_ts_chunk(ts, 0x11)
                time.sleep(0.0005)  # like the real reader, which waits on the socket between chunks
        except Exception as exc:  # pragma: no cover - the assertion below reports it
            errors.append(exc)

    t = threading.Thread(target=feeder)
    t.start()
    for _ in range(100):
        dec.reset()
    stop.set()
    t.join(10)
    assert not t.is_alive() and not errors


def test_subtitle_sidecars_are_written(tmp_path):
    rec = SubtitleRecorder()
    rec.start(100.0)
    rec.push(101.0, "안녕하세요")
    rec.push(103.5, "")
    files = rec.finish(104.0, str(tmp_path / "sample"), write_smi=True)
    assert sorted(os.path.splitext(f)[1] for f in files) == [".smi", ".srt"]
    for f in files:
        assert "안녕하세요" in open(f, encoding="utf-8-sig").read()
