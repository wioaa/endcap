# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""执行器里两个纯函数：搬之前的"整段已分配"判定与搬之后的落点复核。"""

from __future__ import annotations

from endcap.core.executor import _range_allocated, _range_at


def test_range_allocated_accepts_multiple_runs():
    runs = ((0, 100, 10), (10, 200, 10), (20, 260, 10))
    assert _range_allocated(runs, 0, 30)
    assert _range_allocated(runs, 5, 10)


def test_range_allocated_rejects_sparse_hole():
    runs = ((0, 100, 10), (20, 200, 10))
    assert not _range_allocated(runs, 5, 10)
    assert _range_allocated(runs, 15, 5) is False


def test_range_at_requires_exact_start_and_destination():
    runs = ((0, 900, 10),)
    assert _range_at(runs, 0, 10, 900)
    assert _range_at(runs, 0, 5, 900)  # 只要覆盖请求的长度
    assert not _range_at(runs, 0, 10, 901)
    assert not _range_at(runs, 0, 11, 900)
    assert not _range_at(runs, 1, 5, 900)
