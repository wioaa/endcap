"""盘符选择：一行一个卷，左边字母徽标，右边容量条。

信息顺序是刻意排的：先「哪个盘」，再「还剩多少」，最后才是文件系统与簇
大小。用户选盘时脑子里是"我的 D 盘"，不是"NTFS 64 KiB"。
"""

from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QButtonGroup, QSizePolicy, QVBoxLayout, QWidget

from ...contract.models import VolumeInfo
from ..format import fmt_bytes, fmt_percent
from ..theme import DARK, Palette, mix, mono_font, ui_font

__all__ = ["VolumeRow", "VolumeList"]


class VolumeRow(QAbstractButton):
    def __init__(self, volume: VolumeInfo, palette: Palette = DARK, parent=None) -> None:
        super().__init__(parent)
        self._v = volume
        self._p = palette
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(60)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._refresh_tip()

    @property
    def volume(self) -> VolumeInfo:
        return self._v

    def set_volume(self, volume: VolumeInfo) -> None:
        self._v = volume
        self._refresh_tip()
        self.update()

    def _refresh_tip(self) -> None:
        v = self._v
        lines = [
            f"{v.mount_point}  {v.label or '未命名'}",
            f"{v.filesystem or '未知'} · 簇 {fmt_bytes(v.cluster_size, digits=0)}",
            f"总 {fmt_bytes(v.total_bytes)} · 空闲 {fmt_bytes(v.free_bytes)}",
        ]
        if not v.supports_move:
            lines.append("非 NTFS：只能看，不能搬")
        self.setToolTip("\n".join(lines))

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(320, 60)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect().adjusted(0, 0, -1, -1)
        checked = self.isChecked()
        hover = self.underMouse()
        bg = mix(self._p.panel_alt, self._p.accent, 0.10) if checked else (
            self._p.border if hover else self._p.panel_alt
        )
        border = self._p.accent if checked else (self._p.border_strong if hover else self._p.border)
        p.setPen(QPen(QColor(border), 1))
        p.setBrush(bg)
        p.drawRoundedRect(rect, 9, 9)

        badge = QRect(rect.left() + 10, rect.top() + 12, 34, 34)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(mix(self._p.panel, self._p.accent, 0.18 if checked else 0.08))
        p.drawRoundedRect(badge, 8, 8)
        p.setFont(mono_font(14.0))
        p.setPen(QColor(self._p.accent if checked else self._p.text_dim))
        p.drawText(badge, Qt.AlignmentFlag.AlignCenter, self._v.letter.rstrip(":"))

        p.setFont(ui_font(9.5, 600))
        p.setPen(QColor(self._p.text))
        name_rect = QRect(rect.left() + 54, rect.top() + 9, rect.width() - 150, 16)
        label = self._v.label or "本地磁盘"
        p.drawText(name_rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, label)

        if self._v.is_system:
            chip = QRect(rect.left() + 54 + QFontMetrics(ui_font(9.5, 600)).horizontalAdvance(label) + 6,
                         rect.top() + 11, 30, 13)
            p.setBrush(QColor(self._p.accent_soft))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(chip, 4, 4)
            p.setFont(ui_font(7.5))
            p.setPen(QColor(self._p.accent))
            p.drawText(chip, Qt.AlignmentFlag.AlignCenter, "系统")

        p.setFont(ui_font(8.0))
        p.setPen(QColor(self._p.text_faint))
        p.drawText(
            QRect(rect.left() + 54, rect.top() + 27, rect.width() - 150, 14),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            f"{self._v.filesystem} · 簇 {fmt_bytes(self._v.cluster_size, digits=0)}",
        )

        total = max(1, self._v.total_clusters)
        used_frac = 1.0 - self._v.free_clusters / total
        p.setFont(mono_font(8.5))
        p.setPen(QColor(self._p.text if checked else self._p.text_dim))
        p.drawText(
            QRect(rect.right() - 118, rect.top() + 9, 108, 15),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            fmt_bytes(self._v.free_bytes, digits=1),
        )
        p.setFont(ui_font(7.5))
        p.setPen(QColor(self._p.text_faint))
        p.drawText(
            QRect(rect.right() - 118, rect.top() + 23, 108, 13),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            f"空闲 · 已用 {fmt_percent(used_frac, digits=0)}",
        )

        bar = QRect(rect.left() + 54, rect.bottom() - 12, rect.width() - 74, 4)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self._p.track))
        p.drawRoundedRect(bar, 2, 2)
        used_w = max(2.0, bar.width() * min(1.0, used_frac))
        p.setBrush(QColor(self._p.warn if used_frac > 0.9 else self._p.accent))
        p.drawRoundedRect(QRect(bar.left(), bar.top(), int(used_w), bar.height()), 2, 2)
        p.end()


class VolumeList(QWidget):
    volumeChanged = Signal(object)

    def __init__(self, palette: Palette = DARK, parent=None) -> None:
        super().__init__(parent)
        self._p = palette
        self._rows: list[VolumeRow] = []
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(6)
        self._group.buttonClicked.connect(self._on_clicked)

    def set_volumes(self, volumes: list[VolumeInfo] | tuple[VolumeInfo, ...]) -> None:
        for row in self._rows:
            self._group.removeButton(row)
            row.deleteLater()
        self._rows = []
        for volume in volumes:
            row = VolumeRow(volume, self._p, self)
            self._rows.append(row)
            self._group.addButton(row)
            self._layout.addWidget(row)
        if self._rows:
            self._rows[0].setChecked(True)
        self.setVisible(bool(self._rows))

    def select_letter(self, letter: str) -> None:
        target = letter.upper().rstrip("\\:")
        for row in self._rows:
            if row.volume.letter.upper().rstrip("\\:").startswith(target):
                row.setChecked(True)
                break

    @property
    def current(self) -> VolumeInfo | None:
        for row in self._rows:
            if row.isChecked():
                return row.volume
        return self._rows[0].volume if self._rows else None

    def update_volume(self, volume: VolumeInfo) -> None:
        for row in self._rows:
            if row.volume.mount_point == volume.mount_point:
                row.set_volume(volume)
                return

    def _on_clicked(self, button) -> None:
        if isinstance(button, VolumeRow):
            self.volumeChanged.emit(button.volume)
