# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""档位选择：一排分段控件，每段直接写结果。

旧版是 2×2 卡片 + 一段说明文字，用户要先读完才知道「紧凑」是什么。现在每
个档位下面直接写它算出来的结果：``1 段 · 贴尾`` / ``3 段 · 距尾 2 GiB`` /
``不可行``。选档位变成了"选一个可接受的结果"，而不是背概念。
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QHBoxLayout, QSizePolicy, QWidget

from ...contract.models import TIER_LABELS, Tier, TierPlan
from ..format import fmt_bytes
from ..theme import Palette, mix, ui_font

__all__ = ["TierChoice"]

_ORDER = (Tier.AUTO, Tier.SAFE, Tier.BALANCED, Tier.COMPACT, Tier.CLEAR)


class _Chip(QAbstractButton):
    def __init__(self, tier: Tier, palette: Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tier = tier
        self._p = palette
        self._result = ""
        self._tone = "faint"
        self._chosen = False
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(54)
        self.setMinimumWidth(86)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    @property
    def tier(self) -> Tier:
        return self._tier

    def set_auto_mark(self, marked: bool) -> None:
        self._chosen = marked
        self.update()

    def set_result(self, text: str, tone: str) -> None:
        self._result = text
        self._tone = tone
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(104, 54)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        selected = self.isChecked()
        hovered = self.underMouse()

        fill = mix(self._p.panel, self._p.accent, 0.14) if selected else (
            self._p.panel_alt if hovered else self._p.panel
        )
        border = self._p.accent if selected else (self._p.border_strong if hovered else self._p.border)
        painter.setBrush(fill)
        painter.setPen(QPen(QColor(border), 1.0))
        painter.drawRoundedRect(rect, 8, 8)

        painter.setFont(ui_font(9.2, 600 if selected else 400))
        painter.setPen(QColor(self._p.text if selected else self._p.text_dim))
        title = TIER_LABELS[self._tier]
        if self._tier is Tier.AUTO and self._chosen:
            title = "自动 ✓"
        painter.drawText(
            QRectF(0, 8, rect.width(), 18),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
            title,
        )

        painter.setFont(ui_font(7.6))
        tone = {
            "ok": self._p.ok,
            "warn": self._p.warn,
            "dim": self._p.text_dim,
            "faint": self._p.text_faint,
        }.get(self._tone, self._p.text_faint)
        painter.setPen(QColor(tone))
        painter.drawText(
            QRectF(4, 27, rect.width() - 8, 16),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter,
            self._result or "—",
        )
        painter.end()


class TierChoice(QWidget):
    picked = Signal(object)

    def __init__(self, palette: Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._p = palette
        self._chips: dict[Tier, _Chip] = {}
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        for tier in _ORDER:
            chip = _Chip(tier, palette, self)
            chip.clicked.connect(lambda _checked=False, t=tier: self.picked.emit(t))
            layout.addWidget(chip)
            self._chips[tier] = chip
        self.set_attempts({}, None, 0)

    def set_attempts(
        self,
        attempts: dict[Tier, TierPlan],
        chosen: Tier | None,
        cluster_size: int,
        *,
        auto_choice: Tier | None = None,
    ) -> None:
        for tier, chip in self._chips.items():
            chip.set_auto_mark(tier is Tier.AUTO and chosen is Tier.AUTO)
            if tier is Tier.AUTO:
                if auto_choice is not None and auto_choice is not Tier.AUTO:
                    chip.set_result(f"用 {TIER_LABELS[auto_choice]}", "dim")
                else:
                    chip.set_result("按代价自动挑", "faint")
                continue
            plan = attempts.get(tier)
            if plan is None:
                chip.set_result("—", "faint")
            elif not plan.feasible:
                chip.set_result("不可行", "warn")
            else:
                gap = plan.distance_after * max(1, cluster_size)
                where = "贴尾" if plan.distance_after == 0 else f"距尾 {fmt_bytes(gap)}"
                chip.set_result(f"{plan.segments_after} 段 · {where}", "ok")
        self.set_chosen(chosen)

    def set_placeholder(self, text: str) -> None:
        """没有分析结果时的样子：只留一句状态，别让五格都写着"—"。"""
        for tier, chip in self._chips.items():
            chip.set_auto_mark(False)
            chip.set_result(text if tier is Tier.AUTO else "", "faint")
        self.set_chosen(Tier.AUTO)

    def set_chosen(self, tier: Tier | None) -> None:
        for key, chip in self._chips.items():
            chip.setChecked(key == tier)

    def set_enabled_all(self, enabled: bool) -> None:
        for chip in self._chips.values():
            chip.setEnabled(enabled)
