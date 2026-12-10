# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""自由空间索引测试。这里的每个断言都对应一次"目标区选错"的可能。"""

from __future__ import annotations

from endcap.contract.models import Extent
from endcap.core.freemap import FreeSpace, IntervalSet


def fs(*spans: tuple[int, int], total: int = 1000) -> FreeSpace:
    return FreeSpace([Extent(a, b) for a, b in spans], total)


def test_is_free_and_take():
    space = fs((100, 50))
    assert space.is_free(100, 50)
    assert not space.is_free(99, 1)
    assert not space.is_free(149, 2)
    assert space.take(120, 10)
    assert not space.is_free(120, 10)
    assert space.is_free(100, 20)
    assert space.is_free(130, 20)
    assert space.free_clusters == 40


def test_take_rejects_partial_outside():
    space = fs((100, 10))
    assert not space.take(105, 10)


def test_add_merges_back():
    space = fs((100, 10), (120, 10))
    space.add(Extent(110, 10))
    assert space.items == (Extent(100, 30),)


def test_tail_hugging_requires_volume_end():
    space = fs((900, 100))
    assert space.tail_hugging(50) == Extent(950, 50)
    assert space.tail_hugging(150) is None
    assert fs((800, 100), total=1000).tail_hugging(100) is None  # 不到卷尾


def test_closest_to_tail_places_at_run_end():
    space = fs((600, 100), (700, 200), total=1000)
    dst = space.closest_to_tail(50, window=Extent(500, 500))
    assert dst == Extent(850, 50)
    assert space.closest_to_tail(50, window=Extent(500, 250)) == Extent(700, 50)


def test_free_outside_excludes_window():
    space = fs((0, 100), (500, 100), (950, 50))
    outside = space.free_outside(Extent(900, 100))
    assert sum(e.length for e in outside.items) == 200
    assert outside.is_free(0, 100)
    assert not outside.is_free(950, 50)


def test_fallocate_first_fit_respects_max_start():
    space = fs((0, 10), (100, 50))
    assert space.first_fit(30) == Extent(100, 30)
    assert space.first_fit(30, max_start=90) is None


def test_interval_set_overlap():
    iset = IntervalSet([Extent(10, 10), Extent(30, 10)])
    assert iset.overlaps(Extent(15, 5))
    assert iset.overlaps(Extent(5, 10))
    assert not iset.overlaps(Extent(20, 10))
    assert not iset.overlaps(Extent(0, 5))
