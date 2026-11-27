"""文件选择：拖放区 + 基本信息。

拖进来的路径可以是任意盘上的文件；所在卷由内核探测，不靠扩展名猜。
"""

from __future__ import annotations

import os

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...contract.models import FileInfo
from ..format import fmt_bytes, fmt_count, fmt_percent
from ..theme import DARK, Palette, ui_font

__all__ = ["FilePanel"]


class FilePanel(QWidget):
    pathDropped = Signal(str)
    browseRequested = Signal()

    def __init__(self, palette: Palette = DARK, parent=None) -> None:
        super().__init__(parent)
        self._p = palette
        self._file: FileInfo | None = None
        self._demo = False
        self.setAcceptDrops(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.zone = QFrame()
        self.zone.setObjectName("DropZone")
        self.zone.setAcceptDrops(True)
        self.zone.setMinimumHeight(86)
        self.zone.setStyleSheet(
            f"""
            QFrame#DropZone {{
                border: 1px dashed {palette.border_strong};
                border-radius: 10px;
                background: {palette.panel_alt};
            }}
            QFrame#DropZone[drag="true"] {{
                border-color: {palette.accent};
                background: {palette.accent_soft};
            }}
            """
        )
        zone_layout = QVBoxLayout(self.zone)
        zone_layout.setContentsMargins(14, 12, 14, 12)
        zone_layout.setSpacing(3)
        self.name_label = QLabel("把一个大文件拖到这里")
        self.name_label.setFont(ui_font(10.0, 600))
        self.name_label.setStyleSheet(f"color: {palette.text}; border: none; background: transparent;")
        self.meta_label = QLabel("或点下面的「选择文件」；只支持 NTFS 卷上的真实文件")
        self.meta_label.setObjectName("Hint")
        self.meta_label.setStyleSheet(f"color: {palette.text_faint}; border: none; background: transparent;")
        zone_layout.addWidget(self.name_label)
        zone_layout.addWidget(self.meta_label)
        layout.addWidget(self.zone)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.browse_btn = QPushButton("选择文件…")
        self.browse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.browse_btn.clicked.connect(self._browse)
        self.path_label = QLabel("")
        self.path_label.setObjectName("Hint")
        self.path_label.setMinimumWidth(10)
        row.addWidget(self.browse_btn)
        row.addWidget(self.path_label, 1)
        layout.addLayout(row)

        self.zone.installEventFilter(self)

    # -- 数据 -------------------------------------------------------------

    def set_file(self, file: FileInfo | None) -> None:
        self._file = file
        if file is None:
            self.name_label.setText("把一个大文件拖到这里")
            self.meta_label.setText("或点下面的「选择文件」；只支持 NTFS 卷上的真实文件")
            self.path_label.setText("")
            return
        name = os.path.basename(file.path)
        self.name_label.setText(self._elide(name, 300))
        self.meta_label.setText(
            f"{fmt_bytes(file.size_bytes)} · {fmt_count(file.run_count)} 段"
            f" · 碎片率 {fmt_percent(file.frag_ratio)}"
            f" · 距卷尾 {fmt_bytes(file.tail_gap_bytes)}"
        )
        self.path_label.setText(self._elide(os.path.dirname(file.path), 260))
        self.path_label.setToolTip(file.path)

    def set_demo(self, demo: bool) -> None:
        self._demo = demo
        self.zone.setToolTip("演示模式：示例文件固定在 I: 盘，不会读取真实磁盘" if demo else "")

    def set_error(self, message: str) -> None:
        self.name_label.setText("这个文件暂时不能整理")
        self.meta_label.setText(message)

    @property
    def file(self) -> FileInfo | None:
        return self._file

    # -- 交互 -------------------------------------------------------------

    def _browse(self) -> None:
        self.browseRequested.emit()
        if self._demo:
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择要归位的大文件", "", "所有文件 (*.*)")
        if path:
            self.pathDropped.emit(path)

    def _elide(self, text: str, width: int) -> str:
        return QFontMetrics(self.name_label.font()).elidedText(text, Qt.TextElideMode.ElideMiddle, width)

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self._set_drag(True)

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._set_drag(False)

    def dropEvent(self, event) -> None:  # noqa: N802
        self._set_drag(False)
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if path:
                self.pathDropped.emit(path)
                break

    def _set_drag(self, active: bool) -> None:
        self.zone.setProperty("drag", "true" if active else "false")
        self.zone.style().unpolish(self.zone)
        self.zone.style().polish(self.zone)

    def eventFilter(self, obj, event):  # noqa: N802
        # 让子控件上的拖放也能落到本控件（QLabel 默认不吃 drag 事件）。
        if obj is self.zone:
            if event.type() == QEvent.Type.DragEnter and event.mimeData().hasUrls():
                event.acceptProposedAction()
                self._set_drag(True)
                return True
            if event.type() == QEvent.Type.DragLeave:
                self._set_drag(False)
            if event.type() == QEvent.Type.Drop:
                self.dropEvent(event)
                return True
        return super().eventFilter(obj, event)
