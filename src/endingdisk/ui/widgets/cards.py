"""卡片与指标块。"""

from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QFrame, QLabel, QSizePolicy, QVBoxLayout, QWidget

from ..theme import DARK, Palette, mono_font, ui_font

__all__ = ["Card", "MetricTile", "Pill", "ToggleSwitch"]


class Card(QFrame):
    """带标题的容器。标题用 ``CardTitle`` 样式，正文由调用方塞进 ``body``。"""

    def __init__(self, title: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(10)
        self.title_label = QLabel(title.upper())
        self.title_label.setObjectName("CardTitle")
        self.title_label.setVisible(bool(title))
        outer.addWidget(self.title_label)
        self.body = QVBoxLayout()
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(8)
        outer.addLayout(self.body, 1)


class MetricTile(QWidget):
    """一个数字块：小标签 + 大数字 + 一行补充。

    自绘而不是拼 QLabel：数字要用等宽字体对齐，且要在窄宽度下自动缩字号。
    用三个 QLabel 拼，缩放时必然有一个先换行。
    """

    def __init__(
        self,
        label: str = "",
        value: str = "—",
        sub: str = "",
        *,
        accent: str | None = None,
        palette: Palette = DARK,
    ) -> None:
        super().__init__()
        self._p = palette
        self._label = label
        self._value = value
        self._sub = sub
        self._accent = accent
        self.setMinimumHeight(72)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setToolTip("")

    def set_values(self, *, label: str | None = None, value: str | None = None,
                   sub: str | None = None, accent: str | None = None,
                   tooltip: str | None = None) -> None:
        if label is not None:
            self._label = label
        if value is not None:
            self._value = value
        if sub is not None:
            self._sub = sub
        if accent is not None:
            self._accent = accent
        if tooltip is not None:
            self.setToolTip(tooltip)
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(150, 78)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect().adjusted(0, 0, -1, -1)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self._p.panel_alt))
        p.drawRoundedRect(rect, 9, 9)

        p.setFont(ui_font(8.5))
        p.setPen(QColor(self._p.text_faint))
        p.drawText(
            QRect(12, 9, rect.width() - 24, 14),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self._label,
        )

        value_font = mono_font(15.0)
        value_font.setWeight(QFont.Weight.DemiBold)
        p.setFont(value_font)
        p.setPen(QColor(self._accent or self._p.text))
        p.drawText(
            QRect(12, 24, rect.width() - 24, 26),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self._value,
        )

        if self._sub:
            p.setFont(ui_font(8.0))
            p.setPen(QColor(self._p.text_dim))
            p.drawText(
                QRect(12, 51, rect.width() - 24, 14),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                self._sub,
            )
        p.end()


class ToggleSwitch(QAbstractButton):
    """自绘开关。

    QSS 的 ``QCheckBox::indicator`` 画不出"轨道 + 圆点"：没有图片就只能得到
    一个纯色圆角块，看起来像加载中。自绘 20 行，形状和状态都清楚。
    """

    def __init__(self, text: str = "", palette: Palette = DARK, parent=None) -> None:
        super().__init__(parent)
        self._p = palette
        self._text = text
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(26)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(len(self._text) * 14 + 60, 26)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        track = QRect(self.width() - 40, 4, 38, 18)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self._p.accent if self.isChecked() else self._p.border))
        p.drawRoundedRect(track, 9, 9)
        p.setBrush(QColor("#E9F0FA" if self.isChecked() else self._p.text_faint))
        knob_x = track.right() - 16 if self.isChecked() else track.left() + 2
        p.drawEllipse(QRect(knob_x, track.top() + 2, 14, 14))
        p.setFont(ui_font(9.0))
        p.setPen(QColor(self._p.text if self.isChecked() else self._p.text_dim))
        p.drawText(
            QRect(0, 0, self.width() - 48, self.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self._text,
        )
        p.end()


class Pill(QLabel):
    """小圆角标签。用 QSS 的 padding + border-radius 画，不需要自绘。"""

    def __init__(self, text: str = "", color: str = DARK.accent, parent=None) -> None:
        super().__init__(text, parent)
        self.set_color(color)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def set_color(self, color: str) -> None:
        self.setStyleSheet(
            f"QLabel {{ color: {color}; border: 1px solid {color};"
            f" border-radius: 7px; padding: 1px 7px; font-size: 8.5pt; }}"
        )
