# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""显示格式化：单位换算不能差 1024 倍。"""

from __future__ import annotations

from endcap.ui.format import fmt_bytes, fmt_count, fmt_duration, fmt_percent


def test_fmt_bytes():
    assert fmt_bytes(0) == "0 B"
    assert fmt_bytes(1023) == "1023 B"
    assert fmt_bytes(1024) == "1.00 KiB"
    assert fmt_bytes(1536) == "1.50 KiB"
    assert fmt_bytes(1024**3) == "1.00 GiB"
    assert fmt_bytes(2 * 1024**4) == "2.00 TiB"


def test_fmt_count_and_percent():
    assert fmt_count(1234567) == "1,234,567"
    assert fmt_percent(0.475) == "47.5%"


def test_fmt_duration():
    assert fmt_duration(0.4) == "不到 1 秒"
    assert fmt_duration(42) == "42 秒"
    assert fmt_duration(90) == "1.5 分钟"
    assert fmt_duration(7200) == "2.0 小时"
