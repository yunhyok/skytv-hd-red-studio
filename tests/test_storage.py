"""Settings / channel list persistence."""
from __future__ import annotations

import json
import os

from skytv.psip import AudioTrackInfo, VirtualChannel
from skytv.storage import StorageManager, settings_from_raw


def ch(phys=14, program=1, vpid=0x11, name="KBS1", major=9, minor=1, audio=(0x14,), named=True, source_id=1):
    return VirtualChannel(
        input_type="air", phys_channel=phys, major=major, minor=minor, name=name,
        program_number=program, source_id=source_id, video_pid=vpid, pcr_pid=vpid,
        audio_tracks=[AudioTrackInfo(pid=p) for p in audio], psip_named=named,
    )


def test_invalid_settings_values_fall_back_to_defaults():
    s = settings_from_raw({
        "volume": "loud", "timeshift_minutes": 99999, "aspect_ratio": "21:9",
        "muted": 1, "caption_service": 0, "remux_format": "mkv", "unknown_key": 5,
    })
    assert s.volume == 85            # wrong type ignored
    assert s.timeshift_minutes == 240  # clamped
    assert s.aspect_ratio == "16:9"  # not an allowed choice
    assert s.muted is False          # 1 is not a bool
    assert s.caption_service == 1
    assert s.remux_format == "mkv"
    assert settings_from_raw(["not", "a", "dict"]).volume == 85


def test_corrupt_channel_file_is_kept_as_backup_not_overwritten(data_dir):
    os.makedirs(data_dir)
    (data_dir / "channels.json").write_text('[{"input_type": "air", "phys_ch', encoding="utf-8")
    st = StorageManager()
    assert st.channels == []
    assert st.load_warnings
    backups = [p.name for p in data_dir.iterdir() if p.name.startswith("channels.json.corrupt-")]
    assert len(backups) == 1
    assert (data_dir / backups[0]).read_text(encoding="utf-8").startswith('[{"input_type"')


def test_one_broken_channel_entry_does_not_lose_the_others(data_dir):
    os.makedirs(data_dir)
    good = ch().to_dict()
    (data_dir / "channels.json").write_text(json.dumps([good, {"name": "broken"}, 7]), encoding="utf-8")
    st = StorageManager()
    assert [c.name for c in st.channels] == ["KBS1"]
    assert any("2" in w for w in st.load_warnings)


def test_saving_leaves_no_temporary_files(data_dir):
    st = StorageManager()
    st.channels.append(ch())
    st.save_channels()
    st.save_settings()
    assert sorted(p.name for p in data_dir.iterdir() if p.is_file()) == ["channels.json", "settings.json"]
    assert json.loads((data_dir / "channels.json").read_text(encoding="utf-8"))[0]["name"] == "KBS1"


def test_guessed_numbers_do_not_overwrite_stored_ones():
    st = StorageManager()
    st.merge_discovered_channels([ch(name="KBS1", major=9, minor=1, source_id=5)])
    # PAT/PMT arrived but no VCT yet: placeholder numbers must not replace the real ones
    guess = ch(name="CH 14-1", major=14, minor=1, named=False, source_id=0, audio=(0x14, 0x15))
    assert st.merge_discovered_channels([guess], respect_deleted=True) is True  # audio list grew
    stored = st.channels[0]
    assert (stored.major, stored.minor, stored.name, stored.source_id) == (9, 1, "KBS1", 5)
    assert [t.pid for t in stored.audio_tracks] == [0x14, 0x15]


def test_user_given_name_is_preserved_but_numbers_follow_the_vct():
    st = StorageManager()
    st.merge_discovered_channels([ch(name="KBS1", major=9, minor=1)])
    st.channels[0].name = "내 채널"
    st.merge_discovered_channels([ch(name="KBS1 HD", major=9, minor=2)], preserve_names=True)
    assert (st.channels[0].name, st.channels[0].minor) == ("내 채널", 2)
    st.merge_discovered_channels([ch(name="KBS1 HD", major=9, minor=2)], preserve_names=False)
    assert st.channels[0].name == "KBS1 HD"


def test_deleted_channel_is_not_brought_back_by_live_discovery():
    st = StorageManager()
    st.merge_discovered_channels([ch(program=1, name="KBS1"), ch(program=2, vpid=0x21, name="KBS2", minor=2)])
    st.delete_channel(st.channels[1].key)
    assert [c.name for c in st.channels] == ["KBS1"]

    both = [ch(program=1, name="KBS1"), ch(program=2, vpid=0x21, name="KBS2", minor=2)]
    st.merge_discovered_channels(both, respect_deleted=True)      # watching TV on that mux
    assert [c.name for c in st.channels] == ["KBS1"]

    st2 = StorageManager()                                         # survives a restart
    st2.merge_discovered_channels(both, respect_deleted=True)
    assert [c.name for c in st2.channels] == ["KBS1"]

    st2.merge_discovered_channels(both, respect_deleted=False)     # an explicit channel scan
    assert sorted(c.name for c in st2.channels) == ["KBS1", "KBS2"]
    assert st2.settings.deleted_channel_keys == []


def test_changed_program_number_remaps_the_channel_key():
    st = StorageManager()
    st.channels.append(ch(program=1, vpid=0x11))       # e.g. imported with a guessed program number
    old_key = st.channels[0].key
    st.settings.last_channel_key = old_key
    seen = []
    st.key_remap_listeners.append(seen.append)

    st.merge_discovered_channels([ch(program=3, vpid=0x11)])
    new_key = st.channels[0].key
    assert new_key != old_key and len(st.channels) == 1
    assert seen == [{old_key: new_key}]
    assert st.settings.last_channel_key == new_key


def test_prune_only_touches_the_scanned_input_type():
    st = StorageManager()
    keep = ch(phys=14)
    gone = ch(phys=50, name="OLD")
    cable = VirtualChannel(input_type="cable", phys_channel=3, major=3, minor=1, name="CABLE")
    st.channels.extend([keep, gone, cable])
    assert st.prune_channels("air", {keep.key}) == 1
    assert sorted(c.name for c in st.channels) == ["CABLE", "KBS1"]
