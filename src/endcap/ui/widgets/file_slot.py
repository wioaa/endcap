# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""目标文件槽：一行搞定「选文件 + 看它有多碎」。

拖放直接在整行生效。以前那种大方块拖放区占了一整列，实际用起来只会
让人以为"必须拖到这里"，点一下浏览反而找不到。
"""

from __future__ import annotations

import os

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...contract.models import FileInfo
from ..format import fmt_bytes, fmt_count
from ..theme import Palette, ui_font

__all__ = ["FileSlot"]


class FileSlot(QWidget):
    browseRequested = Signal()
    findRequested = Signal()
    cleared = Signal()
    dropped = Signal(str)

    def __init__(self, palette: Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._p = palette
        self._file: FileInfo | None = None
        self._demo = False
        self._hover = False
        self.setAcceptDrops(True)
        self.setFixedHeight(72)

        layout = QHBoxLayout(self)
        # 左边留出图标的位置，否则文字会压到图标上。
        layout.setContentsMargins(58, 10, 12, 10)
        layout.setSpacing(12)

        text_box = QVBoxLayout()
        text_box.setSpacing(2)
        self.title = QLabel("把要搬到卷尾的文件拖到这里")
        self.title.setFont(ui_font(10.5, 600))
        self.title.setStyleSheet(f"color: {palette.text};")
        self.detail = QLabel("单文件工具：一次只处理一个文件，建议 1 GiB 以上")
        self.detail.setFont(ui_font(8.4))
        self.detail.setStyleSheet(f"color: {palette.text_faint};")
        text_box.addWidget(self.title)
        text_box.addWidget(self.detail)
        layout.addLayout(text_box, 1)

        self.find_btn = QPushButton("自动找…")
        self.find_btn.setToolTip("按规则在整盘找适合钉到卷尾的文件")
        self.find_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.find_btn.clicked.connect(self.findRequested.emit)
        layout.addWidget(self.find_btn)

        self.browse_btn = QPushButton("浏览…")
        self.browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.browse_btn.clicked.connect(self._browse)
        layout.addWidget(self.browse_btn)

        self.clear_btn = QPushButton("清除")
        self.clear_btn.setObjectName("Ghost")
        self.clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_btn.clicked.connect(self._clear)
        self.clear_btn.hide()
        layout.addWidget(self.clear_btn)

        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    # -- 状态 -------------------------------------------------------------

    def set_demo(self, demo: bool) -> None:
        self._demo = demo

    def set_file(self, file: FileInfo | None) -> None:
        self._file = file
        if file is None:
            self.title.setText("把要搬到卷尾的文件拖到这里")
            self.detail.setText("单文件工具：一次只处理一个文件，建议 1 GiB 以上")
            self.clear_btn.hide()
        else:
            name = os.path.basename(file.path)
            self.title.setText(name)
            self.title.setToolTip(file.path)
            frag = f"{file.frag_ratio * 100:.0f}%" if file.runs else "—"
            self.detail.setText(
                f"{file.path}  ·  {fmt_bytes(file.size_bytes)}  ·  "
                f"{fmt_count(file.run_count)} 段  ·  碎片率 {frag}"
            )
            self.detail.setToolTip(file.path)
            self.clear_btn.show()
        self.update()

    def set_error(self, message: str) -> None:
        self._file = None
        self.title.setText("这个文件不能用")
        self.detail.setText(message)
        self.clear_btn.hide()
        self.update()

    def file(self) -> FileInfo | None:
        return self._file

    # -- 交互 -------------------------------------------------------------

    def _browse(self) -> None:
        self.browseRequested.emit()
        if self._demo:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "选择要搬到卷尾的文件", self._file.path if self._file else ""
        )
        if path:
            self.dropped.emit(path)

    def _clear(self) -> None:
        self.set_file(None)
        self.cleared.emit()

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            self._hover = True
            self.update()
            event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.update()

    def dropEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.update()
        urls = event.mimeData().urls()
        if not urls:
            return
        path = urls[0].toLocalFile()
        if path:
            event.acceptProposedAction()
            self.dropped.emit(path)

    # -- 绘制 -------------------------------------------------------------

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        filled = self._file is not None
        border = self._p.accent if self._hover else (self._p.border_strong if filled else self._p.border)
        painter.setBrush(QColor(self._p.panel))
        pen = QPen(QColor(border), 1.0, Qt.PenStyle.SolidLine if filled else Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.drawRoundedRect(rect, 10, 10)

        # 左侧一个"文件"图标：纯几何形状，不引图标资源。
        icon = QRectF(18, 20, 26, 32)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self._p.accent if filled else self._p.border_strong))
        painter.drawRoundedRect(icon, 3, 3)
        painter.setBrush(QColor(self._p.panel if filled else self._p.track))
        for i in range(3):
            painter.drawRect(QRectF(icon.left() + 5, icon.top() + 9 + i * 7, 16 - i * 3, 3))
        painter.end()
