"""
Wrapping layout for the control bar, after Qt's "Flow Layout" example
(examples/widgets/layouts/flowlayout): widgets run left to right and continue on the next row
when the width runs out, so the bar no longer dictates a minimum width for the video pane.

Two additions to the example:
- addStretch() marks the point from which the rest of a row is pushed to the right edge
  (what QHBoxLayout.addStretch() did for the single-row bar);
- setMinimumRowWidth() fixes the narrowest width the layout accepts, and minimumSize() reports
  the height the rows need at that width, so the parent never has to squeeze wrapped rows.
"""
from __future__ import annotations

from typing import List, Optional, Tuple

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QLayout, QLayoutItem, QSizePolicy, QSpacerItem, QWidget


class FlowLayout(QLayout):
    def __init__(self, parent: Optional[QWidget] = None, h_spacing: int = 6, v_spacing: int = 6) -> None:
        super().__init__(parent)
        self._items: List[QLayoutItem] = []
        self._h_spacing = h_spacing
        self._v_spacing = v_spacing
        self._min_row_width = 0

    # --- QLayout interface ---
    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)
        self.invalidate()

    def addStretch(self) -> None:
        self.addItem(QSpacerItem(0, 0, QSizePolicy.Expanding, QSizePolicy.Minimum))

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> Optional[QLayoutItem]:
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> Optional[QLayoutItem]:
        if 0 <= index < len(self._items):
            item = self._items.pop(index)
            self.invalidate()
            return item
        return None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, apply=True)

    def setMinimumRowWidth(self, width: int) -> None:
        self._min_row_width = max(0, int(width))
        self.invalidate()

    def sizeHint(self) -> QSize:
        """Everything on one row."""
        m = self.contentsMargins()
        width = 0
        height = 0
        visible = 0
        for item in self._items:
            if item.spacerItem() is not None or item.isEmpty():
                continue
            hint = self._item_size(item)
            width += hint.width()
            height = max(height, hint.height())
            visible += 1
        width += self._h_spacing * max(0, visible - 1)
        return QSize(width + m.left() + m.right(), height + m.top() + m.bottom())

    def minimumSize(self) -> QSize:
        m = self.contentsMargins()
        widest = 0
        for item in self._items:
            if item.spacerItem() is not None or item.isEmpty():
                continue
            widest = max(widest, self._item_size(item).width())
        width = max(widest, self._min_row_width) + m.left() + m.right()
        return QSize(width, self.heightForWidth(width))

    # --- Layout pass ---
    @staticmethod
    def _item_size(item: QLayoutItem) -> QSize:
        return item.sizeHint().expandedTo(item.minimumSize()).boundedTo(item.maximumSize())

    def _rows(self, width: int) -> List[Tuple[List[Tuple[Optional[QLayoutItem], QSize]], int]]:
        """Greedy line breaking. A row is ([(item or None for the stretch mark, size)], height)."""
        rows: List[Tuple[List[Tuple[Optional[QLayoutItem], QSize]], int]] = []
        row: List[Tuple[Optional[QLayoutItem], QSize]] = []
        used = 0
        height = 0
        count = 0
        for item in self._items:
            if item.spacerItem() is not None:
                row.append((None, QSize(0, 0)))
                continue
            if item.isEmpty():      # hidden widget
                continue
            size = self._item_size(item)
            need = size.width() + (self._h_spacing if count else 0)
            if count and used + need > width:
                rows.append((row, height))
                row, used, height, count = [], 0, 0, 0
                need = size.width()
            row.append((item, size))
            used += need
            height = max(height, size.height())
            count += 1
        if count:
            rows.append((row, height))
        return rows

    def _do_layout(self, rect: QRect, apply: bool) -> int:
        m = self.contentsMargins()
        area = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        y = area.y()
        rows = self._rows(max(0, area.width()))
        for idx, (row, row_height) in enumerate(rows):
            if apply:
                widths = [size.width() for item, size in row if item is not None]
                used = sum(widths) + self._h_spacing * max(0, len(widths) - 1)
                slack = max(0, area.width() - used)
                x = area.x()
                placed = 0
                stretched = False
                for item, size in row:
                    if item is None:
                        if not stretched and placed:   # a stretch at the start of a row pushes nothing
                            x += slack
                            stretched = True
                        continue
                    top = y + (row_height - size.height()) // 2
                    item.setGeometry(QRect(QPoint(x, top), size))
                    x += size.width() + self._h_spacing
                    placed += 1
            y += row_height
            if idx < len(rows) - 1:
                y += self._v_spacing
        return y - rect.y() + m.bottom()
