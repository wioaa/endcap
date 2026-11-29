"""自动找候选：规则对话框（三档预设 + 两个可微调的数）。

为什么是一个对话框而不是常驻面板：这是一次性决策 —— 选完就交给主窗口去扫，
扫的过程和结果都在主界面上（同一套进度/状态栏），不必在面板里重复一套。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...contract.models import FindRules, VolumeInfo
from ...core.finder import PRESET_LABELS, PRESETS
from ..format import fmt_bytes
from ..theme import Palette, ui_font

__all__ = ["FinderDialog"]

_ORDER = ("loose", "normal", "strict")


class FinderDialog(QDialog):
    def __init__(
        self,
        palette: Palette,
        volume: VolumeInfo | None,
        rules: FindRules | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._p = palette
        self._volume = volume
        rules = rules or PRESETS["normal"]
        self.setWindowTitle("自动找候选文件")
        self.setModal(True)
        self.setMinimumWidth(440)
        # 应用级样式表管不到对话框自身的底色与数字输入框：不显式给，会落回系统
        # 的浅色外观 —— 深色文字 + 浅色底还能看，浅色文字（本主题）就直接糊了。
        self.setStyleSheet(
            f"QDialog {{ background: {palette.panel}; }}"
            f"QDoubleSpinBox {{ background: {palette.panel_alt}; color: {palette.text};"
            f" border: 1px solid {palette.border}; border-radius: 6px;"
            f" padding: 4px 6px; selection-background-color: {palette.accent}; }}"
            f"QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{ width: 16px; }}"
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(12)

        title = QLabel("按规则在整盘找「适合钉到卷尾」的文件")
        title.setFont(ui_font(10.5, 600))
        title.setStyleSheet(f"color: {palette.text};")
        layout.addWidget(title)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(8)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        for index, key in enumerate(_ORDER):
            button = QPushButton(PRESET_LABELS[key])
            button.setObjectName("Seg")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedHeight(28)
            button.setToolTip(
                f"≥ {fmt_bytes(PRESETS[key].min_size_bytes)}，"
                f"距卷尾 {PRESETS[key].tail_percent:g}%"
            )
            self._group.addButton(button, index)
            preset_row.addWidget(button)
            self._buttons[key] = button
            button.clicked.connect(lambda _=False, k=key: self._apply_preset(k))
        preset_row.addStretch(1)
        layout.addLayout(preset_row)

        self.min_size, min_row = self._spin(
            "最小文件大小", "GiB", 0.05, 1024.0, rules.min_size_bytes / (1024**3), 2
        )
        self.tail_percent, tail_row = self._spin(
            "距卷尾比例", "%", 0.5, 100.0, rules.tail_percent, 1
        )
        layout.addLayout(min_row)
        layout.addLayout(tail_row)

        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.hint.setFont(ui_font(8.6))
        self.hint.setStyleSheet(f"color: {palette.text_faint};")
        layout.addWidget(self.hint)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("Ghost")
        cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        self.start_btn = QPushButton("开始扫描")
        self.start_btn.setObjectName("Primary")
        self.start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_btn.setDefault(True)
        self.start_btn.clicked.connect(self.accept)
        buttons.addWidget(self.start_btn)
        layout.addLayout(buttons)

        self._select_matching(rules)
        for widget in (self.min_size, self.tail_percent):
            widget.valueChanged.connect(self._refresh_hint)
        self._refresh_hint()

    # -- 构造辅助 ---------------------------------------------------------

    def _spin(
        self, label: str, unit: str, low: float, high: float, value: float, decimals: int
    ):
        widget = QDoubleSpinBox()
        widget.setDecimals(decimals)
        widget.setRange(low, high)
        widget.setSingleStep(0.5 if unit == "GiB" else 0.5)
        widget.setValue(max(low, min(high, value)))
        widget.setSuffix(f" {unit}")
        widget.setFixedWidth(120)
        caption = QLabel(label)
        caption.setObjectName("Hint")
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(caption)
        row.addStretch(1)
        row.addWidget(widget)
        return widget, row

    # -- 状态 -------------------------------------------------------------

    def rules(self) -> FindRules:
        return FindRules(
            min_size_bytes=int(self.min_size.value() * 1024**3),
            tail_percent=float(self.tail_percent.value()),
        )

    def _apply_preset(self, key: str) -> None:
        preset = PRESETS[key]
        self.min_size.setValue(preset.min_size_bytes / 1024**3)
        self.tail_percent.setValue(preset.tail_percent)
        self._refresh_hint()

    def _select_matching(self, rules: FindRules) -> None:
        """数值正好等于某一档就点亮那一档；否则一个都不选（说明是自定义）。"""
        for key in _ORDER:
            preset = PRESETS[key]
            if (
                abs(preset.min_size_bytes - rules.min_size_bytes) < 1024**2
                and abs(preset.tail_percent - rules.tail_percent) < 0.01
            ):
                self._buttons[key].setChecked(True)
                return

    def _refresh_hint(self) -> None:
        rules = self.rules()
        text = f"只看 ≥ {fmt_bytes(rules.min_size_bytes)}、且最后一段落在卷尾 {rules.tail_percent:g}% 以内的文件。"
        volume = self._volume
        if volume is not None and volume.total_clusters > 0:
            clusters = int(volume.total_clusters * rules.tail_percent / 100.0)
            tail_bytes = clusters * volume.cluster_size
        else:
            tail_bytes = None
        if tail_bytes is not None:
            text += f"\n尾区约 {fmt_bytes(tail_bytes)}（占 {volume.letter} 的 {rules.tail_percent:g}%）。"
        text += "\n扫描按「大小 ÷ 距离」排序，第一名会被自动选中并直接进入分析。"
        text += "\n大容量盘第一次扫描可能要好几分钟，随时可以停。"
        self.hint.setText(text)
