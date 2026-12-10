# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""契约层测试：单位、区间合并、派生指标。"""

from __future__ import annotations

import pytest

from endcap.contract.models import (
    Extent,
    FileInfo,
    FileRun,
    MoveOp,
    Plan,
    Tier,
    merge_extents,
)


def test_extent_rejects_negative():
    with pytest.raises(ValueError):
        Extent(-1, 10)
    with pytest.raises(ValueError):
        Extent(10, -1)
    with pytest.raises(ValueError):
        Extent(10, 0)


def test_merge_extents_merges_adjacent_and_overlapping():
    merged = merge_extents([Extent(0, 10), Extent(10, 5), Extent(20, 3), Extent(22, 5)])
    assert merged == [Extent(0, 15), Extent(20, 7)]


def test_file_info_derived_metrics():
    runs = (FileRun(0, 100, 10), FileRun(10, 200, 10), FileRun(20, 260, 10))
    f = FileInfo.build(
        path="D:\\a.bin",
        mount_point="D:\\",
        device_path="\\\\.\\D:",
        size_bytes=30 * 4096,
        cluster_size=4096,
        runs=runs,
        volume_clusters=1000,
    )
    assert f.run_count == 3
    assert f.allocated_clusters == 30
    assert f.first_lcn == 100 and f.last_lcn == 270
    assert f.span_clusters == 170
    assert f.gap_clusters == 140
    assert f.largest_run == 10
    assert f.distance_to_tail == 730
    assert 0.8 < f.frag_ratio < 0.83


def test_file_needed_clusters_rounds_up():
    f = FileInfo.build(
        path="x",
        mount_point="D:\\",
        device_path="\\\\.\\D:",
        size_bytes=4097,
        cluster_size=4096,
        runs=(FileRun(0, 10, 2),),
        volume_clusters=100,
    )
    assert f.needed_clusters == 2  # 4097 字节占 2 簇


def test_plan_hash_stable_and_content_sensitive():
    vol = None
    f = FileInfo.build(
        path="x",
        mount_point="D:\\",
        device_path="\\\\.\\D:",
        size_bytes=2 * 4096,
        cluster_size=4096,
        runs=(FileRun(0, 10, 2),),
        volume_clusters=100,
    )
    from endcap.contract.models import VolumeInfo

    vol = VolumeInfo("D:\\", "\\\\.\\D:", "", "NTFS", 4096, 100, 50)
    plan = Plan(
        volume=vol,
        file=f,
        tier=Tier.SAFE,
        ops=(MoveOp("x", 0, 2, 90, "target", 10),),
        segments_after=1,
        target_lcn=90,
        target_span=2,
        distance_after=8,
        after_runs=(Extent(90, 2),),
    )
    assert plan.plan_hash == plan.plan_hash
    other = Plan(
        volume=vol,
        file=f,
        tier=Tier.SAFE,
        ops=(MoveOp("x", 0, 2, 80, "target", 10),),
        segments_after=1,
        target_lcn=80,
        target_span=2,
        distance_after=18,
        after_runs=(Extent(80, 2),),
    )
    assert plan.plan_hash != other.plan_hash
