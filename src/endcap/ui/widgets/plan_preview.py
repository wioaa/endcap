# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""整理前后对比条。

这张图的职责只有一句话：**让「变好」可以被看见**。

上一版把「现在」和「之后」画在同一根轴上（都按整盘映射），结果两条都是
一条细线 —— 段间空隙小到亚像素。这里改成各自归一化到自己的跨度：上面按
文件当前跨度铺开，下面按落点跨度铺开。于是「137 段碎在 860 GiB 里」和
「1 段连续 180 GiB」是两个一眼可辨的形状，不需要读数。
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from ...contract.models import Extent
from ...contract.wire import AnalysisView
from ..format import fmt_bytes
from ..theme import Palette, mix, ui_font

__all__ = ["PlanPreview"]

ROW_H = 20
ROW_GAP = 12
GUTTER = 46
LABEL_W = 176


class PlanPreview(QWidget):
    def __init__(self, palette: Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._p = palette
        self._view: AnalysisView | None = None
        self.setFixedHeight(ROW_H * 2 + ROW_GAP + 6)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_view(self, view: AnalysisView | None) -> None:
        self._view = view
        self.update()

    # -- 绘制 -------------------------------------------------------------

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setFont(ui_font(8.0))
        x0 = GUTTER
        x1 = self.width() - LABEL_W
        if x1 - x0 < 60:
            x1 = x0 + 60
        top = 3.0

        view = self._view
        if view is None:
            painter.setPen(QColor(self._p.text_faint))
            painter.drawText(
                QRectF(0, 0, self.width(), self.height()),
                Qt.AlignmentFlag.AlignCenter,
                "选择文件并分析后，这里显示整理前后的布局对比",
            )
            painter.end()
            return

        file = view.file
        row1 = QRectF(x0, top, x1 - x0, ROW_H)
        self._label(
            painter,
            top,
            "现在",
            f"{file.run_count} 段 · 跨 {fmt_bytes(file.span_clusters * file.cluster_size)}",
        )
        self._draw_runs(
            painter,
            row1,
            [Extent(r.lcn, r.count) for r in file.runs],
            start=file.first_lcn if file.runs else 0,
            span=max(1, file.span_clusters),
            color=self._p.map_file,
            empty_color=mix(self._p.map_used, self._p.panel, 0.35),
        )

        top2 = top + ROW_H + ROW_GAP
        row2 = QRectF(x0, top2, x1 - x0, ROW_H)
        plan = view.plan
        if plan is None or not plan.after_runs:
            self._label(painter, top2, "之后", "—")
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(self._p.border_strong), 1, Qt.PenStyle.DashLine))
            painter.drawRoundedRect(row2, 3, 3)
            painter.setPen(QColor(self._p.text_faint))
            hint = (
                "已经是一段连续空间，不需要再整理"
                if file.run_count <= 1
                else "还没有方案（这一档不可行，或尚未分析）"
            )
            painter.drawText(
                row2.adjusted(8, 0, -6, 0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                hint,
            )
            painter.end()
            return

        after = plan.after_runs
        if plan.distance_after == 0:
            tail = "贴卷尾"
        else:
            tail = f"距尾 {fmt_bytes(plan.distance_after * view.volume.cluster_size)}"
        self._label(painter, top2, "之后", f"{plan.segments_after} 段 · {tail}")
        self._draw_runs(
            painter,
            row2,
            list(after),
            start=min(e.start for e in after),
            span=max(1, max(e.end for e in after) - min(e.start for e in after)),
            color=self._p.map_plan,
            empty_color=mix(self._p.map_used, self._p.panel, 0.35),
        )
        painter.end()

    def _label(self, painter: QPainter, top: float, title: str, sub: str) -> None:
        painter.setPen(QColor(self._p.text_dim))
        painter.drawText(
            QRectF(0, top, GUTTER - 8, ROW_H),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            title,
        )
        painter.setPen(QColor(self._p.text_faint))
        painter.drawText(
            QRectF(self.width() - LABEL_W + 6, top, LABEL_W - 6, ROW_H),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            sub,
        )

    def _draw_runs(
        self,
        painter: QPainter,
        rect: QRectF,
        extents: list[Extent],
        *,
        start: int,
        span: int,
        color: str,
        empty_color: QColor,
    ) -> None:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(empty_color)
        painter.drawRoundedRect(rect, 3, 3)
        if not extents:
            return
        width = rect.width()
        for extent in extents:
            left = rect.left() + width * (extent.start - start) / span
            w = width * extent.length / span
            painter.setBrush(QColor(color))
            painter.drawRect(QRectF(left, rect.top(), max(1.2, w), rect.height()))
