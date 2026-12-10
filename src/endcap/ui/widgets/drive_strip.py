# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""盘符条：一排可点的磁盘卡。

为什么不用下拉框：碎片整理软件的第一眼应该是"这台机器有几块盘、哪块快满
了"。下拉框藏起了这个信息，还多一次点击。
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QHBoxLayout,
    QSizePolicy,
    QWidget,
)

from ...contract.models import VolumeInfo
from ..format import fmt_bytes, fmt_percent
from ..theme import Palette, mix, ui_font

__all__ = ["DriveChip", "DriveStrip"]


class DriveChip(QAbstractButton):
    def __init__(self, volume: VolumeInfo, palette: Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._volume = volume
        self._p = palette
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumWidth(96)
        self.setFixedHeight(56)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        used = 1.0 - (volume.free_clusters / volume.total_clusters if volume.total_clusters else 0)
        tip = (
            f"{volume.mount_point} {volume.label}\n"
            f"{volume.filesystem} · {fmt_bytes(volume.total_bytes)} 共 / "
            f"{fmt_bytes(volume.free_bytes)} 可用\n已用 {fmt_percent(used, digits=0)}"
        )
        if not volume.supports_move:
            tip += f"\n{volume.filesystem} 不支持搬簇"
        self.setToolTip(tip)

    @property
    def volume(self) -> VolumeInfo:
        return self._volume

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(112, 56)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        selected = self.isChecked()
        hovered = self.underMouse()
        supported = self._volume.supports_move

        fill = mix(self._p.panel, self._p.accent, 0.10) if selected else (
            self._p.panel_alt if hovered else self._p.panel
        )
        border = self._p.accent if selected else (self._p.border_strong if hovered else self._p.border)
        painter.setBrush(fill)
        painter.setPen(QPen(QColor(border), 1.0))
        painter.drawRoundedRect(rect, 9, 9)

        text_color = self._p.text if supported else self._p.text_faint
        painter.setFont(ui_font(15.0, 700))
        painter.setPen(QColor(self._p.accent if selected else text_color))
        painter.drawText(
            QRectF(12, 6, 52, 24),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            self._volume.letter,
        )

        painter.setFont(ui_font(7.6))
        painter.setPen(QColor(self._p.text_faint))
        caption = f"{self._volume.filesystem} · {fmt_bytes(self._volume.total_bytes)}"
        painter.drawText(
            QRectF(12, 28, rect.width() - 20, 14),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            caption,
        )

        # 用量条：贴在卡片底部，颜色从静默的蓝到告警的黄。
        total = max(1, self._volume.total_clusters)
        used = min(1.0, max(0.0, 1.0 - self._volume.free_clusters / total))
        bar = QRectF(12, rect.bottom() - 9, rect.width() - 24, 3.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self._p.track))
        painter.drawRoundedRect(bar, 1.5, 1.5)
        tone = self._p.accent if used < 0.85 else self._p.warn
        painter.setBrush(QColor(tone))
        painter.drawRoundedRect(QRectF(bar.left(), bar.top(), bar.width() * used, bar.height()), 1.5, 1.5)
        painter.end()


class DriveStrip(QWidget):
    picked = Signal(str)

    def __init__(self, palette: Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._p = palette
        self._chips: list[DriveChip] = []
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(8)
        self._current = ""
        self._empty = True

    def set_volumes(self, volumes: list[VolumeInfo]) -> None:
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._chips = []
        for volume in volumes:
            chip = DriveChip(volume, self._p, self)
            chip.clicked.connect(lambda _checked=False, mount=volume.mount_point: self._on_pick(mount))
            self._layout.addWidget(chip)
            self._chips.append(chip)
        self._empty = not volumes
        self.setMinimumHeight(56)

    def pick(self, mount_point: str) -> None:
        """外部设置选中（恢复上次的盘）。不会触发 ``picked`` 信号。"""
        self._current = mount_point
        for chip in self._chips:
            chip.setChecked(chip.volume.mount_point == mount_point)

    def _on_pick(self, mount_point: str) -> None:
        self._current = mount_point
        for chip in self._chips:
            chip.setChecked(chip.volume.mount_point == mount_point)
        self.picked.emit(mount_point)

    def current(self) -> str:
        return self._current

    def chips(self) -> list[DriveChip]:
        return list(self._chips)

    def paintEvent(self, event) -> None:  # noqa: N802
        if not self._empty:
            return
        painter = QPainter(self)
        painter.setPen(QColor(self._p.text_faint))
        painter.setFont(ui_font(9.0))
        painter.drawText(
            QRectF(0, 0, self.width(), self.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            "没有找到可整理的本地盘",
        )
        painter.end()
