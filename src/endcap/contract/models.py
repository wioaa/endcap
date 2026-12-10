# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""契约层：内核与界面共享的全部数据模型。

三条约束（照抄旧项目踩出来的结论）：

1. 全部 ``frozen``。规划结果会被工作线程与界面同时读，可变共享状态就是竞态。
2. 单位只有一种 —— **簇**。字节只在派生属性里出现。混用 sector / cluster /
   byte 是上一代差 8 倍越界的来源。
3. 可序列化。计划要能落盘做审计，``plan_hash`` 只由内容决定。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Sequence

__all__ = [
    "Candidate",
    "Extent",
    "FindRules",
    "FileRun",
    "FileInfo",
    "MoveOp",
    "Plan",
    "Tier",
    "TierPlan",
    "VolumeInfo",
    "merge_extents",
    "normalize_extents",
    "TIER_LABELS",
    "TIER_BLURBS",
]


# --------------------------------------------------------------------------
# 区间
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, order=True)
class Extent:
    """一段连续簇区间 ``[start, start+length)``。"""

    start: int
    length: int

    def __post_init__(self) -> None:
        if self.start < 0:
            raise ValueError(f"extent start 不能为负: {self.start}")
        if self.length < 0:
            raise ValueError(f"extent length 不能为负: {self.length}")
        if self.length == 0 and self.start != 0:
            raise ValueError("空 extent 只能用 start=0,length=0")

    @property
    def end(self) -> int:
        return self.start + self.length

    @property
    def is_empty(self) -> bool:
        return self.length == 0

    def overlaps(self, other: "Extent") -> bool:
        if self.is_empty or other.is_empty:
            return False
        return self.start < other.end and other.start < self.end

    def contains(self, lba: int) -> bool:
        return self.start <= lba < self.end

    def covers(self, other: "Extent") -> bool:
        return other.is_empty or (self.start <= other.start and self.end >= other.end)

    def adjacent(self, other: "Extent") -> bool:
        if self.is_empty or other.is_empty:
            return False
        return self.end == other.start or other.end == self.start

    def merged_with(self, other: "Extent") -> "Extent":
        if not (self.adjacent(other) or self.overlaps(other)):
            raise ValueError(f"区间不相接: {self} / {other}")
        lo, hi = min(self.start, other.start), max(self.end, other.end)
        return Extent(lo, hi - lo)

    def intersection(self, other: "Extent") -> "Extent | None":
        lo = max(self.start, other.start)
        hi = min(self.end, other.end)
        return Extent(lo, hi - lo) if hi > lo else None

    def to_dict(self) -> dict[str, int]:
        return {"start": self.start, "length": self.length}

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Extent":
        return cls(int(raw["start"]), int(raw["length"]))

    def __str__(self) -> str:  # pragma: no cover - 日志可读性
        return f"[{self.start}, {self.end})"


def merge_extents(extents: Iterable[Extent]) -> list[Extent]:
    """合并重叠/相邻区间，按起点升序。重叠视为可合并而非报错。"""
    items = [e for e in extents if not e.is_empty]
    if not items:
        return []
    items.sort(key=lambda e: (e.start, e.end))
    out = [items[0]]
    for cur in items[1:]:
        last = out[-1]
        if cur.start <= last.end:
            out[-1] = Extent(last.start, max(last.end, cur.end) - last.start)
        else:
            out.append(cur)
    return out


def normalize_extents(extents: Iterable[Extent]) -> tuple[Extent, ...]:
    return tuple(merge_extents(extents))


# --------------------------------------------------------------------------
# 卷与文件
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class VolumeInfo:
    mount_point: str          # "D:\\"
    device_path: str          # "\\\\.\\D:"
    label: str
    filesystem: str
    cluster_size: int
    total_clusters: int
    free_clusters: int
    is_system: bool = False
    removable: bool = False
    note: str = ""

    @property
    def letter(self) -> str:
        mp = self.mount_point.rstrip("\\/")
        return mp if len(mp) <= 2 else self.mount_point

    @property
    def total_bytes(self) -> int:
        return self.total_clusters * self.cluster_size

    @property
    def free_bytes(self) -> int:
        return self.free_clusters * self.cluster_size

    @property
    def supports_move(self) -> bool:
        return self.filesystem.upper() == "NTFS"

    def to_dict(self) -> dict[str, Any]:
        return {
            "mount_point": self.mount_point,
            "device_path": self.device_path,
            "label": self.label,
            "filesystem": self.filesystem,
            "cluster_size": self.cluster_size,
            "total_clusters": self.total_clusters,
            "free_clusters": self.free_clusters,
            "is_system": self.is_system,
            "removable": self.removable,
        }


@dataclass(frozen=True, slots=True)
class FileRun:
    """文件的一段已分配簇。``vcn`` 是文件内逻辑簇号，``lcn`` 是卷内物理簇号。"""

    vcn: int
    lcn: int
    count: int

    @property
    def extent(self) -> Extent:
        return Extent(self.lcn, self.count)

    @property
    def vcn_end(self) -> int:
        return self.vcn + self.count


@dataclass(frozen=True, slots=True)
class FileInfo:
    """一个文件在盘上的真实布局。

    派生指标在 :meth:`build` 里一次算好并冻结，避免界面与规划器各算一遍
    得出两个数（旧项目在 ``to_dict`` 上吃过这个亏）。
    """

    path: str
    mount_point: str
    device_path: str
    size_bytes: int
    cluster_size: int
    runs: tuple[FileRun, ...]
    attributes: int = 0
    mtime_ns: int = 0
    has_sparse: bool = False
    #: 卷总簇数，用来算「离卷尾多远」
    volume_clusters: int = 0

    # -- 派生（构造时算好） ------------------------------------------------
    allocated_clusters: int = 0
    run_count: int = 0
    first_lcn: int = 0
    last_lcn: int = 0
    span_clusters: int = 0
    gap_clusters: int = 0
    largest_run: int = 0
    frag_ratio: float = 0.0

    @classmethod
    def build(
        cls,
        *,
        path: str,
        mount_point: str,
        device_path: str,
        size_bytes: int,
        cluster_size: int,
        runs: Sequence[FileRun],
        attributes: int = 0,
        mtime_ns: int = 0,
        has_sparse: bool = False,
        volume_clusters: int = 0,
    ) -> "FileInfo":
        allocated = tuple(r for r in runs if r.count > 0)
        clusters = sum(r.count for r in allocated)
        if allocated:
            first = min(r.lcn for r in allocated)
            last = max(r.lcn + r.count for r in allocated)
        else:
            first = last = 0
        span = last - first
        gap = max(0, span - clusters)
        largest = max((r.count for r in allocated), default=0)
        return cls(
            path=path,
            mount_point=mount_point,
            device_path=device_path,
            size_bytes=size_bytes,
            cluster_size=cluster_size,
            runs=allocated,
            attributes=attributes,
            mtime_ns=mtime_ns,
            has_sparse=has_sparse,
            volume_clusters=volume_clusters,
            allocated_clusters=clusters,
            run_count=len(allocated),
            first_lcn=first,
            last_lcn=last,
            span_clusters=span,
            gap_clusters=gap,
            largest_run=largest,
            frag_ratio=(gap / span) if span else 0.0,
        )

    @property
    def size_mib(self) -> float:
        return self.size_bytes / (1024 * 1024)

    @property
    def needed_clusters(self) -> int:
        """搬这个文件需要多少连续簇。按簇向上取整 —— 文件尾簇也算一整簇。"""
        if self.cluster_size <= 0:
            return 0
        return (self.size_bytes + self.cluster_size - 1) // self.cluster_size

    @property
    def distance_to_tail(self) -> int:
        """最后一个簇离卷尾还有多少簇。0 = 已经贴尾。"""
        if not self.volume_clusters:
            return 0
        return max(0, self.volume_clusters - self.last_lcn)

    @property
    def tail_gap_bytes(self) -> int:
        return self.distance_to_tail * self.cluster_size

    def extent_map(self) -> tuple[Extent, ...]:
        return tuple(r.extent for r in self.runs)

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "size_bytes": self.size_bytes,
            "cluster_size": self.cluster_size,
            "runs": [[r.vcn, r.lcn, r.count] for r in self.runs],
            "run_count": self.run_count,
            "frag_ratio": round(self.frag_ratio, 6),
        }


# --------------------------------------------------------------------------
# 档位
# --------------------------------------------------------------------------


class Tier(str, Enum):
    """四个档位，按「为了贴尾愿意付出多少」递进。

    档位不是"力度"，是**接受什么代价**：

    * ``SAFE``     不改动任何其它文件，要求卷尾本来就有整段空间；
    * ``BALANCED`` 仍只动目标文件，允许落点在尾部窗口内、不紧贴卷尾；
    * ``COMPACT``  接受把文件拆成最多 N 段，换取"整体更靠尾、段数更少"；
    * ``CLEAR``    接受先把挡路文件挪走，只为在绝对卷尾腾出一整段。

    自动档位按 ``SAFE → BALANCED → COMPACT → CLEAR`` 取第一个可行的 ——
    这个顺序就是"从少打扰到多打扰"，不是按效果排的。
    """

    AUTO = "auto"
    SAFE = "safe"
    BALANCED = "balanced"
    COMPACT = "compact"
    CLEAR = "clear"


TIER_LABELS: dict[Tier, str] = {
    Tier.AUTO: "自动",
    Tier.SAFE: "保守",
    Tier.BALANCED: "均衡",
    Tier.COMPACT: "紧凑",
    Tier.CLEAR: "清场",
}

TIER_BLURBS: dict[Tier, str] = {
    Tier.AUTO: "按代价从小到大自动挑",
    Tier.SAFE: "卷尾已有整段空闲才动手",
    Tier.BALANCED: "尾部窗口内找最靠尾的整段",
    Tier.COMPACT: "拆成几段，不碰其它文件",
    Tier.CLEAR: "先挪挡路的，再整段贴尾",
}


# --------------------------------------------------------------------------
# 计划
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MoveOp:
    """一次 ``FSCTL_MOVE_FILE``：把文件 VCN ``[vcn, vcn+count)`` 搬到 ``dst_lcn``。"""

    path: str
    vcn: int
    count: int
    dst_lcn: int
    role: str = "target"       # "target" | "blocker"
    src_lcn: int = 0
    note: str = ""

    @property
    def dst_extent(self) -> Extent:
        return Extent(self.dst_lcn, self.count)

    @property
    def vcn_end(self) -> int:
        return self.vcn + self.count

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "vcn": self.vcn,
            "count": self.count,
            "dst_lcn": self.dst_lcn,
            "role": self.role,
            "src_lcn": self.src_lcn,
        }


@dataclass(frozen=True, slots=True)
class TierPlan:
    """某一个档位的尝试结果。不可行也保留，界面要能解释"为什么不行"。"""

    tier: Tier
    feasible: bool
    ops: tuple[MoveOp, ...] = ()
    reason: str = ""
    notes: tuple[str, ...] = ()
    after_runs: tuple[Extent, ...] = ()
    segments_after: int = 0
    target_lcn: int = 0
    target_span: int = 0
    distance_after: int = 0
    blockers: tuple[str, ...] = ()
    blocker_bytes: int = 0
    window: Extent | None = None
    moved_clusters: int = 0

    @property
    def distance_after_bytes(self) -> int:
        return self.distance_after

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier.value,
            "feasible": self.feasible,
            "reason": self.reason,
            "notes": list(self.notes),
            "ops": [op.to_dict() for op in self.ops],
            "after_runs": [[e.start, e.length] for e in self.after_runs],
            "segments_after": self.segments_after,
            "target_lcn": self.target_lcn,
            "distance_after": self.distance_after,
            "blockers": list(self.blockers),
            "blocker_bytes": self.blocker_bytes,
            "window": None if self.window is None else self.window.to_dict(),
            "moved_clusters": self.moved_clusters,
        }


@dataclass(frozen=True, slots=True)
class Plan:
    volume: VolumeInfo
    file: FileInfo
    tier: Tier
    ops: tuple[MoveOp, ...]
    segments_after: int
    target_lcn: int
    target_span: int
    distance_after: int
    after_runs: tuple[Extent, ...]
    blockers: tuple[str, ...] = ()
    blocker_bytes: int = 0
    notes: tuple[str, ...] = ()
    window: Extent | None = None

    @property
    def moved_clusters(self) -> int:
        return sum(op.count for op in self.ops)

    @property
    def moved_bytes(self) -> int:
        return self.moved_clusters * self.volume.cluster_size

    @property
    def plan_hash(self) -> str:
        payload = {
            "path": self.file.path,
            "size": self.file.size_bytes,
            "tier": self.tier.value,
            "ops": [op.to_dict() for op in self.ops],
        }
        blob = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(blob).hexdigest()[:16]

    def to_dict(self) -> dict[str, Any]:
        return {
            "volume": self.volume.to_dict(),
            "file": self.file.to_dict(),
            "tier": self.tier.value,
            "ops": [op.to_dict() for op in self.ops],
            "segments_after": self.segments_after,
            "target_lcn": self.target_lcn,
            "distance_after": self.distance_after,
            "blockers": list(self.blockers),
            "blocker_bytes": self.blocker_bytes,
            "notes": list(self.notes),
            "hash": self.plan_hash,
        }


# --------------------------------------------------------------------------
# 进度
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Progress:
    stage: str
    done_clusters: int = 0
    total_clusters: int = 0
    rate_mib_s: float = 0.0
    eta_s: float = 0.0
    message: str = ""

    @property
    def fraction(self) -> float:
        if self.total_clusters <= 0:
            return 0.0
        return min(1.0, self.done_clusters / self.total_clusters)


# --------------------------------------------------------------------------
# 自动找候选
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FindRules:
    """「自动找」的规则。三档预设见 ``core/finder.py``。

    ``tail_percent`` 用**占卷容量的百分比**，不用绝对字节：同一套数字在 256 GiB
    和 7 TiB 的盘上都说得通，也不会因为换一块盘就要重调。

    ``tail_filter`` 决定这个百分比是**硬门槛**还是**排序因素**：

    * ``False``（默认）—— 任何够大的文件都是候选，离卷尾多远只影响排名。
      空闲空间很大的卷上（比如 C: 空闲 47%）卷尾往往根本没有文件，
      当成硬门槛会一个候选都筛不出来；
    * ``True`` —— 只留最后一段已经落在尾区里的文件，用于「只要贴着尾的」。
    """

    min_size_bytes: int
    tail_percent: float = 12.5
    max_candidates: int = 40
    tail_filter: bool = False

    def __post_init__(self) -> None:
        if self.min_size_bytes < 0:
            raise ValueError("最小文件大小不能为负")
        if not 0 < self.tail_percent <= 100:
            raise ValueError(f"距卷尾比例必须在 (0, 100] 内：{self.tail_percent}")
        if self.max_candidates < 1:
            raise ValueError("候选数量上限至少为 1")


@dataclass(frozen=True, slots=True)
class Candidate:
    """一个候选文件：够大、而且最后一段已经落在尾区里。"""

    path: str
    size_bytes: int
    runs: int
    distance_clusters: int
    score: float

    def distance_bytes(self, cluster_size: int) -> int:
        return self.distance_clusters * cluster_size
