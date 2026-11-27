"""卷位图 → 空闲区间 / 占用采样。"""

from __future__ import annotations

from endingdisk.contract.models import Extent
from endingdisk.core.bitmap import free_runs, occupancy_buckets
from endingdisk.core.win32 import VolumeBitmap


def make_bitmap(used: list[tuple[int, int]], total: int, offset: int = 0) -> VolumeBitmap:
    bits = bytearray((total + 7) // 8)
    for start, length in used:
        for lba in range(start, start + length):
            idx = lba - offset
            if 0 <= idx < total:
                bits[idx >> 3] |= 1 << (idx & 7)
    return VolumeBitmap(
        offset=offset,
        bits=bytes(bits),
        total_clusters=total,
        free_clusters=total - sum(length for _, length in used),
    )


def test_all_free():
    bm = make_bitmap([], 64)
    assert free_runs(bm) == [Extent(0, 64)]


def test_free_runs_with_mixed_bytes():
    bm = make_bitmap([(0, 5), (10, 2)], 40)
    runs = free_runs(bm)
    assert runs[0] == Extent(5, 5)
    assert runs[1] == Extent(12, 28)


def test_free_runs_merges_across_byte_boundary():
    bm = make_bitmap([(6, 2)], 32)  # 跨 0/1 字节边界
    assert free_runs(bm) == [Extent(0, 6), Extent(8, 24)]


def test_free_runs_clips_padding_bits():
    bm = make_bitmap([(29, 1)], 30)
    runs = free_runs(bm)
    assert runs == [Extent(0, 29)]
    assert sum(e.length for e in runs) == 29


def test_free_runs_respects_offset():
    bm = make_bitmap([(100, 2)], total=10, offset=100)
    assert free_runs(bm) == [Extent(102, 8)]


def test_occupancy_buckets():
    bm = make_bitmap([(0, 50)], 100)
    runs = free_runs(bm)
    occ = occupancy_buckets(100, runs, buckets=2)
    assert occ == [1.0, 0.0]
    occ4 = occupancy_buckets(100, runs, buckets=4)
    assert occ4[0] == 1.0 and occ4[1] == 1.0
    assert occ4[2] == 0.0 and occ4[3] == 0.0
