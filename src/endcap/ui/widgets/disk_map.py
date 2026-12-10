# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""整盘簇地图 —— 界面的主角。

为什么这张图值得单独一个控件：碎片整理软件的全部说服力都在"形状"上。
文字说「137 段」用户没有感觉，画出来他才看得见那块文件被撒成什么样、搬家
之后会变成什么样。

两种尺度，缺一不可：

* **整盘**：一块 7 TiB 的盘上，一个 180 GiB 文件只占 2.5%。按整盘画，137 段
  会挤在几个格子里，看起来像"还行"。
* **文件区**：把镜头推到文件自己的跨度上，段与段之间的空隙立刻占了半屏 ——
  这才是"碎片"。

格子数不是固定的：窗口多大就画多少块，每块代表 ``length / 格子数`` 个簇。
所以缩放窗口不会重新扫盘，只是重采样。
"""

from __future__ import annotations

import bisect

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from ...contract.models import Extent
from ..format import fmt_bytes
from ..theme import Palette, mix, ui_font, with_alpha

__all__ = ["DiskMap"]

CELL = 11
GAP = 2
LEGEND_H = 22
PAD = 2


class DiskMap(QWidget):
    hovered = Signal(str)

    def __init__(self, palette: Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._p = palette
        self._mode = "whole"
        self._cluster = 0
        self._total = 0
        self._start = 0
        self._length = 0
        self._occ: tuple[int, ...] = ()
        self._file: tuple[Extent, ...] = ()
        self._plan: tuple[Extent, ...] = ()
        self._blockers: tuple[Extent, ...] = ()
        self._freed: tuple[Extent, ...] = ()
        self._hint = "选择盘符后点「扫描磁盘」"
        self._hover_cell = -1
        self._hover_text = ""
        self._cells: list[tuple[int, int]] = []
        self.setMouseTracking(True)
        self.setMinimumHeight(240)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setFont(ui_font(8.0))

    # -- 数据 -------------------------------------------------------------

    def set_whole(self, *, total_clusters: int, cluster_size: int, occupancy, hint: str = "") -> None:
        self._mode = "whole"
        self._total = total_clusters
        self._cluster = cluster_size
        self._start = 0
        self._length = total_clusters
        self._occ = tuple(occupancy)
        self._hint = hint
        self.update()

    def set_region(self, *, start: int, length: int, occupancy, hint: str = "") -> None:
        self._mode = "region"
        self._start = start
        self._length = max(1, length)
        self._occ = tuple(occupancy)
        self._hint = hint
        self.update()

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def window(self) -> tuple[int, int]:
        return self._start, self._length

    def set_file(self, extents) -> None:
        self._file = _sorted(extents)
        self.update()

    def set_plan(self, extents) -> None:
        self._plan = _sorted(extents)
        self.update()

    def set_blockers(self, extents) -> None:
        self._blockers = _sorted(extents)
        self.update()

    def set_freed(self, extents) -> None:
        self._freed = _sorted(extents)
        self.update()

    def add_freed(self, extent: Extent) -> None:
        self._freed = _sorted([*self._freed, extent])
        self.update()

    def clear_overlays(self) -> None:
        self._file = ()
        self._plan = ()
        self._blockers = ()
        self._freed = ()
        self.update()

    # -- 几何 -------------------------------------------------------------

    def _grid(self) -> tuple[int, int, QRectF]:
        area_h = self.height() - LEGEND_H
        cols = max(6, int((self.width() - PAD * 2 + GAP) // (CELL + GAP)))
        rows = max(3, int((area_h - PAD * 2 + GAP) // (CELL + GAP)))
        used_w = cols * (CELL + GAP) - GAP
        used_h = rows * (CELL + GAP) - GAP
        left = PAD + (self.width() - PAD * 2 - used_w) / 2
        rect = QRectF(left, PAD, used_w, used_h)
        return cols, rows, rect

    def _fill(self, painter: QPainter, rect: QRectF, color: QColor) -> None:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(rect, 2.0, 2.0)

    # -- 绘制 -------------------------------------------------------------

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cols, rows, grid = self._grid()

        if not self._occ or self._length <= 0:
            self._paint_empty(painter)
            self._paint_legend(painter)
            painter.end()
            return

        cells = cols * rows
        step = self._length / cells
        self._cells = [(int(self._start + i * step), int(self._start + (i + 1) * step)) for i in range(cells)]
        sampler = _Resampler(self._occ, cells)

        file_spans = _Spans(self._file)
        plan_spans = _Spans(self._plan)
        blocker_spans = _Spans(self._blockers)
        freed_spans = _Spans(self._freed)

        for index, (lo, hi) in enumerate(self._cells):
            row, col = divmod(index, cols)
            x = grid.left() + col * (CELL + GAP)
            y = grid.top() + row * (CELL + GAP)
            box = QRectF(x, y, CELL, CELL)
            used = sampler.at(index) / 1000.0
            in_file = file_spans.hits(lo, hi)
            # 顺序有讲究：落点区里可能正躺着挡路文件，先画挡路、再画落点，
            # 否则"要先挪走这两块"会被整片绿色盖住，用户只看到一句文字。
            if in_file:
                color = QColor(self._p.map_file)
            elif blocker_spans.hits(lo, hi):
                color = QColor(self._p.map_blocker)
            elif plan_spans.hits(lo, hi):
                color = QColor(self._p.map_plan)
            elif freed_spans.hits(lo, hi):
                color = QColor(self._p.map_freed)
            else:
                color = mix(self._p.map_free, self._p.map_used, min(1.0, 0.15 + used * 0.95))
            self._fill(painter, box, color)

            # 目标文件的格子加一道亮边：整盘视图里它只有几格，不加边看不见。
            if in_file:
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(with_alpha("#FFFFFF", 110), 1.0))
                painter.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), 2.0, 2.0)

        if 0 <= self._hover_cell < len(self._cells):
            row, col = divmod(self._hover_cell, cols)
            x = grid.left() + col * (CELL + GAP)
            y = grid.top() + row * (CELL + GAP)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(self._p.text), 1.0))
            painter.drawRoundedRect(QRectF(x - 0.5, y - 0.5, CELL + 1, CELL + 1), 2.5, 2.5)

        self._paint_legend(painter)
        painter.end()

    def _paint_empty(self, painter: QPainter) -> None:
        area = QRectF(0, 0, self.width(), self.height() - LEGEND_H)
        painter.setPen(QPen(with_alpha(self._p.border, 160), 1, Qt.PenStyle.DashLine))
        painter.setBrush(QColor(self._p.track))
        painter.drawRoundedRect(area.adjusted(2, 2, -2, -2), 8, 8)
        painter.setFont(ui_font(9.5))
        painter.setPen(QColor(self._p.text_faint))
        painter.drawText(area, Qt.AlignmentFlag.AlignCenter, self._hint)

    def _paint_legend(self, painter: QPainter) -> None:
        y = self.height() - LEGEND_H + 3
        items = [
            ("已用", self._p.map_used),
            ("空闲", self._p.map_free),
        ]
        if self._file:
            items.append(("目标文件", self._p.map_file))
        if self._plan:
            items.append(("计划落点", self._p.map_plan))
        if self._blockers:
            items.append(("挡路文件", self._p.map_blocker))
        if self._freed:
            items.append(("已腾空", self._p.map_freed))
        x = 2.0
        painter.setFont(ui_font(8.0))
        for label, color in items:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(color))
            painter.drawRoundedRect(QRectF(x, y + 4, 9, 9), 2, 2)
            x += 13
            painter.setPen(QColor(self._p.text_faint))
            width = painter.fontMetrics().horizontalAdvance(label)
            painter.drawText(QRectF(x, y, width + 4, 17), Qt.AlignmentFlag.AlignVCenter, label)
            x += width + 14
        # 右侧：默认显示尺度，鼠标在图上时换成那一格的读数。
        painter.setPen(QColor(self._p.text_dim if self._hover_text else self._p.text_faint))
        painter.drawText(
            QRectF(0, y, self.width() - 4, 17),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            self._hover_text or f"{self._mode_label()} · 1 格 ≈ {self._cell_bytes()}",
        )

    def _mode_label(self) -> str:
        return "文件所在区域" if self._mode == "region" else "整盘"

    def _cell_bytes(self) -> str:
        if not self._cells:
            return "—"
        lo, hi = self._cells[0]
        return fmt_bytes(max(1, (hi - lo)) * max(1, self._cluster))

    # -- 交互 -------------------------------------------------------------

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        cols, _rows, grid = self._grid()
        pos = event.position()
        cell = -1
        if grid.contains(pos):
            col = int((pos.x() - grid.left()) // (CELL + GAP))
            row = int((pos.y() - grid.top()) // (CELL + GAP))
            if 0 <= col < cols:
                cell = row * cols + col
        text = self._describe(cell) if cell >= 0 else ""
        if cell != self._hover_cell or text != self._hover_text:
            self._hover_cell = cell
            self._hover_text = text
            self.update()
            self.hovered.emit(text)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover_cell = -1
        self._hover_text = ""
        self.hovered.emit("")
        self.update()

    def _describe(self, index: int) -> str:
        if not (0 <= index < len(self._cells)):
            return ""
        lo, hi = self._cells[index]
        used = _Resampler(self._occ, len(self._cells)).at(index) / 1000.0
        parts = [f"LCN {lo:,} – {hi:,}", f"已用 {used * 100:.0f}%"]
        for spans, label in (
            (self._file, "目标文件"),
            (self._plan, "计划落点"),
            (self._blockers, "挡路文件"),
            (self._freed, "刚腾空"),
        ):
            if _Spans(spans).hits(lo, hi):
                parts.append(label)
        return " · ".join(parts)


class _Resampler:
    """把 N 个采样桶映射到 M 个格子。M 可能比 N 大，也可能小。"""

    __slots__ = ("_values", "_step")

    def __init__(self, values: tuple[int, ...], cells: int) -> None:
        self._values = values
        self._step = len(values) / max(1, cells)

    def at(self, index: int) -> int:
        values = self._values
        if not values:
            return 0
        lo = int(index * self._step)
        hi = int((index + 1) * self._step)
        if hi <= lo:
            hi = lo + 1
        lo = min(lo, len(values) - 1)
        hi = min(max(hi, lo + 1), len(values))
        total = 0
        for i in range(lo, hi):
            total += values[i]
        return total // (hi - lo)


def _sorted(extents) -> tuple[Extent, ...]:
    return tuple(sorted((e for e in extents if e.length > 0), key=lambda e: e.start))


class _Spans:
    """已排序区间的命中查询。

    文件段、落点、挡路区间都是**互不重叠**的，所以一个格子最多只可能命中
    两个候选：起点落在格子里的那个，和它前面那个（可能是个长段）。二分到
    候选后只查 3 个，1200 个格子也就 3000 多次比较。
    """

    __slots__ = ("_items", "_starts")

    def __init__(self, spans: tuple[Extent, ...]) -> None:
        self._items = spans
        self._starts = [e.start for e in spans]

    def hits(self, lo: int, hi: int) -> bool:
        if not self._items:
            return False
        index = bisect.bisect_right(self._starts, hi - 1) - 1
        for j in range(index, max(-1, index - 3), -1):
            if j < 0:
                break
            span = self._items[j]
            if span.end > lo and span.start < hi:
                return True
        return False
