# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""视觉主题：一套色板 + 一份 QSS。

两条原则沿用旧项目：

* **颜色只有一处定义**。控件一律从 :class:`Palette` 取，不在绘制代码里
  写死十六进制 —— 否则改一次主题要翻十个文件，必然漏。
* **深色为默认**。磁盘工具常在夜里跑，大面积白底刺眼。

QSS 限制：Qt 没有 ``box-shadow``，圆角只能靠 ``border-radius`` + ``border``。
卡片用 1px 描边代替阴影，性能上也更稳。
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtGui import QColor, QFont, QFontDatabase

__all__ = [
    "Palette",
    "DARK",
    "LIGHT",
    "apply_theme",
    "ui_font",
    "mono_font",
    "mix",
    "with_alpha",
]


@dataclass(frozen=True, slots=True)
class Palette:
    name: str
    bg: str
    panel: str
    panel_alt: str
    border: str
    border_strong: str
    text: str
    text_dim: str
    text_faint: str
    accent: str
    accent_soft: str
    ok: str
    warn: str
    danger: str
    track: str
    used: str
    free: str
    grid: str
    # -- 簇地图专用。碎片整理软件的核心是一张能"看出形状"的方块图，颜色
    #    必须一次定义清楚，否则图例和方块迟早对不上。
    map_free: str = "#0D1218"
    map_used: str = "#26334A"
    map_file: str = "#4C8DFF"
    map_plan: str = "#35C08A"
    map_blocker: str = "#E8A33C"
    map_freed: str = "#1E3B36"


DARK = Palette(
    name="dark",
    bg="#0B0E13",
    panel="#131820",
    panel_alt="#1A212B",
    border="#232C39",
    border_strong="#31404F",
    text="#E8EEF7",
    text_dim="#95A3B8",
    text_faint="#657488",
    accent="#4C8DFF",
    accent_soft="#213B66",
    ok="#35C08A",
    warn="#F2B138",
    danger="#F0596B",
    track="#0F141B",
    used="#2C3A50",
    free="#0D1217",
    grid="#1C2530",
    map_free="#070A0E",
    map_used="#2B333D",
    map_file="#4C8DFF",
    map_plan="#35C08A",
    map_blocker="#E8A33C",
    map_freed="#1B3A33",
)

LIGHT = Palette(
    name="light",
    bg="#F2F5F9",
    panel="#FFFFFF",
    panel_alt="#F7F9FC",
    border="#DCE3ED",
    border_strong="#C3CEDD",
    text="#141B26",
    text_dim="#53627A",
    text_faint="#8494A9",
    accent="#2F6FE4",
    accent_soft="#DCE8FB",
    ok="#1E9E6A",
    warn="#B87800",
    danger="#C93B4D",
    track="#E7EDF5",
    used="#B9C7DA",
    free="#EEF2F7",
    grid="#E2E8F1",
    map_free="#E6EDF6",
    map_used="#C4CDD9",
    map_file="#2F6FE4",
    map_plan="#1E9E6A",
    map_blocker="#B87800",
    map_freed="#CFEADF",
)


def ui_font(size: float = 9.5, weight: int = 400) -> QFont:
    families = ["Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Segoe UI"]
    font = QFont()
    for name in families:
        if name in QFontDatabase.families():
            font.setFamily(name)
            break
    font.setPointSizeF(size)
    font.setWeight(QFont.Weight(weight))
    return font


def mono_font(size: float = 9.0) -> QFont:
    families = ["Cascadia Mono", "Consolas", "JetBrains Mono", "DejaVu Sans Mono"]
    font = QFont()
    for name in families:
        if name in QFontDatabase.families():
            font.setFamily(name)
            break
    font.setPointSizeF(size)
    font.setStyleHint(QFont.StyleHint.Monospace)
    return font


def mix(a: str | QColor, b: str | QColor, t: float) -> QColor:
    """线性混色。``t=0`` 取 a，``t=1`` 取 b。"""
    ca, cb = QColor(a), QColor(b)
    t = max(0.0, min(1.0, t))
    return QColor(
        round(ca.red() + (cb.red() - ca.red()) * t),
        round(ca.green() + (cb.green() - ca.green()) * t),
        round(ca.blue() + (cb.blue() - ca.blue()) * t),
    )


def with_alpha(color: str | QColor, alpha: int) -> QColor:
    c = QColor(color)
    c.setAlpha(max(0, min(255, alpha)))
    return c


def apply_theme(app, palette: Palette = DARK) -> Palette:
    from PySide6.QtGui import QColor as _QColor, QPalette as _QPalette

    app.setStyle("Fusion")
    app.setFont(ui_font(9.5))
    qp = _QPalette()
    qp.setColor(_QPalette.ColorRole.Window, _QColor(palette.bg))
    qp.setColor(_QPalette.ColorRole.WindowText, _QColor(palette.text))
    qp.setColor(_QPalette.ColorRole.Base, _QColor(palette.panel))
    qp.setColor(_QPalette.ColorRole.AlternateBase, _QColor(palette.panel_alt))
    qp.setColor(_QPalette.ColorRole.Text, _QColor(palette.text))
    qp.setColor(_QPalette.ColorRole.Button, _QColor(palette.panel))
    qp.setColor(_QPalette.ColorRole.ButtonText, _QColor(palette.text))
    qp.setColor(_QPalette.ColorRole.Highlight, _QColor(palette.accent))
    qp.setColor(_QPalette.ColorRole.HighlightedText, _QColor("#FFFFFF"))
    qp.setColor(_QPalette.ColorRole.ToolTipBase, _QColor(palette.panel_alt))
    qp.setColor(_QPalette.ColorRole.ToolTipText, _QColor(palette.text))
    app.setPalette(qp)
    app.setStyleSheet(_qss(palette))
    return palette


def _qss(p: Palette) -> str:
    return f"""
QWidget {{
    color: {p.text};
    background: transparent;
}}
QMainWindow, #Root {{
    background: {p.bg};
}}
#BottomBar {{
    background: {p.panel};
    border-top: 1px solid {p.border};
}}
QScrollArea, QScrollArea > QWidget > QWidget {{
    background: transparent;
    border: none;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px 0;
}}
QScrollBar::handle:vertical {{
    background: {p.border_strong};
    border-radius: 5px;
    min-height: 32px;
}}
QScrollBar::handle:vertical:hover {{ background: {p.text_faint}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; }}
QScrollBar::handle:horizontal {{ background: {p.border_strong}; border-radius: 5px; min-width: 32px; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}

QFrame#Card {{
    background: {p.panel};
    border: 1px solid {p.border};
    border-radius: 12px;
}}
QLabel#CardTitle {{
    color: {p.text_dim};
    font-size: 9pt;
    font-weight: 600;
    letter-spacing: 1px;
}}
QLabel#Hint {{ color: {p.text_faint}; font-size: 9pt; }}
QLabel#Dim {{ color: {p.text_dim}; }}
QLabel#Strong {{ color: {p.text}; font-weight: 600; }}

QPushButton {{
    background: {p.panel_alt};
    border: 1px solid {p.border_strong};
    border-radius: 8px;
    padding: 7px 14px;
    color: {p.text};
}}
QPushButton:hover {{ background: {p.border}; border-color: {p.text_faint}; }}
QPushButton:pressed {{ background: {p.border_strong}; }}
QPushButton:disabled {{ color: {p.text_faint}; border-color: {p.border}; background: {p.panel}; }}

QPushButton#Primary {{
    background: {p.accent};
    border: 1px solid {p.accent};
    color: #0A1220;
    font-weight: 700;
}}
QPushButton#Primary:hover {{ background: #66A0FF; border-color: #66A0FF; }}
QPushButton#Primary:disabled {{ background: {p.accent_soft}; border-color: {p.accent_soft}; color: {p.text_faint}; }}

QPushButton#Danger {{
    background: transparent;
    border: 1px solid {p.danger};
    color: {p.danger};
    font-weight: 600;
}}
QPushButton#Danger:hover {{ background: {p.danger}; color: #12070A; }}
QPushButton#Danger:disabled {{ border-color: {p.border}; color: {p.text_faint}; background: transparent; }}

QPushButton#Seg {{
    background: transparent;
    border: 1px solid {p.border};
    border-radius: 6px;
    padding: 2px 10px;
    color: {p.text_dim};
    font-size: 8.4pt;
}}
QPushButton#Seg:hover {{ color: {p.text}; border-color: {p.border_strong}; }}
QPushButton#Seg:disabled {{
    color: {p.text_faint};
    border-color: {p.border};
    background: transparent;
}}
QPushButton#Seg:checked {{
    background: {p.accent_soft};
    border-color: {p.accent};
    color: {p.text};
    font-weight: 600;
}}

QPushButton#Ghost {{
    background: transparent;
    border: 1px solid transparent;
    color: {p.text_dim};
    padding: 4px 8px;
}}
QPushButton#Ghost:hover {{ color: {p.text}; background: {p.panel_alt}; border-radius: 6px; }}

QComboBox {{
    background: {p.panel_alt};
    border: 1px solid {p.border};
    border-radius: 6px;
    padding: 4px 8px;
    min-height: 20px;
}}
QComboBox::drop-down {{ border: none; width: 18px; }}
QComboBox QAbstractItemView {{
    background: {p.panel_alt};
    border: 1px solid {p.border_strong};
    selection-background-color: {p.accent_soft};
    outline: none;
}}

QCheckBox {{ spacing: 8px; color: {p.text_dim}; }}
QCheckBox::indicator {{
    width: 32px; height: 18px;
    border-radius: 9px;
    background: {p.track};
    border: 1px solid {p.border_strong};
}}
QCheckBox::indicator:checked {{
    background: {p.accent};
    border-color: {p.accent};
}}

QSpinBox {{
    background: {p.panel_alt};
    border: 1px solid {p.border};
    border-radius: 6px;
    padding: 3px 6px;
    min-height: 20px;
}}

QPlainTextEdit#Log {{
    background: {p.track};
    border: 1px solid {p.border};
    border-radius: 8px;
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 8.5pt;
    color: {p.text_dim};
    selection-background-color: {p.accent_soft};
}}

QProgressBar {{
    background: {p.track};
    border: none;
    border-radius: 3px;
    max-height: 6px;
    min-height: 6px;
    text-align: center;
    color: transparent;
}}
QProgressBar::chunk {{
    background: {p.accent};
    border-radius: 3px;
}}

QToolTip {{
    background: {p.panel_alt};
    color: {p.text};
    border: 1px solid {p.border_strong};
    padding: 6px 8px;
    border-radius: 6px;
}}

QSplitter::handle {{ background: transparent; width: 0px; }}
"""
