# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""小标签（胶囊）。

只有这一种：带圆角底色的短文本，用来标版本号、执行层状态、演示模式。
自绘而不是 QSS：``QLabel`` 的 ``border-radius`` + 背景在 Qt 里要配合
``padding`` 才对得齐，而且改一次配色要改三处。
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QLabel, QWidget

from ..theme import DARK, ui_font, with_alpha

__all__ = ["Pill"]


class Pill(QLabel):
    def __init__(
        self, text: str = "", color: str = DARK.text_faint, parent: QWidget | None = None
    ) -> None:
        super().__init__(text, parent)
        self._color = QColor(color)
        self.setFont(ui_font(7.8))
        self.setFixedHeight(20)

    def set_color(self, color: str) -> None:
        self._color = QColor(color)
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        hint = super().sizeHint()
        return QSize(hint.width() + 18, 20)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(with_alpha(self._color, 34))
        painter.drawRoundedRect(rect, 10, 10)
        painter.setPen(self._color)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.text())
        painter.end()
