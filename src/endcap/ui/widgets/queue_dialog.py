# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""候选队列：确认要搬哪些、按什么顺序搬。

自动找的结果不是「一个最佳文件」，而是一张清单。让用户看见清单、能改顺序、
能去掉不想动的，比悄悄替他选中第一名更可靠 —— 也才有「队列」这件事可说。
"""

from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...contract.models import Candidate, VolumeInfo
from ...core.finder import SORT_LABELS, SORT_PRESETS, order_candidates
from ..format import fmt_bytes
from ..theme import Palette, mono_font, ui_font

__all__ = ["QueueDialog"]


class _Row(QWidget):
    """一行候选：勾选框 + 文件名 + 右侧指标。"""

    def __init__(self, candidate: Candidate, cluster_size: int, palette: Palette) -> None:
        super().__init__()
        self.candidate = candidate
        row = QHBoxLayout(self)
        row.setContentsMargins(2, 3, 2, 3)
        row.setSpacing(10)

        self.check = QCheckBox()
        self.check.setChecked(True)
        self.check.setCursor(Qt.CursorShape.PointingHandCursor)
        row.addWidget(self.check)

        name = os.path.basename(candidate.path.rstrip("\\/")) or candidate.path
        self.name = QLabel(name)
        self.name.setFont(ui_font(9.4))
        self.name.setStyleSheet(f"color: {palette.text};")
        self.name.setToolTip(candidate.path)
        self.name.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        # 名字长的时候让位给右边的指标，而不是把指标挤出窗口。
        self.name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.name.setMinimumWidth(80)
        row.addWidget(self.name, 1)

        distance = candidate.distance_clusters * max(1, cluster_size)
        metrics = QLabel(
            f"{fmt_bytes(candidate.size_bytes):>10} · {candidate.runs:>3} 段 · "
            f"距尾 {fmt_bytes(distance)}"
        )
        metrics.setFont(mono_font(8.6))
        metrics.setStyleSheet(f"color: {palette.text_faint};")
        metrics.setFixedWidth(232)
        metrics.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(metrics)

    @property
    def checked(self) -> bool:
        return self.check.isChecked()


class QueueDialog(QDialog):
    """候选清单。``selected()`` 返回按当前显示顺序排好的路径。"""

    def __init__(
        self,
        palette: Palette,
        candidates: tuple[Candidate, ...] | list[Candidate],
        volume: VolumeInfo | None,
        sort: str = "score",
        parent: QWidget | None = None,
        summary: str = "",
    ) -> None:
        super().__init__(parent)
        self._p = palette
        self._all = tuple(candidates)
        self._cluster = max(1, volume.cluster_size if volume else 4096)
        self._checked: dict[str, bool] = {c.path: True for c in self._all}

        self.setWindowTitle("候选队列")
        self.setModal(True)
        self.setMinimumSize(640, 460)
        self.setStyleSheet(
            f"QDialog {{ background: {palette.panel}; }}"
            f"QScrollArea {{ background: {palette.panel_alt};"
            f" border: 1px solid {palette.border}; border-radius: 8px; }}"
            f"QScrollArea > QWidget > QWidget {{ background: {palette.panel_alt}; }}"
            f"QComboBox {{ background: {palette.panel}; color: {palette.text};"
            f" border: 1px solid {palette.border}; border-radius: 6px; padding: 4px 8px; }}"
            f"QComboBox QAbstractItemView {{ background: {palette.panel};"
            f" color: {palette.text}; selection-background-color: {palette.accent}; }}"
            f"QCheckBox {{ color: {palette.text}; }}"
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)

        title = QLabel(f"找到 {len(self._all)} 个候选")
        title.setFont(ui_font(10.5, 600))
        title.setStyleSheet(f"color: {palette.text};")
        layout.addWidget(title)

        if summary:
            note = QLabel(summary)
            note.setWordWrap(True)
            note.setFont(ui_font(8.6))
            note.setStyleSheet(f"color: {palette.text_faint};")
            layout.addWidget(note)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        caption = QLabel("处理顺序")
        caption.setObjectName("Hint")
        controls.addWidget(caption)
        self.sort = QComboBox()
        self.sort.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sort.setFixedWidth(150)
        for key in SORT_PRESETS:
            self.sort.addItem(SORT_LABELS[key], key)
        self.sort.setCurrentIndex(max(0, self.sort.findData(sort if sort in SORT_PRESETS else "score")))
        self.sort.currentIndexChanged.connect(self._rebuild)
        controls.addWidget(self.sort)
        controls.addStretch(1)

        all_btn = QPushButton("全选")
        all_btn.setObjectName("Ghost")
        all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        all_btn.clicked.connect(lambda: self._set_all(True))
        controls.addWidget(all_btn)
        none_btn = QPushButton("全不选")
        none_btn.setObjectName("Ghost")
        none_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        none_btn.clicked.connect(lambda: self._set_all(False))
        controls.addWidget(none_btn)
        layout.addLayout(controls)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._holder = QWidget()
        self._rows_layout = QVBoxLayout(self._holder)
        self._rows_layout.setContentsMargins(8, 6, 8, 6)
        self._rows_layout.setSpacing(0)
        self._rows_layout.addStretch(1)
        self._scroll.setWidget(self._holder)
        layout.addWidget(self._scroll, 1)

        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet(f"color: {palette.border};")
        layout.addWidget(line)

        footer = QHBoxLayout()
        self.count = QLabel()
        self.count.setFont(ui_font(8.8))
        self.count.setStyleSheet(f"color: {palette.text_faint};")
        footer.addWidget(self.count)
        footer.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("Ghost")
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        self.start_btn = QPushButton("开始队列")
        self.start_btn.setObjectName("Primary")
        self.start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_btn.setDefault(True)
        self.start_btn.clicked.connect(self.accept)
        footer.addWidget(self.start_btn)
        layout.addLayout(footer)

        self._rebuild()

    # -- 内部 -------------------------------------------------------------

    def _current_order(self) -> list[Candidate]:
        return order_candidates(self._all, self.sort_key())

    def _rebuild(self) -> None:
        while self._rows_layout.count() > 1:
            item = self._rows_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._rows: list[_Row] = []
        for candidate in self._current_order():
            row = _Row(candidate, self._cluster, self._p)
            row.check.setChecked(self._checked.get(candidate.path, True))
            row.check.toggled.connect(
                lambda on, path=candidate.path: self._remember(path, on)
            )
            self._rows_layout.insertWidget(self._rows_layout.count() - 1, row)
            self._rows.append(row)
        self._refresh_count()

    def _remember(self, path: str, on: bool) -> None:
        self._checked[path] = on
        self._refresh_count()

    def _set_all(self, on: bool) -> None:
        for row in self._rows:
            row.check.setChecked(on)
        self._refresh_count()

    def _refresh_count(self) -> None:
        count = len(self.selected())
        total = len(self._all)
        self.count.setText(f"已选 {count} / {total} 个文件")
        self.start_btn.setEnabled(count > 0)
        self.start_btn.setText(f"开始队列（{count}）" if count else "开始队列")

    # -- 对外 -------------------------------------------------------------

    def sort_key(self) -> str:
        return str(self.sort.currentData() or "score")

    def selected(self) -> list[str]:
        return [row.candidate.path for row in self._rows if row.checked]
