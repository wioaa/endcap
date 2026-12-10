# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""底栏：进度 + 一个会变的主按钮。

碎片整理软件的主按钮是有状态的：没扫盘时是「扫描磁盘」，选了文件是
「分析」，分析完是「开始整理」。界面上只有一个主按钮，但它的文字和语义
由当前状态决定 —— 用户不需要在三个按钮之间判断该点哪个。

规则照旧：**只有这一处改按钮的可用性**，别的地方只报告事实。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..theme import Palette, ui_font

__all__ = ["ActionBar", "PrimaryKind"]


class PrimaryKind:
    SCAN = "scan"
    ANALYZE = "analyze"
    APPLY = "apply"


class ActionBar(QWidget):
    primaryClicked = Signal()
    stopClicked = Signal()

    def __init__(self, palette: Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._p = palette
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 6, 0, 0)
        outer.setSpacing(8)

        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        outer.addWidget(self.progress)

        row = QHBoxLayout()
        row.setSpacing(10)

        text_box = QVBoxLayout()
        text_box.setSpacing(1)
        self.status = QLabel("准备就绪")
        self.status.setFont(ui_font(9.4))
        self.status.setStyleSheet(f"color: {palette.text_dim};")
        self.detail = QLabel("")
        self.detail.setFont(ui_font(8.2))
        self.detail.setStyleSheet(f"color: {palette.text_faint};")
        text_box.addWidget(self.status)
        text_box.addWidget(self.detail)
        row.addLayout(text_box, 1)

        self.stop_btn = QPushButton("停止")
        self.stop_btn.setObjectName("Danger")
        self.stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_btn.setFixedWidth(84)
        self.stop_btn.clicked.connect(self.stopClicked.emit)
        self.stop_btn.hide()
        row.addWidget(self.stop_btn)

        self.primary = QPushButton("扫描磁盘")
        self.primary.setObjectName("Primary")
        self.primary.setCursor(Qt.CursorShape.PointingHandCursor)
        self.primary.setMinimumWidth(132)
        self.primary.setFixedHeight(38)
        self.primary.clicked.connect(self.primaryClicked.emit)
        row.addWidget(self.primary)

        outer.addLayout(row)
        self.setFixedHeight(84)

    # -- 状态 -------------------------------------------------------------

    def set_status(self, text: str, *, tone: str = "dim", detail: str = "") -> None:
        color = {
            "dim": self._p.text_dim,
            "text": self._p.text,
            "ok": self._p.ok,
            "warn": self._p.warn,
            "danger": self._p.danger,
        }.get(tone, self._p.text_dim)
        self.status.setText(text)
        self.status.setStyleSheet(f"color: {color};")
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail))

    def set_primary(self, text: str, *, enabled: bool = True) -> None:
        self.primary.setText(text)
        self.primary.setEnabled(enabled)

    def set_running(self, running: bool) -> None:
        self.stop_btn.setVisible(running)

    def set_progress(self, fraction: float | None) -> None:
        if fraction is None:
            self.progress.setValue(0)
        else:
            self.progress.setValue(int(max(0.0, min(1.0, fraction)) * 1000))

    def set_accent(self, color: str) -> None:
        """完成时把进度条染成绿色，失败染红 —— 一眼看出结果。"""
        self.progress.setStyleSheet(
            f"QProgressBar::chunk {{ background: {QColor(color).name()}; border-radius: 3px; }}"
        )
