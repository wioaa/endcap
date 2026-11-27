"""档位选择：四张卡 + 一个「自动」开关。

每张卡都必须回答"要付什么代价"，而不是只写一个力度词。所以卡片上是
「只搬这个文件 / 落点最靠尾 / 最多 4 段 / 会动别的文件」，可行性也直接
标在卡上 —— 让用户点之前就知道哪个会失败。
"""

from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QCheckBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ...contract.models import TIER_BLURBS, TIER_LABELS, Tier, TierPlan
from ..format import fmt_bytes
from ..theme import DARK, Palette, mix, mono_font, ui_font
from .cards import ToggleSwitch

__all__ = ["TierCard", "TierPanel"]

_ORDER = (Tier.SAFE, Tier.BALANCED, Tier.COMPACT, Tier.CLEAR)


class TierCard(QAbstractButton):
    def __init__(self, tier: Tier, palette: Palette = DARK, parent=None) -> None:
        super().__init__(parent)
        self._tier = tier
        self._p = palette
        self._plan: TierPlan | None = None
        self._recommended = False
        self._cluster = 0
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(84)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    @property
    def tier(self) -> Tier:
        return self._tier

    def set_plan(self, plan: TierPlan | None, recommended: bool, cluster_size: int = 0) -> None:
        self._plan = plan
        self._recommended = recommended
        self._cluster = cluster_size
        state = "无数据"
        if plan is not None:
            state = "可行" if plan.feasible else "不可行"
        self.setToolTip(
            f"{TIER_LABELS[self._tier]} · {state}\n{TIER_BLURBS[self._tier]}"
            + (f"\n{plan.reason}" if plan is not None and not plan.feasible else "")
        )
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(160, 84)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect().adjusted(0, 0, -1, -1)
        checked = self.isChecked()
        feasible = self._plan is None or self._plan.feasible
        bg = mix(self._p.panel_alt, self._p.accent, 0.12) if checked else self._p.panel_alt
        border = self._p.accent if checked else self._p.border
        p.setPen(QPen(QColor(border), 1))
        p.setBrush(bg)
        p.drawRoundedRect(rect, 9, 9)

        p.setFont(mono_font(7.5))
        p.setPen(QColor(self._p.text_faint))
        p.drawText(
            QRect(rect.right() - 30, rect.top() + 8, 24, 12),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            f"{_ORDER.index(self._tier) + 1:02d}",
        )

        p.setFont(ui_font(10.0, 600))
        p.setPen(QColor(self._p.text if feasible else self._p.text_faint))
        p.drawText(
            QRect(rect.left() + 12, rect.top() + 7, rect.width() - 48, 17),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            TIER_LABELS[self._tier],
        )

        p.setFont(ui_font(7.8))
        p.setPen(QColor(self._p.text_dim if feasible else self._p.text_faint))
        p.drawText(
            QRect(rect.left() + 12, rect.top() + 27, rect.width() - 22, 34),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap,
            TIER_BLURBS[self._tier],
        )

        # 底部一行：左边是这个档位算出来的结果，右边是「推荐」。
        status = ""
        tone = self._p.text_faint
        if self._plan is not None:
            if self._plan.feasible:
                if self._plan.distance_after == 0:
                    status = f"{self._plan.segments_after} 段 · 贴尾"
                else:
                    gap = self._plan.distance_after * self._cluster
                    status = f"{self._plan.segments_after} 段 · 距尾 {fmt_bytes(gap)}"
                tone = self._p.ok if self._plan.segments_after == 1 else self._p.text_dim
            else:
                status = "不满足本档条件"
                tone = self._p.warn
        p.setFont(ui_font(7.4))
        p.setPen(QColor(tone))
        p.drawText(
            QRect(rect.left() + 12, rect.bottom() - 19, rect.width() - 62, 13),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            status,
        )
        if self._recommended:
            chip = QRect(rect.right() - 46, rect.bottom() - 20, 34, 14)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(self._p.ok))
            p.drawRoundedRect(chip, 3, 3)
            p.setFont(ui_font(7.0, 700))
            p.setPen(QColor("#04180F"))
            p.drawText(chip, Qt.AlignmentFlag.AlignCenter, "推荐")
        p.end()


class TierPanel(QWidget):
    tierPicked = Signal(object)
    autoChanged = Signal(bool)
    paramsChanged = Signal()

    def __init__(self, palette: Palette = DARK, parent=None) -> None:
        super().__init__(parent)
        self._p = palette
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        head = QWidget()
        head_layout = QVBoxLayout(head)
        head_layout.setContentsMargins(0, 0, 0, 0)
        head_layout.setSpacing(2)
        self.auto_check = ToggleSwitch("自动选择档位", palette)
        self.auto_check.setChecked(True)
        self.auto_check.toggled.connect(self._on_auto)
        head_layout.addWidget(self.auto_check)
        layout.addWidget(head)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(6)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._cards: dict[Tier, TierCard] = {}
        for index, tier in enumerate(_ORDER):
            card = TierCard(tier, palette)
            self._cards[tier] = card
            self._group.addButton(card)
            grid.addWidget(card, index // 2, index % 2)
        self._group.buttonClicked.connect(self._on_card)
        layout.addLayout(grid)

        params = QHBoxLayout()
        params.setContentsMargins(0, 2, 0, 0)
        params.setSpacing(6)
        label = QLabel("最多分段")
        label.setObjectName("Hint")
        self.segments = QSpinBox()
        self.segments.setRange(2, 8)
        self.segments.setValue(4)
        self.segments.setFixedWidth(58)
        self.segments.setSuffix(" 段")
        self.segments.valueChanged.connect(lambda _v: self.paramsChanged.emit())
        params.addWidget(label)
        params.addWidget(self.segments)
        params.addStretch(1)
        # 说明放在开关的 tooltip 里；这一行只放参数，避免窄栏里被截成
        # "自动：按代价从小到"。self.hint 保留给状态文案，但不进布局。
        self.hint = QLabel("")
        self.hint.setObjectName("Hint")
        self.hint.hide()
        layout.addLayout(params)

    # -- 状态 -------------------------------------------------------------

    def set_attempts(
        self, attempts: dict[Tier, TierPlan], chosen: Tier | None, cluster_size: int = 0
    ) -> None:
        for tier, card in self._cards.items():
            card.set_plan(attempts.get(tier), tier == chosen, cluster_size)

    def set_selected(self, tier: Tier, auto: bool) -> None:
        self.auto_check.blockSignals(True)
        self.auto_check.setChecked(auto)
        self.auto_check.blockSignals(False)
        for t, card in self._cards.items():
            card.setChecked(t == tier and not auto)
            card.setEnabled(True)
        if auto:
            self.hint.setText("自动：按代价从小到大")
        else:
            self.hint.setText(f"已指定「{TIER_LABELS[tier]}」")

    def clear(self) -> None:
        for card in self._cards.values():
            card.set_plan(None, False)
            card.setChecked(False)

    @property
    def auto(self) -> bool:
        return self.auto_check.isChecked()

    def _on_auto(self, checked: bool) -> None:
        self.autoChanged.emit(checked)

    def _on_card(self, button) -> None:
        if not isinstance(button, TierCard):
            return
        if self.auto_check.isChecked():
            self.auto_check.blockSignals(True)
            self.auto_check.setChecked(False)
            self.auto_check.blockSignals(False)
            self.autoChanged.emit(False)
        self.tierPicked.emit(button.tier)
