# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""规划器测试：四档的可行边界、取舍顺序、执行前自检。

合成卷用 1 MiB 簇：所有数字都能手算，断言里不出现"大约"。
"""

from __future__ import annotations

import pytest

from endcap.contract.models import (
    Extent,
    FileInfo,
    FileRun,
    MoveOp,
    Tier,
    TierPlan,
    VolumeInfo,
)
from endcap.core.freemap import FreeSpace
from endcap.core.planner import (
    BlockerSpan,
    PlanError,
    PlanParams,
    already_optimal,
    choose_attempt,
    make_plan,
    plan_tier,
    validate_plan,
)

CLUSTER = 1024 * 1024
TOTAL = 10_000


def volume(total: int = TOTAL) -> VolumeInfo:
    return VolumeInfo(
        mount_point="D:\\",
        device_path="\\\\.\\D:",
        label="T",
        filesystem="NTFS",
        cluster_size=CLUSTER,
        total_clusters=total,
        free_clusters=0,
    )


def file_with(runs: list[tuple[int, int, int]], total: int = TOTAL) -> FileInfo:
    return FileInfo.build(
        path="D:\\big.bin",
        mount_point="D:\\",
        device_path="\\\\.\\D:",
        size_bytes=sum(c for _, _, c in runs) * CLUSTER,
        cluster_size=CLUSTER,
        runs=tuple(FileRun(*r) for r in runs),
        volume_clusters=total,
    )


def free(*spans: tuple[int, int], total: int = TOTAL) -> FreeSpace:
    return FreeSpace([Extent(a, b) for a, b in spans], total)


def params(**kwargs) -> PlanParams:
    base = dict(
        balanced_window_min=0,
        compact_window_min=0,
        compact_min_piece=CLUSTER,
        reserve_min=0,
        reserve_ratio=0.0,
        max_segments=4,
    )
    base.update(kwargs)
    return PlanParams(**base)


# --------------------------------------------------------------------------
# 保守
# --------------------------------------------------------------------------


def test_safe_requires_contiguous_tail():
    f = file_with([(0, 100, 100), (100, 300, 100)])
    space = free((5000, 5000))
    plan = plan_tier(volume(), f, space, Tier.SAFE, params())
    assert plan.feasible
    assert plan.target_lcn == TOTAL - 200
    assert plan.segments_after == 1
    assert plan.distance_after == 0
    assert len(plan.ops) == 1
    assert plan.ops[0].count == 200


def test_safe_infeasible_when_tail_split():
    f = file_with([(0, 100, 100), (100, 300, 100)])
    space = free((9000, 100), (9900, 100))
    plan = plan_tier(volume(), f, space, Tier.SAFE, params())
    assert not plan.feasible
    assert "不是完整空闲" in plan.reason


def test_safe_reports_when_file_itself_blocks_tail():
    f = file_with([(0, 9800, 200)])
    space = free((100, 900))
    plan = plan_tier(volume(), f, space, Tier.SAFE, params())
    assert not plan.feasible
    assert "自己" in plan.reason


# --------------------------------------------------------------------------
# 均衡
# --------------------------------------------------------------------------


def test_balanced_picks_closest_to_tail_in_window():
    f = file_with([(0, 100, 200)])
    space = free((9100, 300), (9600, 400))
    plan = plan_tier(volume(), f, space, Tier.BALANCED, params(balanced_window_ratio=0.1))
    assert plan.feasible
    assert plan.target_lcn == 9800  # 取靠尾空闲段的右端
    assert plan.distance_after == 0


def test_balanced_respects_window():
    f = file_with([(0, 100, 200)])
    space = free((9600, 100))
    plan = plan_tier(volume(), f, space, Tier.BALANCED, params(balanced_window_ratio=0.05))
    assert not plan.feasible
    assert "装不下" in plan.reason


# --------------------------------------------------------------------------
# 紧凑
# --------------------------------------------------------------------------


def test_compact_splits_within_limit():
    f = file_with([(0, 100, 40), (40, 300, 40), (80, 500, 40), (120, 700, 40), (160, 900, 40)])
    space = free((7600, 60), (7700, 60), (7800, 60), (7900, 60), (8000, 60))
    plan = plan_tier(volume(), f, space, Tier.COMPACT, params(compact_window_ratio=0.25))
    assert plan.feasible
    assert plan.segments_after <= 4
    assert plan.segments_after < f.run_count
    # 目标 VCN 覆盖必须连续
    assert sum(op.count for op in plan.ops) == f.allocated_clusters
    assert [op.vcn for op in plan.ops] == [0, 60, 120, 180]


def test_compact_rejects_when_not_better():
    f = file_with([(0, 9500, 50), (50, 9700, 50)])
    space = free((9000, 40), (9100, 40), (9200, 40))
    plan = plan_tier(volume(), f, space, Tier.COMPACT, params(compact_window_ratio=0.25))
    assert not plan.feasible
    assert "白搬" in plan.reason


def test_compact_rejects_sparse():
    f = FileInfo.build(
        path="D:\\s.bin",
        mount_point="D:\\",
        device_path="\\\\.\\D:",
        size_bytes=200 * CLUSTER,
        cluster_size=CLUSTER,
        runs=(FileRun(0, 100, 100), FileRun(200, 300, 100)),
        has_sparse=True,
        volume_clusters=TOTAL,
    )
    space = free((7600, 60), (7700, 60), (7800, 60), (7900, 60))
    plan = plan_tier(volume(), f, space, Tier.COMPACT, params(compact_window_ratio=0.25))
    assert not plan.feasible
    assert "稀疏" in plan.reason


# --------------------------------------------------------------------------
# 清场
# --------------------------------------------------------------------------


def _clear_fixture():
    f = file_with([(0, 100, 200)])  # 目标在卷首
    space = free((500, 1000), (5000, 1000), (9850, 50), (9930, 70))
    blockers = (
        BlockerSpan("D:\\b.bin", (FileRun(0, 9800, 50),)),
        BlockerSpan("D:\\c.bin", (FileRun(0, 9900, 30),)),
    )
    return f, space, blockers


def test_clear_moves_blockers_then_target():
    f, space, blockers = _clear_fixture()
    plan = plan_tier(volume(), f, space, Tier.CLEAR, params(), blockers)
    assert plan.feasible
    assert plan.target_lcn == TOTAL - 200
    assert plan.segments_after == 1
    assert plan.blockers == ("D:\\b.bin", "D:\\c.bin")
    assert plan.ops[-1].role == "target"
    assert all(op.role == "blocker" for op in plan.ops[:-1])
    assert plan.ops[-1].dst_lcn == TOTAL - 200
    # 清场额外搬运量 = 80 簇
    assert plan.blocker_bytes == 80 * CLUSTER


def test_clear_requires_scan():
    f, space, _ = _clear_fixture()
    plan = plan_tier(volume(), f, space, Tier.CLEAR, params(), None)
    assert not plan.feasible
    assert "扫描" in plan.reason


def test_clear_refuses_when_target_overlaps_window():
    f = file_with([(0, 9900, 100)])
    space = free((500, 1000), (9950, 50))
    blockers = (BlockerSpan("D:\\b.bin", (FileRun(0, 9950, 50),)),)
    plan = plan_tier(volume(), f, space, Tier.CLEAR, params(), blockers)
    assert not plan.feasible
    assert "自己" in plan.reason


# --------------------------------------------------------------------------
# 自动选择
# --------------------------------------------------------------------------


def _attempt(tier: Tier, feasible: bool, *, blockers: int = 0, blocker_bytes: int = 0, seg: int = 1):
    return TierPlan(
        tier=tier,
        feasible=feasible,
        blockers=tuple(f"b{i}" for i in range(blockers)),
        blocker_bytes=blocker_bytes,
        segments_after=seg,
    )


def test_auto_prefers_safe_over_everything():
    attempts = {
        Tier.SAFE: _attempt(Tier.SAFE, True),
        Tier.BALANCED: _attempt(Tier.BALANCED, True),
        Tier.COMPACT: _attempt(Tier.COMPACT, True, seg=3),
        Tier.CLEAR: _attempt(Tier.CLEAR, True, blockers=2, blocker_bytes=1024),
    }
    tier, _ = choose_attempt(attempts, Tier.AUTO, params())
    assert tier is Tier.SAFE


def test_auto_prefers_small_clear_over_compact():
    attempts = {
        Tier.SAFE: _attempt(Tier.SAFE, False),
        Tier.BALANCED: _attempt(Tier.BALANCED, False),
        Tier.COMPACT: _attempt(Tier.COMPACT, True, seg=3),
        Tier.CLEAR: _attempt(Tier.CLEAR, True, blockers=2, blocker_bytes=1024, seg=1),
    }
    tier, _ = choose_attempt(attempts, Tier.AUTO, params(auto_clear_max_bytes=2 * 1024))
    assert tier is Tier.CLEAR


def test_auto_avoids_expensive_clear():
    attempts = {
        Tier.SAFE: _attempt(Tier.SAFE, False),
        Tier.BALANCED: _attempt(Tier.BALANCED, False),
        Tier.COMPACT: _attempt(Tier.COMPACT, True, seg=3),
        Tier.CLEAR: _attempt(Tier.CLEAR, True, blockers=8, blocker_bytes=10 * 1024, seg=1),
    }
    tier, _ = choose_attempt(attempts, Tier.AUTO, params(auto_clear_max_bytes=2 * 1024, auto_clear_max_files=3))
    assert tier is Tier.COMPACT


def test_explicit_tier_is_not_silently_replaced():
    attempts = {
        Tier.SAFE: _attempt(Tier.SAFE, False),
        Tier.BALANCED: _attempt(Tier.BALANCED, True),
    }
    tier, plan = choose_attempt(attempts, Tier.SAFE, params())
    assert tier is Tier.SAFE
    assert plan is not None and not plan.feasible


# --------------------------------------------------------------------------
# 自检
# --------------------------------------------------------------------------


def test_validate_rejects_overlapping_destinations():
    f = file_with([(0, 100, 10)])
    space = free((900, 100))
    ops = (
        MoveOp("D:\\big.bin", 0, 5, 900, "target", 100),
        MoveOp("D:\\big.bin", 5, 5, 902, "target", 105),
    )
    with pytest.raises(PlanError, match="重叠"):
        validate_plan(volume(), f, ops, space)


def test_validate_rejects_incomplete_vcn_coverage():
    f = file_with([(0, 100, 10)])
    space = free((900, 100))
    ops = (MoveOp("D:\\big.bin", 0, 5, 900, "target", 100),)
    with pytest.raises(PlanError, match="VCN 覆盖"):
        validate_plan(volume(), f, ops, space)


def test_validate_rejects_occupied_destination():
    f = file_with([(0, 100, 10)])
    space = free((900, 50))
    ops = (MoveOp("D:\\big.bin", 0, 20, 940, "target", 100),)
    with pytest.raises(PlanError, match="不是空闲"):
        validate_plan(volume(), f, ops, space)


def test_make_plan_rejects_infeasible():
    tier_plan = TierPlan(tier=Tier.SAFE, feasible=False, reason="没有空间")
    with pytest.raises(PlanError):
        make_plan(volume(), file_with([(0, 100, 10)]), tier_plan, free((900, 100)))


def test_already_optimal():
    f = file_with([(0, TOTAL - 200, 200)])
    assert already_optimal(f, volume())
    f2 = file_with([(0, 100, 200)])
    assert not already_optimal(f2, volume())
