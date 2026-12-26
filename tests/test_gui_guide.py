"""
The programme guide shows exactly one channel: the one being watched after any channel change,
or a row the user picked in the list afterwards. The channel list selects one row at a time.
"""
from __future__ import annotations

import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractItemView

from conftest import needs_libmpv
from guihelpers import feed_eit, guide_titles, pump

pytestmark = needs_libmpv

SELECTION_COLOR = "#345d8c"      # selection-background-color of the theme


def _selected_rows(table) -> list:
    return sorted({i.row() for i in table.selectedIndexes()})


def _row_of(win, ch) -> int:
    for r in range(win.tbl_channels.rowCount()):
        if win.tbl_channels.item(r, 1).data(Qt.UserRole) == ch.key:
            return r
    return -1


def test_guide_follows_every_channel_change_and_is_not_swapped_by_later_updates(app, window):
    win = window("ok", channels=(14, 15, 20))
    ch14, ch15, _ = win.storage.channels
    now = int(time.time())
    win.tbl_channels.selectRow(0)                                 # the user clicked CH14 once ...
    assert win.tune_to_channel(ch14)                              # ... and watches it
    feed_eit(win, [(1, now - 600, 3600, "뉴스 14")])
    assert pump(app, 3, until=lambda: guide_titles(win) == ["뉴스 14"])

    win._step_channel(1)                                          # Down key / "다음채널" button
    assert win.engine.current_channel.key == ch15.key
    assert _selected_rows(win.tbl_channels) == [_row_of(win, ch15)]   # the list follows; one row only
    assert "CH15" in win.lbl_epg_ch.text() and guide_titles(win) == []

    feed_eit(win, [(1, now - 600, 3600, "드라마 15")])            # EIT of the new channel arrives
    assert pump(app, 3, until=lambda: guide_titles(win) == ["드라마 15"])
    feed_eit(win, [(2, now + 3000, 1800, "영화 15")])              # v1.1.0 fell back to the clicked row here
    assert pump(app, 3, until=lambda: guide_titles(win) == ["드라마 15", "영화 15"])
    assert "CH15" in win.lbl_epg_ch.text() and "시청 중인 채널" in win.lbl_epg_ch.text()


def test_guide_is_current_when_its_tab_is_opened_later(app, window):
    win = window("ok")
    now = int(time.time())
    assert win.tune_to_channel(win.storage.channels[0])
    win.side_tabs.setCurrentIndex(0)                              # the EPG tab is not in front
    feed_eit(win, [(1, now - 600, 3600, "뉴스")])
    pump(app, 1.0)
    win.side_tabs.setCurrentIndex(1)
    assert guide_titles(win) == ["뉴스"]                           # v1.1.0 showed an empty, stale table


def test_a_picked_row_shows_that_channels_guide_until_the_next_channel_change(app, window):
    win = window("ok")
    ch14, ch15 = win.storage.channels
    now = int(time.time())
    assert win.tune_to_channel(ch14)
    feed_eit(win, [(1, now - 600, 3600, "뉴스 14")])
    assert win.tune_to_channel(ch15)
    feed_eit(win, [(1, now - 600, 3600, "드라마 15")])
    assert pump(app, 3, until=lambda: guide_titles(win) == ["드라마 15"])

    win.tbl_channels.selectRow(_row_of(win, ch14))                # the user picks CH14 without tuning
    assert guide_titles(win) == ["뉴스 14"]                        # kept from when RF 14 was received
    assert "CH14" in win.lbl_epg_ch.text() and "시청 중 아님" in win.lbl_epg_ch.text()
    feed_eit(win, [(2, now + 3000, 1800, "영화 15")])              # updates of the watched channel
    pump(app, 1.0)
    assert guide_titles(win) == ["뉴스 14"]                        # do not replace what the user picked

    win._step_channel(1)                                          # any channel change: back to the watched one
    assert win.engine.current_channel.key == ch14.key
    assert "시청 중인 채널" in win.lbl_epg_ch.text() and guide_titles(win) == ["뉴스 14"]


def test_tables_select_one_row_and_the_watched_row_is_not_painted_like_a_selection(app, window):
    win = window("ok", channels=(14, 15, 20))
    ch14, ch15, ch20 = win.storage.channels
    for table in (win.tbl_channels, win.tbl_epg, win.tbl_sched, win.tbl_recs):
        assert table.selectionMode() == QAbstractItemView.SingleSelection

    assert win.tune_to_channel(ch15)
    table = win.tbl_channels
    vp = table.viewport()
    first = table.visualItemRect(table.item(0, 1)).center()
    last = table.visualItemRect(table.item(2, 1)).center()
    QTest.mouseClick(vp, Qt.LeftButton, Qt.NoModifier, first)
    QTest.mouseClick(vp, Qt.LeftButton, Qt.ControlModifier, last)     # Ctrl+click used to add a row
    assert _selected_rows(table) == [2]
    QTest.mouseClick(vp, Qt.LeftButton, Qt.ShiftModifier, first)      # Shift+click used to select a range
    assert _selected_rows(table) == [0]
    table.setFocus()
    QTest.keyClick(table, Qt.Key_Down, Qt.ShiftModifier)              # Shift+Down used to extend it
    assert len(_selected_rows(table)) == 1

    watched = _row_of(win, ch15)
    colors = [table.item(r, 1).background().color().name() for r in range(3)]
    assert colors[watched] != SELECTION_COLOR                         # same colour looked like two selections
    assert colors[watched] != colors[_row_of(win, ch14)]
    assert table.item(watched, 1).font().bold()


def test_selection_follows_its_channel_through_filtering_and_rediscovery(app, window):
    win = window("ok", channels=(14, 15, 20))
    ch14, ch15, ch20 = win.storage.channels
    assert win.tune_to_channel(ch20)
    assert _selected_rows(win.tbl_channels) == [_row_of(win, ch20)]
    win.edt_ch_filter.setText("CH2")                              # only CH20 stays visible
    assert win.tbl_channels.rowCount() == 1 and _selected_rows(win.tbl_channels) == [0]
    assert win._selected_channel().key == ch20.key                # not "row 2", which no longer exists
    win.edt_ch_filter.setText("")
    win._on_channels_discovered_ui([])                            # live PSIP rediscovery rebuilds the list
    assert _selected_rows(win.tbl_channels) == [_row_of(win, ch20)]


def test_guide_drops_finished_programmes_and_moves_the_now_row(app, window):
    win = window("ok")
    assert win.tune_to_channel(win.storage.channels[0])
    now = int(time.time())                                        # after the tuner start, which can be slow
    feed_eit(win, [
        (1, now - 7200, 3600, "끝난 방송"),
        (2, now - 3600, 3606, "지금 방송"),                        # ends in 6 seconds
        (3, now + 6, 1800, "다음 방송"),
    ])
    assert pump(app, 4, until=lambda: guide_titles(win) == ["지금 방송", "다음 방송"])
    now_color = win.tbl_epg.item(0, 1).background().color().name()
    assert win.tbl_epg.item(1, 1).background().color().name() != now_color
    win.tbl_epg.selectRow(1)                                      # the user is reading "다음 방송"

    assert pump(app, 12, until=lambda: guide_titles(win) == ["다음 방송"])  # v1.1.0 never refreshed by itself
    assert win.tbl_epg.item(0, 1).background().color().name() == now_color
    assert win.tbl_epg.currentRow() == 0                          # still the programme that was selected
    assert "다음 방송" in win.txt_epg_desc.toPlainText()


def test_arrow_key_changes_the_channel_and_the_single_selection_moves_with_it(app, window):
    win = window("ok", channels=(14, 15, 20))
    ch14, ch15, ch20 = win.storage.channels
    win.activateWindow()
    if not QTest.qWaitForWindowActive(win, 3000):
        pytest.skip("this Qt platform cannot activate a window, so shortcuts do not fire")
    assert pump(app, 10, until=lambda: win.engine.current_channel is not None)
    table = win.tbl_channels
    QTest.mouseClick(table.viewport(), Qt.LeftButton, Qt.NoModifier, table.visualItemRect(table.item(0, 1)).center())
    assert win.tune_to_channel(ch14)

    QTest.keyClick(table, Qt.Key_Down)                            # the window shortcut, even with the list clicked
    assert pump(app, 5, until=lambda: win.engine.current_channel.key == ch15.key)
    assert _selected_rows(table) == [_row_of(win, ch15)]          # v1.1.0: row 0 stayed selected next to it
    assert "CH15" in win.lbl_epg_ch.text()
    QTest.keyClick(table, Qt.Key_Down)
    assert pump(app, 5, until=lambda: win.engine.current_channel.key == ch20.key)
    assert _selected_rows(table) == [_row_of(win, ch20)]
    assert "CH20" in win.lbl_epg_ch.text()
