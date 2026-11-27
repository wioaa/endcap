"""卷位图 → 空闲区间。

NTFS 的 ``$Bitmap`` 语义：1 = 已分配，0 = 空闲。``FSCTL_GET_VOLUME_BITMAP``
返回的就是这张表。规划层只关心"哪段是 0"，所以这里把它压成有序区间。

性能取舍：位图是每簇一位，4 KiB 簇的 4 TiB 卷就是 128 MiB。逐位 Python
循环要几十秒，所以按**字节**跳：``0x00``（整字节空闲）只延长当前区间，
``0xFF``（整字节占用）直接截断，只有混合字节才逐位看。真实卷上空闲区
通常是成片的，这条快路径能吃掉 99% 的字节。
"""

from __future__ import annotations

from ..contract.models import Extent
from .win32 import VolumeBitmap

__all__ = ["free_runs", "occupancy_buckets", "count_free"]


def free_runs(bitmap: VolumeBitmap) -> list[Extent]:
    data = bitmap.bits
    total = bitmap.total_clusters
    offset = bitmap.offset
    out: list[Extent] = []
    run_start: int | None = None

    for byte_index, byte in enumerate(data):
        base = offset + byte_index * 8
        if base >= offset + total:
            break
        if byte == 0x00:
            if run_start is None:
                run_start = base
            continue
        if byte == 0xFF:
            if run_start is not None:
                out.append(Extent(run_start, base - run_start))
                run_start = None
            continue

        # 混合字节：逐位。位序是低地址在低位。
        for bit in range(8):
            lba = base + bit
            if lba >= offset + total:
                break
            free = not (byte & (1 << bit))
            if free and run_start is None:
                run_start = lba
            elif not free and run_start is not None:
                out.append(Extent(run_start, lba - run_start))
                run_start = None

    if run_start is not None:
        end = min(offset + total, offset + len(data) * 8)
        if end > run_start:
            out.append(Extent(run_start, end - run_start))

    # 相邻区间合并：混合字节与整字节的边界会产生首尾相接的两段。
    merged: list[Extent] = []
    for ext in out:
        if merged and merged[-1].end == ext.start:
            merged[-1] = Extent(merged[-1].start, merged[-1].length + ext.length)
        else:
            merged.append(ext)
    return merged


def count_free(bitmap: VolumeBitmap) -> int:
    return sum(e.length for e in free_runs(bitmap))


def occupancy_buckets(
    total_clusters: int,
    free: list[Extent] | tuple[Extent, ...],
    buckets: int = 480,
) -> list[float]:
    """把卷压成 ``buckets`` 个采样桶，返回每桶的**已用比例**（0~1）。

    用于画图，不用于规划。按空闲区间覆盖量反推已用：比逐簇读位图快两个
    数量级，而且画图不需要簇级精度。
    """
    if total_clusters <= 0 or buckets <= 0:
        return []
    width = total_clusters / buckets
    free_counts = [0.0] * buckets
    for ext in free:
        start = max(0, ext.start)
        end = min(total_clusters, ext.end)
        if end <= start:
            continue
        first = int(start // width)
        last = int((end - 1) // width)
        if first == last:
            free_counts[first] += end - start
            continue
        free_counts[first] += (first + 1) * width - start
        for b in range(first + 1, last):
            free_counts[b] += width
        free_counts[last] += end - last * width
    return [max(0.0, min(1.0, 1.0 - free_counts[b] / width)) for b in range(buckets)]
