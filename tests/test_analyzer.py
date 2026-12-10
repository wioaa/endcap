# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""分析编排：注入合成位图，验证"探测 → 规划 → 选档"的接线。"""

from __future__ import annotations

import pytest

from endcap.contract.models import FileInfo, FileRun, VolumeInfo
from endcap.core.analyzer import AnalysisError, Analyzer
from endcap.core.planner import PlanParams
from endcap.core.win32 import VolumeBitmap, Win32Error

CLUSTER = 1024 * 1024
TOTAL = 10_000


def make_bitmap(used: list[tuple[int, int]], total: int = TOTAL) -> VolumeBitmap:
    bits = bytearray((total + 7) // 8)
    for start, length in used:
        for lba in range(start, start + length):
            bits[lba >> 3] |= 1 << (lba & 7)
    return VolumeBitmap(0, bytes(bits), total, total - sum(n for _, n in used))


def make_volume(fs: str = "NTFS") -> VolumeInfo:
    return VolumeInfo("D:\\", "\\\\.\\D:", "T", fs, CLUSTER, TOTAL, 0)


def make_file() -> FileInfo:
    return FileInfo.build(
        path="D:\\big.bin",
        mount_point="D:\\",
        device_path="\\\\.\\D:",
        size_bytes=200 * CLUSTER,
        cluster_size=CLUSTER,
        runs=(FileRun(0, 100, 200),),
        volume_clusters=TOTAL,
    )


def params() -> PlanParams:
    return PlanParams(
        balanced_window_min=0,
        compact_window_min=0,
        compact_min_piece=CLUSTER,
        reserve_min=0,
        reserve_ratio=0.0,
    )


def test_analyzer_selects_safe_on_clean_tail():
    volume = make_volume()
    file = make_file()
    bitmap = make_bitmap([(0, 100), (100, 300)])
    analyzer = Analyzer(
        bitmap_reader=lambda device, hint: bitmap,
        probe=lambda path: (file, volume),
    )
    analysis = analyzer.analyze("D:\\big.bin", params=params())
    assert analysis.chosen_tier.value == "safe"
    assert analysis.plan is not None
    assert analysis.plan.target_lcn == TOTAL - 200
    assert analysis.blockers is None  # 保守能成，不该去扫卷尾
    assert analysis.volume.free_clusters == bitmap.free_clusters


def test_analyzer_requires_admin_when_bitmap_fails():
    volume = make_volume()
    file = make_file()

    def boom(device, hint):
        raise Win32Error("打开卷失败", winerror=5)

    analyzer = Analyzer(bitmap_reader=boom, probe=lambda path: (file, volume))
    with pytest.raises(AnalysisError) as exc:
        analyzer.analyze("D:\\big.bin", params=params())
    assert exc.value.needs_admin is True


def test_analyzer_rejects_non_ntfs():
    volume = make_volume(fs="exFAT")
    file = make_file()
    analyzer = Analyzer(
        bitmap_reader=lambda d, h: make_bitmap([]),
        probe=lambda path: (file, volume),
    )
    with pytest.raises(AnalysisError, match="NTFS"):
        analyzer.analyze("D:\\big.bin", params=params())
