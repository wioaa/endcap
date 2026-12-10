# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""自由空间索引与区间集合。

规划只需要回答四个问题，全部围绕"这一段是不是空的"：

1. 卷尾有没有一段够大的空闲（且紧贴卷尾）？
2. 尾部窗口里最靠尾的整段空闲在哪？
3. 尾部窗口里能不能凑出 ≤N 段？
4. 挡路的文件搬走时，前面哪儿有地方放？

``FreeSpace`` 把这些做成有序区间上的二分查询，而不是每次重建集合 ——
旧项目用 ``is_free`` 每个文件重建一次 ``IntervalSet``，在几十万文件的卷上
是 O(文件数 × 段数)。
"""

from __future__ import annotations

import bisect
from typing import Iterable

from ..contract.models import Extent, merge_extents

__all__ = ["FreeSpace", "IntervalSet"]


class IntervalSet:
    """不可重叠的区间集合（合并后有序）。用于"这些簇不许碰"。"""

    __slots__ = ("_items", "_starts")

    def __init__(self, extents: Iterable[Extent] = ()) -> None:
        self._items = merge_extents(extents)
        self._starts = [e.start for e in self._items]

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self):
        return iter(self._items)

    @property
    def items(self) -> tuple[Extent, ...]:
        return tuple(self._items)

    def add(self, ext: Extent) -> None:
        if ext.length > 0:
            self._items = merge_extents([*self._items, ext])
            self._starts = [e.start for e in self._items]

    def add_many(self, extents: Iterable[Extent]) -> None:
        self._items = merge_extents([*self._items, *extents])
        self._starts = [e.start for e in self._items]

    def overlaps(self, ext: Extent) -> bool:
        if ext.length <= 0:
            return False
        i = bisect.bisect_left(self._starts, ext.start)
        if i > 0 and self._items[i - 1].end > ext.start:
            return True
        return i < len(self._items) and self._items[i].start < ext.end

    def overlapping(self, ext: Extent) -> list[Extent]:
        if ext.length <= 0:
            return []
        i = bisect.bisect_left(self._starts, ext.start)
        if i > 0 and self._items[i - 1].end > ext.start:
            i -= 1
        out: list[Extent] = []
        while i < len(self._items) and self._items[i].start < ext.end:
            if self._items[i].end > ext.start:
                out.append(self._items[i])
            i += 1
        return out


class FreeSpace:
    """卷上空闲簇的有序区间集合。``items`` 保证互不重叠、按起点升序。"""

    __slots__ = ("_items", "_starts", "total_clusters")

    def __init__(self, extents: Iterable[Extent], total_clusters: int) -> None:
        self.total_clusters = int(total_clusters)
        self._items = merge_extents(
            Extent(max(0, e.start), min(e.length, max(0, self.total_clusters - e.start)))
            for e in extents
            if e.length > 0 and e.start < self.total_clusters
        )
        self._starts = [e.start for e in self._items]

    # -- 基本 -------------------------------------------------------------

    @property
    def items(self) -> tuple[Extent, ...]:
        return tuple(self._items)

    @property
    def free_clusters(self) -> int:
        return sum(e.length for e in self._items)

    def add(self, ext: Extent) -> None:
        """把一段重新标记为空闲（模拟"搬走之后源区腾出来"）。"""
        if ext.length <= 0:
            return
        self._items = merge_extents([*self._items, ext])
        self._starts = [e.start for e in self._items]

    def copy(self) -> "FreeSpace":
        fs = FreeSpace((), self.total_clusters)
        fs._items = list(self._items)
        fs._starts = list(self._starts)
        return fs

    def is_free(self, start: int, length: int) -> bool:
        if length <= 0:
            return True
        ext = Extent(start, length)
        i = bisect.bisect_right(self._starts, start) - 1
        return i >= 0 and self._items[i].covers(ext)

    def extent_containing(self, lcn: int) -> Extent | None:
        i = bisect.bisect_right(self._starts, lcn) - 1
        if i >= 0 and self._items[i].contains(lcn):
            return self._items[i]
        return None

    def take(self, start: int, length: int) -> bool:
        """从空闲集合里扣掉一段（用于"这个落点已经许出去了"）。"""
        if not self.is_free(start, length):
            return False
        target = Extent(start, length)
        i = bisect.bisect_right(self._starts, start) - 1
        cur = self._items[i]
        pieces: list[Extent] = []
        if cur.start < target.start:
            pieces.append(Extent(cur.start, target.start - cur.start))
        if cur.end > target.end:
            pieces.append(Extent(target.end, cur.end - target.end))
        self._items[i : i + 1] = pieces
        self._starts[i : i + 1] = [e.start for e in pieces]
        return True

    # -- 查询 -------------------------------------------------------------

    def runs(self, min_len: int = 1, *, window: Extent | None = None) -> list[Extent]:
        """返回长度 ≥ ``min_len`` 的空闲区间；``window`` 会被裁剪到窗口内。"""
        lo = 0 if window is None else window.start
        hi = self.total_clusters if window is None else window.end
        out: list[Extent] = []
        for e in self._overlapping(lo, hi):
            a, b = max(e.start, lo), min(e.end, hi)
            if b - a >= min_len:
                out.append(Extent(a, b - a))
        return out

    def tail_hugging(self, need: int) -> Extent | None:
        """紧贴卷尾、且装得下 ``need`` 的那一段。没有就返回 ``None``。"""
        start = self.total_clusters - need
        if start < 0:
            return None
        ext = self.extent_containing(start)
        if ext is not None and ext.end == self.total_clusters:
            return Extent(start, need)
        return None

    def closest_to_tail(self, need: int, *, window: Extent | None = None) -> Extent | None:
        """在窗口内选"落点最靠尾"的整段空闲。

        落点取空闲段的**末尾**（``[end-need, end)``）：同样一段空间，贴着
        它的右端放，离卷尾更近；文件之后要扩容时左边还留着余量。
        """
        best: Extent | None = None
        for e in self.runs(need, window=window):
            dst = Extent(e.end - need, need)
            if best is None or dst.start > best.start:
                best = dst
        return best

    def largest(self, count: int, *, min_len: int = 1, window: Extent | None = None) -> list[Extent]:
        cands = self.runs(min_len, window=window)
        cands.sort(key=lambda e: (-e.length, e.start))
        return cands[:count]

    def first_fit(self, need: int, *, min_start: int = 0, max_start: int | None = None) -> Extent | None:
        """在 ``[min_start, max_start)`` 范围内找第一段够大的空闲（从头放）。"""
        for e in self._items:
            if e.end <= min_start:
                continue
            if max_start is not None and e.start + need > max_start:
                break
            start = max(e.start, min_start)
            if e.end - start >= need:
                return Extent(start, need)
        return None

    def free_outside(self, window: Extent) -> "FreeSpace":
        fs = FreeSpace((), self.total_clusters)
        out: list[Extent] = []
        for e in self._items:
            if e.end <= window.start or e.start >= window.end:
                out.append(e)
                continue
            if e.start < window.start:
                out.append(Extent(e.start, window.start - e.start))
            if e.end > window.end:
                out.append(Extent(window.end, e.end - window.end))
        fs._items = out
        fs._starts = [e.start for e in out]
        return fs

    def _overlapping(self, start: int, end: int) -> list[Extent]:
        if end <= start:
            return []
        i = bisect.bisect_left(self._starts, start)
        if i > 0 and self._items[i - 1].end > start:
            i -= 1
        out: list[Extent] = []
        while i < len(self._items) and self._items[i].start < end:
            out.append(self._items[i])
            i += 1
        return out

    def __repr__(self) -> str:  # pragma: no cover
        return f"FreeSpace({len(self._items)} 段, 空 {self.free_clusters} 簇)"
