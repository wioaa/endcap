"""碎片与落点图。

信息分五层，每一层只回答一个问题：

1. **整卷** —— 这块盘满到什么程度，尾部窗口在哪（占用采样 + 虚线框）；
2. **文件位置** —— 这个文件散在盘的哪些位置（同一根 LBA 轴）；
3. **文件跨度** —— 只在这个文件自己的 LCN 跨度内放大，空隙变成可见宽度；
4. **落点** —— 计划搬到卷的哪儿，几段，离卷尾多远；
5. **最大段** —— 长度的对数分布，看"一段独大 + 一堆碎块"的形态。

第 3 层是这套图里唯一的"放大镜"。整卷轴上 1 像素等于 2 GiB 多，137 段的
空隙全被压成亚像素；按文件跨度映射后，空隙立刻占掉大半个宽度 —— 碎片
到底有多碎，这一条比任何百分比都直观。

所有几何都按**簇**换算成像素。悬停任意一段能看它的 LCN 区间与长度。
"""

from __future__ import annotations

from PySide6.QtCore import QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from ...contract.models import FileRun, Tier, TierPlan
from ...core.analyzer import Analysis
from ..format import fmt_bytes, fmt_count, fmt_percent
from ..theme import DARK, Palette, mix, mono_font, ui_font, with_alpha

__all__ = ["FragChart"]

GUTTER = 104
PAD_RIGHT = 18
HEADER_H = 30


class FragChart(QWidget):
    def __init__(self, palette: Palette = DARK, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._p = palette
        self._analysis: Analysis | None = None
        self._attempt: TierPlan | None = None
        self._final_runs: tuple[FileRun, ...] | None = None
        self._regions: list[tuple[QRect, str]] = []
        self._hover_text = ""
        self.setFixedHeight(384)
        self.setMinimumWidth(680)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)
        self._f_title = ui_font(9.5, 600)
        self._f_label = ui_font(8.5)
        self._f_small = ui_font(8.0)
        self._f_mono = mono_font(8.5)

    # -- 数据 -------------------------------------------------------------

    def set_analysis(self, analysis: Analysis | None) -> None:
        self._analysis = analysis
        self._final_runs = None
        if analysis is None or analysis.chosen_tier is Tier.AUTO:
            self._attempt = None
        else:
            self._attempt = analysis.attempts.get(analysis.chosen_tier)
        self.update()

    def set_attempt(self, attempt: TierPlan | None) -> None:
        self._attempt = attempt
        self._final_runs = None
        self.update()

    def set_final(self, runs: tuple[FileRun, ...] | None) -> None:
        self._final_runs = runs
        self.update()

    # -- 几何 -------------------------------------------------------------

    def _plot(self) -> tuple[int, int]:
        return GUTTER, max(GUTTER + 40, self.width() - PAD_RIGHT)

    def _x(self, lcn: int) -> float:
        x0, x1 = self._plot()
        total = max(1, self._analysis.volume.total_clusters if self._analysis else 1)
        return x0 + (x1 - x0) * (lcn / total)

    def _band(self, top: int, height: int) -> QRect:
        x0, x1 = self._plot()
        return QRect(x0, top, x1 - x0, height)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(900, 384)

    # -- 绘制 -------------------------------------------------------------

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self._regions = []
        if self._analysis is None:
            self._draw_empty(p)
            p.end()
            return

        a = self._analysis
        self._draw_header(p, a)

        vol = self._band(HEADER_H, 48)
        self._draw_volume(p, vol, a)
        self._gutter(p, vol.top() + 5, "整卷", fmt_bytes(a.volume.total_bytes))

        axis_top = vol.bottom() + 4
        self._draw_axis(p, QRect(self._plot()[0], axis_top, self._plot()[1] - self._plot()[0], 16), a)

        file_top = axis_top + 20
        self._draw_label_row(
            p,
            file_top,
            "文件位置",
            f"{fmt_count(a.file.run_count)} 段 · 间隙 {fmt_bytes(a.file.gap_clusters * a.volume.cluster_size)}"
            f" · 碎片率 {fmt_percent(a.file.frag_ratio)}",
        )
        file_band = self._band(file_top + 18, 30)
        self._draw_file_band(p, file_band, a)
        self._gutter(p, file_band.top() + 7, "文件", "现在")

        span_top = file_band.bottom() + 6
        self._draw_label_row(
            p,
            span_top,
            "文件跨度（含空隙）",
            f"跨 {fmt_bytes(a.file.span_clusters * a.volume.cluster_size)}"
            f" · 空 {fmt_bytes(a.file.gap_clusters * a.volume.cluster_size)}"
            f" · 最大段 {fmt_bytes(a.file.largest_run * a.volume.cluster_size)}",
        )
        span_band = self._band(span_top + 16, 26)
        self._draw_span(p, span_band, a)
        self._gutter(p, span_band.top() + 5, "跨度", "")

        plan_top = span_band.bottom() + 6
        attempt = self._attempt
        if attempt is not None and attempt.feasible:
            right = (
                f"{attempt.segments_after} 段 · 距卷尾 {fmt_bytes(attempt.distance_after * a.volume.cluster_size)}"
                if attempt.distance_after
                else f"{attempt.segments_after} 段 · 贴尾"
            )
        elif attempt is not None:
            right = "该档位不可行"
        else:
            right = ""
        self._draw_label_row(p, plan_top, "计划落点", right)
        plan_band = self._band(plan_top + 18, 30)
        self._draw_plan_band(p, plan_band, a)
        self._gutter(p, plan_band.top() + 7, "落点", "")

        ladder_top = plan_band.bottom() + 4
        self._draw_ladder(p, ladder_top, a)

        p.setFont(self._f_small)
        p.setPen(QColor(self._p.text_faint))
        p.drawText(
            QRect(GUTTER, self.height() - 18, self.width() - GUTTER - PAD_RIGHT, 14),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            "蓝 = 这个文件　绿 = 计划落点　黄框 = 尾部窗口　悬停任意一段看明细",
        )
        p.end()

    # -- 各区块 -----------------------------------------------------------

    def _draw_header(self, p: QPainter, a: Analysis) -> None:
        p.setFont(self._f_title)
        p.setPen(QColor(self._p.text))
        title = "碎片与落点"
        p.drawText(QRect(0, 0, 220, HEADER_H - 8), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)
        tw = QFontMetrics(self._f_title).horizontalAdvance(title)
        p.setFont(self._f_small)
        p.setPen(QColor(self._p.text_faint))
        p.drawText(
            QRect(tw + 10, 0, 280, HEADER_H - 8),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            f"{fmt_bytes(a.volume.total_bytes)} · {fmt_bytes(a.volume.cluster_size, digits=0)} 簇",
        )

        legend = [
            ("已用", self._p.used),
            ("空闲", self._p.free),
            ("目标文件", self._p.accent),
            ("计划", self._p.ok),
            ("尾部窗口", self._p.warn),
        ]
        fm = QFontMetrics(self._f_small)
        x = self.width() - PAD_RIGHT
        p.setFont(self._f_small)
        for text, color in reversed(legend):
            w = 9 + 4 + fm.horizontalAdvance(text)
            x -= w + 14
            if x < 340:
                break
            box = QRect(x, HEADER_H - 21, 8, 8)
            p.setPen(QPen(QColor(self._p.border_strong), 1))
            p.setBrush(QColor(color))
            p.drawRoundedRect(box, 2, 2)
            p.setPen(QColor(self._p.text_dim))
            p.drawText(
                QRect(x + 13, HEADER_H - 26, w, 16),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                text,
            )

    def _draw_volume(self, p: QPainter, rect: QRect, a: Analysis) -> None:
        path = QPainterPath()
        path.addRoundedRect(QRectF(rect), 5, 5)
        p.save()
        p.setClipPath(path)
        p.fillRect(rect, QColor(self._p.free))

        buckets = a.occupancy
        if buckets:
            step = rect.width() / len(buckets)
            for i, used in enumerate(buckets):
                if used <= 0.015:
                    continue
                color = mix(self._p.free, self._p.used, 0.25 + 0.75 * used)
                x = rect.left() + i * step
                p.fillRect(QRectF(x, rect.top(), max(1.0, step + 0.4), rect.height()), color)

        p.setPen(QPen(with_alpha(self._p.grid, 200), 1))
        for frac in (0.25, 0.5, 0.75):
            x = self._x(int(a.volume.total_clusters * frac))
            p.drawLine(int(x), rect.top(), int(x), rect.bottom())

        attempt = self._attempt
        if attempt is not None and attempt.window is not None:
            x0 = self._x(attempt.window.start)
            x1 = self._x(attempt.window.end)
            p.fillRect(
                QRectF(x0, rect.top(), max(1.0, x1 - x0), rect.height()),
                with_alpha(self._p.warn, 20),
            )
            p.setPen(QPen(with_alpha(self._p.warn, 150), 1, Qt.PenStyle.DashLine))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(QRectF(x0 + 0.5, rect.top() + 0.5, max(1.0, x1 - x0 - 1), rect.height() - 1))

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self._p.accent))
        for run in a.file.runs:
            x0, x1 = self._x(run.lcn), self._x(run.lcn + run.count)
            p.drawRect(QRectF(x0, rect.top() + 4, max(1.0, x1 - x0), 3))
        if self._final_runs:
            p.setBrush(QColor(self._p.ok))
            for run in self._final_runs:
                x0, x1 = self._x(run.lcn), self._x(run.lcn + run.count)
                p.drawRect(QRectF(x0, rect.bottom() - 7, max(1.0, x1 - x0), 3))
        elif attempt is not None and attempt.feasible:
            p.setBrush(QColor(self._p.ok))
            for ext in attempt.after_runs:
                x0, x1 = self._x(ext.start), self._x(ext.end)
                p.drawRect(QRectF(x0, rect.bottom() - 7, max(1.0, x1 - x0), 3))
        p.restore()

        if buckets:
            step = rect.width() / len(buckets)
            for i in range(0, len(buckets), 2):
                x = rect.left() + i * step
                lba = int(a.volume.total_clusters * (i / len(buckets)))
                self._regions.append(
                    (
                        QRect(int(x), rect.top(), max(1, int(step * 2)), rect.height()),
                        f"LBA {fmt_bytes(lba * a.volume.cluster_size)}\n已用 {fmt_percent(buckets[i])}",
                    )
                )

    def _draw_axis(self, p: QPainter, rect: QRect, a: Analysis) -> None:
        p.setFont(self._f_small)
        fm = QFontMetrics(self._f_small)
        for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
            x = self._x(int(a.volume.total_clusters * frac))
            p.setPen(QPen(with_alpha(self._p.border_strong, 200), 1))
            p.drawLine(int(x), rect.top(), int(x), rect.top() + 3)
            label = "0" if frac == 0 else fmt_bytes(a.volume.total_bytes * frac, digits=1)
            w = fm.horizontalAdvance(label)
            tx = int(x) - w // 2
            if frac == 0:
                tx = int(x)
            elif frac == 1.0:
                tx = int(x) - w
            p.setPen(QColor(self._p.text_faint))
            p.drawText(
                QRect(tx, rect.top() + 3, w + 2, 13),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                label,
            )

    def _draw_label_row(self, p: QPainter, top: int, left: str, right: str) -> None:
        p.setFont(self._f_label)
        p.setPen(QColor(self._p.text_dim))
        p.drawText(QRect(GUTTER, top, 240, 16), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, left)
        if right:
            p.setFont(self._f_small)
            p.setPen(QColor(self._p.text_faint))
            p.drawText(
                QRect(GUTTER, top, self.width() - GUTTER - PAD_RIGHT, 16),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                right,
            )

    def _draw_file_band(self, p: QPainter, rect: QRect, a: Analysis) -> None:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self._p.track))
        p.drawRoundedRect(rect, 4, 4)
        for index, run in enumerate(a.file.runs):
            x0, x1 = self._x(run.lcn), self._x(run.lcn + run.count)
            w = max(1.4, x1 - x0)
            color = mix(self._p.accent, "#8FB6FF", 0.25 if run.count == a.file.largest_run else 0.0)
            p.setBrush(color)
            p.drawRect(QRectF(x0, rect.top() + 4, w, rect.height() - 8))
            self._regions.append(
                (
                    QRect(int(x0), rect.top(), max(3, int(w)), rect.height()),
                    f"第 {index + 1} 段 · 共 {fmt_count(a.file.run_count)} 段\n"
                    f"{fmt_bytes(run.count * a.volume.cluster_size)}\n"
                    f"LCN {fmt_bytes(run.lcn * a.volume.cluster_size)} – "
                    f"{fmt_bytes((run.lcn + run.count) * a.volume.cluster_size)}",
                )
            )

    def _draw_span(self, p: QPainter, rect: QRect, a: Analysis) -> None:
        """把文件自己的跨度铺满整条，空隙就藏不住了。"""
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self._p.track))
        p.drawRoundedRect(rect, 3, 3)
        span_start = max(0, a.file.first_lcn)
        span = max(1, a.file.span_clusters)
        width = rect.width()
        inner_top = rect.top() + 3
        inner_h = rect.height() - 6

        p.setBrush(QColor("#2A1C21"))
        p.drawRect(QRectF(rect.left() + 0.5, inner_top, width - 1, inner_h))

        prev_end: int | None = None
        for index, run in enumerate(a.file.runs):
            x0 = rect.left() + width * (run.lcn - span_start) / span
            w = max(1.2, width * run.count / span)
            if prev_end is not None and run.lcn > prev_end:
                p.setPen(QPen(with_alpha(self._p.warn, 70), 1))
                p.drawLine(int(x0), inner_top, int(x0), inner_top + inner_h)
            color = mix(self._p.accent, "#9CC0FF", min(0.55, run.count / max(1, a.file.largest_run) * 0.6))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawRect(QRectF(x0, inner_top, w, inner_h))
            prev_end = run.lcn + run.count
            self._regions.append(
                (
                    QRect(int(x0), rect.top(), max(3, int(w)), rect.height()),
                    f"第 {index + 1} 段 · {fmt_bytes(run.count * a.volume.cluster_size)}\n"
                    f"LCN {fmt_bytes(run.lcn * a.volume.cluster_size)}",
                )
            )

    def _draw_plan_band(self, p: QPainter, rect: QRect, a: Analysis) -> None:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self._p.track))
        p.drawRoundedRect(rect, 4, 4)
        attempt = self._attempt
        if attempt is None:
            p.setPen(QColor(self._p.text_faint))
            p.setFont(self._f_small)
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, "没有可用方案")
            return
        if not attempt.feasible:
            p.setPen(QColor(self._p.warn))
            p.setFont(self._f_small)
            p.drawText(
                rect.adjusted(10, 0, -10, 0),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                attempt.reason,
            )
            return

        if a.file.runs:
            p.setPen(QPen(with_alpha(self._p.ok, 90), 1, Qt.PenStyle.DotLine))
            y = rect.center().y()
            p.drawLine(int(self._x(a.file.last_lcn)), y, int(self._x(attempt.target_lcn)), y)

        p.setPen(Qt.PenStyle.NoPen)
        for index, ext in enumerate(attempt.after_runs):
            x0, x1 = self._x(ext.start), self._x(ext.end)
            w = max(2.0, x1 - x0)
            p.setBrush(QColor(self._p.ok))
            p.drawRoundedRect(QRectF(x0, rect.top() + 4, w, rect.height() - 8), 2, 2)
            if w > 84:
                p.setFont(self._f_small)
                p.setPen(QColor("#062018"))
                p.drawText(
                    QRectF(x0 + 6, rect.top() + 4, w - 10, rect.height() - 8),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    f"{index + 1} · {fmt_bytes(ext.length * a.volume.cluster_size)}",
                )
                p.setPen(Qt.PenStyle.NoPen)
            self._regions.append(
                (
                    QRect(int(x0), rect.top(), max(4, int(w)), rect.height()),
                    f"落点第 {index + 1} 段\n{fmt_bytes(ext.length * a.volume.cluster_size)}\n"
                    f"LCN {fmt_bytes(ext.start * a.volume.cluster_size)} – "
                    f"{fmt_bytes(ext.end * a.volume.cluster_size)}",
                )
            )

    def _draw_ladder(self, p: QPainter, top: int, a: Analysis) -> None:
        self._draw_label_row(p, top, "最大的几段", "长度按线性缩放" if a.file.run_count > 1 else "")
        rows = sorted(a.file.runs, key=lambda r: -r.count)[:5]
        if not rows:
            return
        max_len = max(1, rows[0].count)
        row_h = 15
        x0, x1 = self._plot()
        bar_w = (x1 - x0) * 0.58
        for index, run in enumerate(rows):
            y = top + 18 + index * row_h
            p.setFont(self._f_mono)
            p.setPen(QColor(self._p.text_dim))
            p.drawText(
                QRect(0, y, GUTTER - 10, row_h),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                fmt_bytes(run.count * a.volume.cluster_size),
            )
            # 线性而不是对数：对数会把 3.8 GiB 的段画成 66 GiB 的 80%，
            # 看上去"差不多大"。这里的重点是"一段独大"，线性才说得清。
            ratio = run.count / max_len if max_len else 1.0
            w = max(4.0, bar_w * ratio)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(with_alpha(self._p.accent, 120 + index * 22))
            p.drawRoundedRect(QRectF(x0, y + 4, w, row_h - 8), 2, 2)
            p.setFont(self._f_small)
            p.setPen(QColor(self._p.text_faint))
            p.drawText(
                QRectF(x0 + w + 8, y, 220, row_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                f"第 {index + 1} 大 · 占 {fmt_percent(run.count / max(1, a.file.allocated_clusters), digits=0)}",
            )
            self._regions.append(
                (
                    QRect(int(x0), y, max(4, int(w)), row_h),
                    f"{fmt_bytes(run.count * a.volume.cluster_size)} · "
                    f"占文件 {fmt_percent(run.count / max(1, a.file.allocated_clusters))}\n"
                    f"LCN {fmt_bytes(run.lcn * a.volume.cluster_size)}",
                )
            )

    def _gutter(self, p: QPainter, top: int, title: str, sub: str) -> None:
        p.setFont(self._f_label)
        p.setPen(QColor(self._p.text_faint))
        p.drawText(QRect(0, top, GUTTER - 12, 14), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, title)
        if sub:
            p.setFont(self._f_small)
            p.setPen(QColor(self._p.text_faint))
            p.drawText(
                QRect(0, top + 14, GUTTER - 12, 13),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                sub,
            )

    def _draw_empty(self, p: QPainter) -> None:
        rect = self.rect().adjusted(2, 2, -2, -2)
        p.setPen(QPen(with_alpha(self._p.border_strong, 160), 1, Qt.PenStyle.DashLine))
        p.setBrush(with_alpha(self._p.panel_alt, 120))
        p.drawRoundedRect(rect, 10, 10)
        p.setFont(ui_font(11.0, 600))
        p.setPen(QColor(self._p.text_dim))
        p.drawText(
            rect.adjusted(0, -18, 0, -18),
            Qt.AlignmentFlag.AlignCenter,
            "选一个文件，看它在这块盘上碎成什么样",
        )
        p.setFont(self._f_small)
        p.setPen(QColor(self._p.text_faint))
        p.drawText(
            rect.adjusted(0, 18, 0, 18),
            Qt.AlignmentFlag.AlignCenter,
            "分析只读：读文件簇映射 + 读卷位图，不写任何数据",
        )

    # -- 悬停 -------------------------------------------------------------

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        text = ""
        for rect, tip in self._regions:
            if rect.contains(pos):
                text = tip
                break
        if text != self._hover_text:
            self._hover_text = text
            if text:
                QToolTip.showText(event.globalPosition().toPoint(), text, self)
            else:
                QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover_text = ""
        QToolTip.hideText()
        super().leaveEvent(event)
