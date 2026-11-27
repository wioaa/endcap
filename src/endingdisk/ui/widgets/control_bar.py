"""底部状态与操作栏。

按钮可用性**只在这里**决定。面板不许自己 ``setEnabled`` —— 旧项目吃过
这个亏：同一个按钮在三处被设过状态，最后没人说得清为什么它是灰的。

进度条放在整条栏的最下沿，是一条 4px 的线：搬运时它存在感足够，闲着时
不占视觉重量。
"""

from __future__ import annotations

from enum import Enum

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..theme import DARK, Palette, ui_font

__all__ = ["UiState", "ControlBar"]


class UiState(str, Enum):
    EMPTY = "empty"          # 没选文件
    READY = "ready"          # 选了文件，还没分析
    ANALYZING = "analyzing"
    PLANNED = "planned"      # 有可行方案
    NO_PLAN = "no_plan"      # 分析完但没有可行档位
    MOVING = "moving"
    FINISHED = "finished"


class ControlBar(QWidget):
    analyzeRequested = Signal()
    startRequested = Signal()
    stopRequested = Signal()

    def __init__(self, palette: Palette = DARK, parent=None) -> None:
        super().__init__(parent)
        self._p = palette
        self.setFixedHeight(66)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 2, 0, 0)
        outer.setSpacing(6)

        row = QHBoxLayout()
        row.setSpacing(10)

        status_box = QVBoxLayout()
        status_box.setSpacing(1)
        self.title = QLabel("等待选择文件")
        self.title.setFont(ui_font(10.0, 600))
        self.title.setStyleSheet(f"color: {palette.text};")
        self.sub = QLabel("选盘符 → 选一个文件 → 分析预演")
        self.sub.setStyleSheet(f"color: {palette.text_faint}; font-size: 8.5pt;")
        status_box.addWidget(self.title)
        status_box.addWidget(self.sub)
        row.addLayout(status_box)
        row.setAlignment(status_box, Qt.AlignmentFlag.AlignVCenter)
        row.addStretch(1)

        self.analyze_btn = QPushButton("分析预演")
        self.analyze_btn.setMinimumSize(100, 34)
        self.analyze_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.analyze_btn.clicked.connect(self.analyzeRequested)
        self.start_btn = QPushButton("开始归位")
        self.start_btn.setObjectName("Primary")
        self.start_btn.setMinimumSize(112, 34)
        self.start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_btn.clicked.connect(self.startRequested)
        self.stop_btn = QPushButton("停止")
        self.stop_btn.setObjectName("Danger")
        self.stop_btn.setMinimumSize(84, 34)
        self.stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_btn.clicked.connect(self.stopRequested)
        for btn in (self.analyze_btn, self.start_btn, self.stop_btn):
            row.addWidget(btn)
        outer.addLayout(row)

        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4)
        self.progress.hide()
        outer.addWidget(self.progress)

        self.sync_state(UiState.EMPTY)

    def set_status(self, title: str, sub: str = "") -> None:
        self.title.setText(title)
        self.sub.setText(sub)

    def set_progress(self, fraction: float | None, sub: str | None = None) -> None:
        if fraction is None:
            self.progress.hide()
            return
        self.progress.show()
        if fraction < 0:
            self.progress.setRange(0, 0)  # 不确定进度：不要编百分比
        else:
            self.progress.setRange(0, 1000)
            self.progress.setValue(int(max(0.0, min(1.0, fraction)) * 1000))
        if sub is not None:
            self.sub.setText(sub)

    def sync_state(self, state: UiState) -> None:
        self.analyze_btn.setEnabled(state in (UiState.READY, UiState.PLANNED, UiState.NO_PLAN, UiState.FINISHED))
        self.start_btn.setEnabled(state is UiState.PLANNED)
        self.stop_btn.setEnabled(state in (UiState.ANALYZING, UiState.MOVING))
        if state is not UiState.ANALYZING and state is not UiState.MOVING:
            self.progress.hide()
