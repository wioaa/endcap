# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""地图与对比条：区间命中、搬运中的区间运算、绘制不崩。

这些是"看起来对不对"的底层：``_Spans.hits`` 判错会让整格颜色错位，``_subtract``
判错会让搬运中的地图把已搬走的段还画在原处。
"""

from __future__ import annotations

import random

import pytest

pytest.importorskip("PySide6")

from endcap.contract.models import Extent, Tier, TierPlan  # noqa: E402
from endcap.ui.main_window import _replace, _subtract  # noqa: E402
from endcap.ui.theme import DARK  # noqa: E402
from endcap.ui.widgets.disk_map import DiskMap, _Spans  # noqa: E402
from endcap.ui.widgets.plan_preview import PlanPreview  # noqa: E402
from endcap.ui.widgets.tier_choice import TierChoice  # noqa: E402


def brute_hits(spans, lo, hi) -> bool:
    return any(e.end > lo and e.start < hi for e in spans)


def test_spans_matches_bruteforce_on_random_sets():
    rng = random.Random(11)
    for _ in range(50):
        spans: list[Extent] = []
        cursor = 0
        for _ in range(rng.randint(1, 12)):
            cursor += rng.randint(1, 40)
            length = rng.randint(1, 120)
            spans.append(Extent(cursor, length))
            cursor += length
        index = _Spans(tuple(spans))
        for _ in range(200):
            lo = rng.randint(0, cursor + 20)
            hi = lo + rng.randint(1, 60)
            assert index.hits(lo, hi) == brute_hits(spans, lo, hi), f"{lo},{hi}"


def test_spans_handles_empty_and_single_cell_queries():
    assert not _Spans(()).hits(0, 10)
    index = _Spans((Extent(5, 5),))  # 覆盖 [5, 10)
    assert index.hits(5, 6)
    assert index.hits(9, 10)
    assert not index.hits(4, 5)
    assert not index.hits(10, 11)


def test_subtract_splits_and_drops():
    spans = (Extent(0, 100), Extent(200, 50))
    assert _subtract(spans, 40, 20) == (Extent(0, 40), Extent(60, 40), Extent(200, 50))
    assert _subtract(spans, 0, 100) == (Extent(200, 50),)
    assert _subtract(spans, 150, 10) == spans


def test_replace_moves_and_merges_adjacent():
    spans = (Extent(0, 100),)
    moved = _replace(spans, 0, 100, 500)
    assert moved == (Extent(500, 100),)
    # 目标紧接已有段时应当合并，否则界面会凭空多出一段
    merged = _replace((Extent(0, 100), Extent(200, 50)), 0, 100, 100)
    assert merged == (Extent(100, 150),)


def test_disk_map_paints_in_both_modes(qapp):
    widget = DiskMap(DARK)
    widget.resize(640, 360)
    widget.set_whole(total_clusters=10_000, cluster_size=4096, occupancy=(500,) * 64)
    widget.set_file((Extent(100, 50),))
    widget.set_plan((Extent(9000, 50),))
    assert not widget.grab().isNull()
    widget.set_region(start=90, length=200, occupancy=(900,) * 64)
    widget.set_blockers((Extent(120, 4),))
    widget.set_freed((Extent(100, 50),))
    assert not widget.grab().isNull()
    assert widget.mode == "region"


def test_disk_map_hover_text_mentions_the_file(qapp):
    widget = DiskMap(DARK)
    widget.resize(400, 300)
    widget.set_whole(total_clusters=1000, cluster_size=4096, occupancy=(0,) * 16)
    widget.set_file((Extent(0, 1000),))
    widget.set_plan(())
    widget.set_freed(())
    widget._cells = [(0, 1000)]
    assert "目标文件" in widget._describe(0)


def test_plan_preview_paints_with_and_without_view(qapp):
    preview = PlanPreview(DARK)
    preview.resize(600, 80)
    assert not preview.grab().isNull()
    preview.set_view(None)
    assert not preview.grab().isNull()


def test_tier_choice_reports_results(qapp):
    choice = TierChoice(DARK)
    attempts = {
        Tier.SAFE: TierPlan(tier=Tier.SAFE, feasible=False, reason="没有整段"),
        Tier.BALANCED: TierPlan(tier=Tier.BALANCED, feasible=False, reason="没有整段"),
        Tier.COMPACT: TierPlan(tier=Tier.COMPACT, feasible=True, segments_after=3),
        Tier.CLEAR: TierPlan(tier=Tier.CLEAR, feasible=True, segments_after=1),
    }
    choice.set_attempts(attempts, Tier.AUTO, 4096, auto_choice=Tier.CLEAR)
    assert choice._chips[Tier.SAFE]._result == "不可行"
    assert "3 段" in choice._chips[Tier.COMPACT]._result
    assert "贴尾" in choice._chips[Tier.CLEAR]._result
    assert "清场" in choice._chips[Tier.AUTO]._result
    assert choice._chips[Tier.AUTO].isChecked()

    choice.set_placeholder("已完成")
    assert choice._chips[Tier.AUTO]._result == "已完成"
    assert choice._chips[Tier.SAFE]._result == ""
