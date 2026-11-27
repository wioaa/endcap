"""日志面板。

沿用旧项目的结论：**存全量、渲染时过滤**。级别是"看"的开关，不是"留"
的开关 —— 「复制诊断」必须拿到完整日志，求助时最需要的恰恰是被筛掉的
那几行。所以切换筛选是重画，不是丢弃。
"""

from __future__ import annotations

import time

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..theme import DARK, Palette, mono_font

__all__ = ["LogView"]

_LEVELS = {"debug": 10, "info": 20, "warning": 30, "error": 40}
_COLORS = {
    "debug": "#657488",
    "info": "#A9B7CA",
    "warning": "#F2B138",
    "error": "#F0596B",
}


class LogView(QWidget):
    def __init__(self, palette: Palette = DARK, parent=None) -> None:
        super().__init__(parent)
        self._p = palette
        self._records: list[tuple[str, str, str]] = []
        self._threshold = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(6)
        title = QLabel("运行日志")
        title.setObjectName("CardTitle")
        head.addWidget(title)
        head.addStretch(1)
        self.filter = QComboBox()
        for label, threshold in (("全部", 0), ("信息+", 20), ("警告+", 30), ("仅错误", 40)):
            self.filter.addItem(label, threshold)
        self.filter.currentIndexChanged.connect(self._on_filter)
        head.addWidget(self.filter)
        self.copy_btn = QPushButton("复制诊断")
        self.copy_btn.setObjectName("Ghost")
        self.copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_btn.clicked.connect(self._copy)
        head.addWidget(self.copy_btn)
        layout.addLayout(head)

        self.view = QPlainTextEdit()
        self.view.setObjectName("Log")
        self.view.setReadOnly(True)
        self.view.setMaximumBlockCount(4000)
        self.view.setFont(mono_font(8.5))
        self.view.setFrameShape(QPlainTextEdit.Shape.NoFrame)
        layout.addWidget(self.view, 1)

        self._meta = ""

    # -- 写入 -------------------------------------------------------------

    def append(self, level: str, text: str) -> None:
        level = level.lower()
        stamp = time.strftime("%H:%M:%S")
        self._records.append((stamp, level, text))
        if _LEVELS.get(level, 20) >= self._threshold:
            self._write(stamp, level, text)

    def _write(self, stamp: str, level: str, text: str) -> None:
        cursor = self.view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(_COLORS.get(level, self._p.text_dim)))
        cursor.insertText(f"{stamp}  {text}\n", fmt)
        self.view.setTextCursor(cursor)
        self.view.ensureCursorVisible()

    def set_meta(self, text: str) -> None:
        self._meta = text

    # -- 筛选 -------------------------------------------------------------

    def _on_filter(self, index: int) -> None:
        self._threshold = int(self.filter.itemData(index) or 0)
        self.view.clear()
        for stamp, level, text in self._records:
            if _LEVELS.get(level, 20) >= self._threshold:
                self._write(stamp, level, text)

    def _copy(self) -> None:
        from PySide6.QtWidgets import QApplication

        lines = [self._meta] if self._meta else []
        lines.append("--- 全量日志（不受筛选影响）---")
        lines.extend(f"{stamp}  {level.upper():<7} {text}" for stamp, level, text in self._records)
        QApplication.clipboard().setText("\n".join(lines))
        self.append("info", f"已复制 {len(self._records)} 条日志到剪贴板")

    def clear(self) -> None:
        self._records.clear()
        self.view.clear()
