# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""显示格式化。单位只在界面这一层转成人话，内核全程用簇。"""

from __future__ import annotations

__all__ = [
    "fmt_bytes",
    "fmt_clusters",
    "fmt_count",
    "fmt_duration",
    "fmt_percent",
    "fmt_signed",
]

_UNITS = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")


def fmt_bytes(value: float, *, digits: int = 2) -> str:
    v = float(value)
    if v < 0:
        return "-" + fmt_bytes(-v, digits=digits)
    unit = 0
    while v >= 1024 and unit < len(_UNITS) - 1:
        v /= 1024
        unit += 1
    if unit == 0:
        return f"{int(v)} B"
    if v >= 100 or digits == 0:
        return f"{v:.0f} {_UNITS[unit]}"
    if v >= 10:
        return f"{v:.1f} {_UNITS[unit]}"
    return f"{v:.{digits}f} {_UNITS[unit]}"


def fmt_count(value: int) -> str:
    return f"{value:,}"


def fmt_percent(fraction: float, *, digits: int = 1) -> str:
    return f"{fraction * 100:.{digits}f}%"


def fmt_duration(seconds: float) -> str:
    s = max(0.0, float(seconds))
    if s < 1:
        return "不到 1 秒"
    if s < 60:
        return f"{s:.0f} 秒"
    if s < 3600:
        return f"{s / 60:.1f} 分钟"
    return f"{s / 3600:.1f} 小时"


def fmt_clusters(count: int, cluster_size: int) -> str:
    return f"{fmt_count(count)} 簇 · {fmt_bytes(count * cluster_size)}"


def fmt_signed(before: str, after: str) -> str:
    return f"{before} → {after}"
