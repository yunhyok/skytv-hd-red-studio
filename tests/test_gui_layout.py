"""
The splitter between the video and the side panel can really be dragged: the control bar wraps
instead of forcing its one-row width on the video pane.
"""
from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton, QWidget

from conftest import needs_libmpv
from guihelpers import pump


def _near(a: int, b: int, tolerance: int = 2) -> bool:
    return abs(a - b) <= tolerance


def _drag_handle(app, win, dx: int) -> None:
    handle = win.splitter.handle(1)
    start = handle.rect().center()
    QTest.mousePress(handle, Qt.LeftButton, Qt.NoModifier, start)
    QTest.mouseMove(handle, start + QPoint(dx, 0))
    pump(app, 0.05)
    QTest.mouseRelease(handle, Qt.LeftButton, Qt.NoModifier, start + QPoint(dx, 0))
    pump(app, 0.2)


@needs_libmpv
def test_dragging_the_splitter_widens_the_side_panel_and_the_width_is_remembered(app, window):
    from skytv.main_window import VIDEO_MIN_WIDTH, MainWindow

    win = window("busy")
    pump(app, 0.5)
    assert win.width() == 1360                                    # v1.1.0: the bar's one-row width overrode this
    video_w, side_w = win.splitter.sizes()
    left_min = win.splitter.widget(0).minimumSizeHint().width()
    assert left_min <= VIDEO_MIN_WIDTH + 60                       # v1.1.0: as wide as the whole control bar
    assert video_w - left_min > 300                               # so there is room to give to the panel

    _drag_handle(app, win, -250)
    video_2, side_2 = win.splitter.sizes()
    assert _near(side_2, side_w + 250) and _near(video_2, video_w - 250)   # v1.1.0: nothing moved
    assert win.video_view.width() == video_2

    _drag_handle(app, win, -5000)                                 # as far as it goes
    video_3, side_3 = win.splitter.sizes()
    assert _near(video_3, left_min) and side_3 > side_2           # stops at the minimum, never collapses to 0
    bar = win.ctrl_bar
    for child in bar.findChildren(QPushButton):                   # every control is still fully inside the bar
        if child.isVisible():
            top_left = child.mapTo(bar, QPoint(0, 0))
            assert bar.rect().contains(QRect(top_left, child.size())), child.text()
    assert win.video_view.height() >= VIDEO_MIN_WIDTH * 9 // 16   # the wrapped bar leaves the picture its room

    _drag_handle(app, win, +300)
    side_4 = win.splitter.sizes()[1]
    assert _near(side_4, side_3 - 300)
    assert win.storage.settings.side_panel_width == side_4
    win._quitting = True
    win.close()

    again = MainWindow()                                          # next start: same panel width
    again.show()
    pump(app, 0.5)
    try:
        assert _near(again.splitter.sizes()[1], side_4)
    finally:
        again._quitting = True
        again.close()


def test_flow_layout_wraps_and_pushes_the_tail_of_a_row_to_the_right(app):
    from skytv.flowlayout import FlowLayout

    box = QWidget()
    lay = FlowLayout(box, h_spacing=6, v_spacing=6)
    lay.setContentsMargins(8, 6, 8, 6)
    lay.setMinimumRowWidth(200)
    buttons = []
    for i in range(6):
        if i == 4:
            lay.addStretch()
        b = QPushButton(f"B{i}")
        b.setFixedSize(90, 24)
        lay.addWidget(b)
        buttons.append(b)

    one_row = 6 * 90 + 5 * 6 + 16
    assert lay.sizeHint().width() == one_row
    assert lay.heightForWidth(one_row) == 24 + 12
    assert lay.heightForWidth(one_row - 1) == 2 * 24 + 6 + 12     # one pixel short: second row
    assert lay.minimumSize().width() == 200 + 16
    assert lay.minimumSize().height() == lay.heightForWidth(216)  # tall enough for the narrowest width

    box.resize(one_row + 100, lay.heightForWidth(one_row + 100))
    lay.setGeometry(box.rect())
    assert [b.x() for b in buttons[:4]] == [8, 104, 200, 296]
    assert buttons[5].geometry().right() == box.width() - 8 - 1   # the group after the stretch is right-aligned
    assert buttons[4].x() == buttons[5].x() - 96

    box.resize(216, lay.heightForWidth(216))
    lay.setGeometry(box.rect())
    rects = [b.geometry() for b in buttons]
    assert all(box.rect().contains(r) for r in rects)
    assert not any(a.intersects(b) for i, a in enumerate(rects) for b in rects[i + 1:])
    assert len({r.y() for r in rects}) == 3                       # two buttons per row


@pytest.mark.parametrize("hidden", [0, 3])
def test_flow_layout_skips_hidden_widgets(app, hidden):
    from skytv.flowlayout import FlowLayout

    box = QWidget()
    lay = FlowLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    buttons = [QPushButton(f"B{i}") for i in range(4)]
    for b in buttons:
        b.setFixedSize(80, 20)
        lay.addWidget(b)
    box.show()
    buttons[hidden].hide()
    assert lay.sizeHint().width() == 3 * 80 + 2 * 6
    box.close()
