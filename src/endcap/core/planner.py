# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""四档规整策略：把「这个文件现在在哪」变成「搬到哪、分几次搬」。

档位不是力度，是**接受什么代价**（见 :class:`~endcap.contract.models.Tier`）：

===== ================================================ ==========================
档位   前提                                              代价
===== ================================================ ==========================
保守   卷尾本来就有整段、紧贴末尾的空闲                   只搬目标文件，一次
均衡   尾部窗口内有整段空闲                              落点可能不紧贴卷尾
紧凑   尾部窗口内凑得出 ≤N 段                            文件仍是多段
清场   先把卷尾挡路的簇挪走                              会动别的文件，需确认
===== ================================================ ==========================

**目标区必须规划时就空**。这里不做"先搬后腾"的两段式 —— 那需要中间状态
落盘，单文件工具不值得为它引入断点与半途失败。做不到就如实报差额。

分配落点时的两个细节：

* 整段落点取空闲段的**右端**（贴尾方向）；
* 分段落点按 LCN 升序分配 VCN 升序，保证顺序读还是往前走，而不是倒着读。
"""

from __future__ import annotations

from dataclasses import dataclass

from ..contract.models import (
    Extent,
    FileInfo,
    FileRun,
    MoveOp,
    Plan,
    Tier,
    TierPlan,
    VolumeInfo,
    merge_extents,
)
from .freemap import FreeSpace
from .safety import is_protected

__all__ = [
    "GiB",
    "MiB",
    "BlockerSpan",
    "PlanParams",
    "PlanError",
    "plan_all",
    "plan_tier",
    "make_plan",
    "choose_attempt",
    "validate_plan",
]

GiB = 1024**3
MiB = 1024**2


class PlanError(Exception):
    """规划结果自检不通过。宁可拒绝执行，也不下发一份自己都不信的计划。"""


@dataclass(frozen=True, slots=True)
class PlanParams:
    max_segments: int = 4
    balanced_window_ratio: float = 0.125
    compact_window_ratio: float = 0.25
    balanced_window_min: int = 4 * GiB
    compact_window_min: int = 8 * GiB
    max_blockers: int = 24
    max_blocker_bytes: int = 8 * GiB
    compact_min_piece: int = 8 * MiB
    reserve_ratio: float = 0.02
    reserve_min: int = 1 * GiB
    blocker_max_splits: int = 8
    #: 自动档位愿意为"精确贴尾"额外搬多少别人的数据。超过就宁可选紧凑档，
    #: 因为清场的收益是多一段连续，代价却是动别的文件 —— 得有个上限。
    auto_clear_max_bytes: int = 2 * GiB
    auto_clear_max_files: int = 3

    def reserve_clusters(self, volume: VolumeInfo) -> int:
        want = max(self.reserve_min, int(volume.total_bytes * self.reserve_ratio))
        return max(1, want // max(1, volume.cluster_size))


@dataclass(frozen=True, slots=True)
class BlockerSpan:
    """卷尾窗口里挡路的一小段：某个文件的某个 VCN 区间。

    只记"要挪的那一段"，不是整个文件 —— 一个 200 GiB 的包只有 3 个簇压在
    卷尾，就只挪那 3 个簇，不需要把整个包搬一遍。
    """

    path: str
    runs: tuple[FileRun, ...]
    attributes: int = 0


def _gib(clusters: int, cluster_size: int) -> str:
    return f"{clusters * cluster_size / GiB:.2f} GiB"


def _window(volume: VolumeInfo, need: int, ratio: float, minimum: int) -> Extent:
    """尾部窗口：至少装得下文件，至少 ``minimum``，按卷容量比例放大。"""
    by_ratio = int(volume.total_clusters * ratio)
    by_min = max(1, minimum // max(1, volume.cluster_size))
    size = min(volume.total_clusters, max(need, by_ratio, by_min))
    return Extent(volume.total_clusters - size, size)


def _target_ops(file: FileInfo, destinations: list[Extent]) -> tuple[MoveOp, ...]:
    """按 LCN 升序把 VCN 升序分配下去。"""
    ops: list[MoveOp] = []
    vcn = 0
    for dst in sorted(destinations, key=lambda e: e.start):
        ops.append(
            MoveOp(
                path=file.path,
                vcn=vcn,
                count=dst.length,
                dst_lcn=dst.start,
                role="target",
                src_lcn=_vcn_to_lcn(file, vcn),
            )
        )
        vcn += dst.length
    return tuple(ops)


# --------------------------------------------------------------------------
# 单档
# --------------------------------------------------------------------------


def _plan_safe(volume: VolumeInfo, file: FileInfo, free: FreeSpace) -> TierPlan:
    need = file.allocated_clusters
    dst = free.tail_hugging(need)
    if dst is None:
        # 区分两种"不行"：卷尾被自己占着，和卷尾根本没这么大空档。
        tail_start = volume.total_clusters - need
        own = any(e.overlaps(Extent(max(0, tail_start), need)) for e in file.extent_map())
        if own:
            reason = (
                f"卷尾最后 {_gib(need, volume.cluster_size)} 已被目标文件自己占着一部分，"
                "保守档不能搬自己腾自己。"
            )
        else:
            best = max(free.runs(1, window=Extent(max(0, tail_start), need)), key=lambda e: e.length, default=None)
            have = _gib(best.length, volume.cluster_size) if best else "0"
            reason = (
                f"卷尾最后 {_gib(need, volume.cluster_size)} 不是完整空闲"
                f"（这段里最大的连续空闲只有 {have}）。"
            )
        return TierPlan(tier=Tier.SAFE, feasible=False, reason=reason)

    ops = (
        MoveOp(
            path=file.path,
            vcn=0,
            count=need,
            dst_lcn=dst.start,
            role="target",
            src_lcn=file.runs[0].lcn if file.runs else 0,
        ),
    )
    return TierPlan(
        tier=Tier.SAFE,
        feasible=True,
        ops=ops,
        after_runs=(dst,),
        segments_after=1,
        target_lcn=dst.start,
        target_span=need,
        distance_after=0,
        window=Extent(volume.total_clusters - need, need),
        moved_clusters=need,
        notes=(f"卷尾已有一整段 {_gib(need, volume.cluster_size)} 空闲，直接搬入，不动其它文件。",),
    )


def _plan_balanced(volume: VolumeInfo, file: FileInfo, free: FreeSpace, params: PlanParams) -> TierPlan:
    need = file.allocated_clusters
    window = _window(volume, need, params.balanced_window_ratio, params.balanced_window_min)
    dst = free.closest_to_tail(need, window=window)
    if dst is None:
        best = max(free.runs(1, window=window), key=lambda e: e.length, default=None)
        if best is None:
            detail = f"尾部 {_gib(window.length, volume.cluster_size)} 里一段空闲都没有"
        else:
            detail = (
                f"尾部 {_gib(window.length, volume.cluster_size)} 里最大连续空闲 {_gib(best.length, volume.cluster_size)}，"
                f"装不下这个文件的 {_gib(need, volume.cluster_size)}"
            )
        return TierPlan(tier=Tier.BALANCED, feasible=False, reason=detail + "；可换「紧凑」拆段，或「清场」腾位。", window=window)

    ops = (
        MoveOp(
            path=file.path,
            vcn=0,
            count=need,
            dst_lcn=dst.start,
            role="target",
            src_lcn=file.runs[0].lcn if file.runs else 0,
        ),
    )
    distance = max(0, volume.total_clusters - dst.end)
    notes = [
        f"落点在卷尾最后 {_gib(window.length, volume.cluster_size)} 内，"
        f"距卷尾还有 {_gib(distance, volume.cluster_size)}。"
    ]
    if distance == 0:
        notes.append("落点恰好贴住卷尾，与保守档等效。")
    return TierPlan(
        tier=Tier.BALANCED,
        feasible=True,
        ops=ops,
        after_runs=(dst,),
        segments_after=1,
        target_lcn=dst.start,
        target_span=need,
        distance_after=distance,
        window=window,
        moved_clusters=need,
        notes=tuple(notes),
    )


def _plan_compact(
    volume: VolumeInfo, file: FileInfo, free: FreeSpace, params: PlanParams
) -> TierPlan:
    need = file.allocated_clusters
    window = _window(volume, need, params.compact_window_ratio, params.compact_window_min)
    if file.has_sparse:
        return TierPlan(
            tier=Tier.COMPACT,
            feasible=False,
            reason="文件含稀疏洞，分段搬迁无法逐段对齐 VCN，本档不开放。",
            window=window,
        )

    min_piece = max(1, int(params.compact_min_piece // max(1, volume.cluster_size)))
    min_piece = min(min_piece, max(1, need // 2))
    candidates = free.runs(min_piece, window=window)
    if not candidates:
        return TierPlan(
            tier=Tier.COMPACT,
            feasible=False,
            reason=f"尾部 {_gib(window.length, volume.cluster_size)} 内没有 ≥ {_gib(min_piece, volume.cluster_size)} 的空闲段。",
            window=window,
        )

    chosen = _pick_segments(candidates, need, params.max_segments)
    if chosen is None:
        total = sum(e.length for e in candidates)
        return TierPlan(
            tier=Tier.COMPACT,
            feasible=False,
            reason=(
                f"尾部 {_gib(window.length, volume.cluster_size)} 内最多只能凑出 "
                f"{_gib(total, volume.cluster_size)}（≤{params.max_segments} 段），"
                f"装不下 {_gib(need, volume.cluster_size)}。"
            ),
            window=window,
        )

    # 从每段的右端切，VCN 升序对应 LCN 升序。
    destinations: list[Extent] = []
    remaining = need
    for e in sorted(chosen, key=lambda x: x.start):
        piece = min(remaining, e.length)
        if piece <= 0:
            break
        destinations.append(Extent(e.end - piece, piece))
        remaining -= piece
    if remaining > 0:  # _pick_segments 已保证总量，这里只是兜底
        return TierPlan(tier=Tier.COMPACT, feasible=False, reason="内部分配不足，已放弃", window=window)

    distance = max(0, volume.total_clusters - max(d.end for d in destinations))
    if len(destinations) >= file.run_count and distance >= file.distance_to_tail:
        return TierPlan(
            tier=Tier.COMPACT,
            feasible=False,
            reason=(
                f"拆成 {len(destinations)} 段并不比现在的 {file.run_count} 段更好，"
                "搬了等于白搬。"
            ),
            window=window,
        )

    ops = _target_ops(file, destinations)
    return TierPlan(
        tier=Tier.COMPACT,
        feasible=True,
        ops=ops,
        after_runs=tuple(sorted(destinations)),
        segments_after=len(destinations),
        target_lcn=ops[0].dst_lcn,
        target_span=max(d.end for d in destinations) - min(d.start for d in destinations),
        distance_after=distance,
        window=window,
        moved_clusters=need,
        notes=(
            f"文件从 {file.run_count} 段压到 {len(destinations)} 段，"
            f"最后一段距卷尾 {_gib(distance, volume.cluster_size)}。",
            "多段之间仍有空隙，本档不承诺连续。",
        ),
    )


def _pick_segments(candidates: list[Extent], need: int, max_segments: int) -> list[Extent] | None:
    """在最多 ``max_segments`` 段内凑够 ``need``。

    先按"靠尾"贪心（满足贴尾目标），凑不够再按"最大"贪心（保证可行）。
    只按靠尾贪心会在一堆小段上耗尽 4 个名额，而前面明明有一整段大的。
    """
    by_tail = sorted(candidates, key=lambda e: (-e.end, -e.length))
    picked: list[Extent] = []
    total = 0
    for e in by_tail:
        picked.append(e)
        total += e.length
        if total >= need or len(picked) >= max_segments:
            break
    if total >= need:
        return picked

    by_size = sorted(candidates, key=lambda e: (-e.length, -e.end))
    picked = []
    total = 0
    for e in by_size:
        picked.append(e)
        total += e.length
        if total >= need or len(picked) >= max_segments:
            break
    return picked if total >= need else None


def _plan_clear(
    volume: VolumeInfo,
    file: FileInfo,
    free: FreeSpace,
    params: PlanParams,
    blockers: tuple[BlockerSpan, ...] | None,
) -> TierPlan:
    need = file.allocated_clusters
    window = Extent(max(0, volume.total_clusters - need), need)

    if any(e.overlaps(window) for e in file.extent_map()):
        return TierPlan(
            tier=Tier.CLEAR,
            feasible=False,
            reason="目标文件自己就占着卷尾这段区间；清场档只能挪别人，不能原地搬自己。",
            window=window,
        )
    if blockers is None:
        return TierPlan(
            tier=Tier.CLEAR,
            feasible=False,
            reason="需要先扫描卷上文件的位置才能知道谁挡路（清场档不做盲目搬迁）。",
            window=window,
        )

    pieces: list[tuple[str, FileRun]] = []
    for b in blockers:
        if b.path == file.path:
            continue
        for run in b.runs:
            if run.count > 0:
                pieces.append((b.path, run))
    blocker_bytes = sum(run.count for _, run in pieces) * volume.cluster_size
    if not pieces:
        return TierPlan(
            tier=Tier.CLEAR,
            feasible=False,
            reason="卷尾窗口扫描下来没有挡路文件，但没有足够的整段空闲 —— 布局可能刚变过，请重新分析。",
            window=window,
        )
    if len({p for p, _ in pieces}) > params.max_blockers:
        return TierPlan(
            tier=Tier.CLEAR,
            feasible=False,
            reason=f"卷尾被 {len({p for p, _ in pieces})} 个文件占着，超过 {params.max_blockers} 个的安全上限；请改用紧凑档。",
            window=window,
        )
    if blocker_bytes > params.max_blocker_bytes:
        return TierPlan(
            tier=Tier.CLEAR,
            feasible=False,
            reason=(
                f"卷尾这段被 {blocker_bytes / GiB:.2f} GiB 的数据占着，"
                f"超过单次清场上限 {params.max_blocker_bytes / GiB:.0f} GiB；请改用紧凑档。"
            ),
            window=window,
        )

    free_out = free.free_outside(window)
    total_needed = sum(run.count for _, run in pieces)
    if free_out.free_clusters < total_needed:
        return TierPlan(
            tier=Tier.CLEAR,
            feasible=False,
            reason=(
                f"卷尾之外只剩 {_gib(free_out.free_clusters, volume.cluster_size)} 空闲，"
                f"放不下要挪走的 {_gib(total_needed, volume.cluster_size)}。"
            ),
            window=window,
        )
    reserve = params.reserve_clusters(volume)
    if free.free_clusters - total_needed < reserve:
        return TierPlan(
            tier=Tier.CLEAR,
            feasible=False,
            reason=(
                f"挪完挡路数据后卷上只剩 {_gib(free.free_clusters - total_needed, volume.cluster_size)}，"
                f"低于安全余量 {_gib(reserve, volume.cluster_size)}。"
            ),
            window=window,
        )

    alloc = free_out.copy()
    ops: list[MoveOp] = []
    for path, run in sorted(pieces, key=lambda item: -item[1].count):
        placed = _alloc_split(alloc, run.count, max_start=window.start, max_splits=params.blocker_max_splits)
        if placed is None:
            return TierPlan(
                tier=Tier.CLEAR,
                feasible=False,
                reason="卷尾之外的连续空闲过于零碎，无法把挡路数据一次放稳；请改用紧凑档。",
                window=window,
            )
        offset = 0
        for dst, count in placed:
            ops.append(
                MoveOp(
                    path=path,
                    vcn=run.vcn + offset,
                    count=count,
                    dst_lcn=dst,
                    role="blocker",
                    src_lcn=run.lcn + offset,
                )
            )
            offset += count

    ops.append(
        MoveOp(
            path=file.path,
            vcn=0,
            count=need,
            dst_lcn=window.start,
            role="target",
            src_lcn=file.runs[0].lcn if file.runs else 0,
        )
    )
    blockers_named = tuple(sorted({p for p, _ in pieces}))
    return TierPlan(
        tier=Tier.CLEAR,
        feasible=True,
        ops=tuple(ops),
        after_runs=(window,),
        segments_after=1,
        target_lcn=window.start,
        target_span=need,
        distance_after=0,
        window=window,
        blockers=blockers_named,
        blocker_bytes=blocker_bytes,
        moved_clusters=need + total_needed,
        notes=(
            f"先把 {len(blockers_named)} 个文件的 {total_needed} 个簇（{blocker_bytes / GiB:.2f} GiB）"
            "挪到卷的前半段，再把这个文件整段搬到卷尾。",
            "清场会改动其它文件的位置；执行前会再确认一次。",
        ),
    )


def _alloc_split(
    free: FreeSpace, need: int, *, max_start: int, max_splits: int
) -> list[tuple[int, int]] | None:
    """在 ``[0, max_start)`` 内按从低到高分配 ``need`` 簇，允许拆成多段。"""
    out: list[tuple[int, int]] = []
    remaining = need
    for _ in range(max_splits):
        if remaining <= 0:
            break
        # 每轮重新取"当前"最低的空闲段：take() 会把一段切成两段，
        # 拿循环开始时的快照继续分配会重复/漏算。
        ext = next((e for e in free.items if e.start < max_start), None)
        if ext is None:
            break
        take = min(remaining, ext.length, max_start - ext.start)
        if take <= 0:
            break
        if not free.take(ext.start, take):
            return None
        out.append((ext.start, take))
        remaining -= take
    return out if remaining == 0 else None


# --------------------------------------------------------------------------
# 汇总
# --------------------------------------------------------------------------


def plan_tier(
    volume: VolumeInfo,
    file: FileInfo,
    free: FreeSpace,
    tier: Tier,
    params: PlanParams = PlanParams(),
    blockers: tuple[BlockerSpan, ...] | None = None,
) -> TierPlan:
    if tier is Tier.SAFE:
        return _plan_safe(volume, file, free)
    if tier is Tier.BALANCED:
        return _plan_balanced(volume, file, free, params)
    if tier is Tier.COMPACT:
        return _plan_compact(volume, file, free, params)
    if tier is Tier.CLEAR:
        return _plan_clear(volume, file, free, params, blockers)
    raise ValueError("AUTO 不是具体档位，请用 plan_all / choose_attempt")


def plan_all(
    volume: VolumeInfo,
    file: FileInfo,
    free: FreeSpace,
    params: PlanParams = PlanParams(),
    blockers: tuple[BlockerSpan, ...] | None = None,
) -> dict[Tier, TierPlan]:
    """四个档位全算一遍。不可行的也保留，界面要能逐条解释。"""
    return {
        tier: plan_tier(volume, file, free, tier, params, blockers)
        for tier in (Tier.SAFE, Tier.BALANCED, Tier.COMPACT, Tier.CLEAR)
    }


def choose_attempt(
    attempts: dict[Tier, TierPlan],
    requested: Tier = Tier.AUTO,
    params: PlanParams = PlanParams(),
) -> tuple[Tier, TierPlan | None]:
    """自动档位的取舍规则。

    顺序不是"效果最好"，而是**先不打扰别人**：

    1. 保守 / 均衡 —— 只动目标文件就能拿到整段，最优先；
    2. 清场 —— 能精确贴尾，但只有额外搬迁 ≤ 2 GiB 且 ≤ 3 个文件时才让
       它越过紧凑档。代价小、结果最好，值得；
    3. 紧凑 —— 不动别人，接受多段；
    4. 清场（大范围）—— 兜底，界面会要求二次确认。

    这个顺序解释了"为什么自动没选效果最好的那个"，也避免了自动档偷偷
    搬走用户没预期的几十 GiB。
    """
    if requested is not Tier.AUTO:
        return requested, attempts.get(requested)

    for tier in (Tier.SAFE, Tier.BALANCED):
        plan = attempts.get(tier)
        if plan is not None and plan.feasible:
            return tier, plan

    clear = attempts.get(Tier.CLEAR)
    compact = attempts.get(Tier.COMPACT)
    if (
        clear is not None
        and clear.feasible
        and clear.blocker_bytes <= params.auto_clear_max_bytes
        and len(clear.blockers) <= params.auto_clear_max_files
    ):
        return Tier.CLEAR, clear
    if compact is not None and compact.feasible:
        return Tier.COMPACT, compact
    if clear is not None and clear.feasible:
        return Tier.CLEAR, clear
    return Tier.AUTO, None


def _merge_ranges(ranges) -> list[tuple[int, int]]:
    """合并相邻/重叠的 VCN 区间。整段搬与逐段搬在这里等价。"""
    items = sorted((int(a), int(b)) for a, b in ranges if b > a)
    out: list[list[int]] = []
    for start, end in items:
        if out and start <= out[-1][1]:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return [(a, b) for a, b in out]


def _vcn_to_lcn(file: FileInfo, vcn: int) -> int:
    for run in file.runs:
        if run.vcn <= vcn < run.vcn + run.count:
            return run.lcn + (vcn - run.vcn)
    return 0


def make_plan(
    volume: VolumeInfo,
    file: FileInfo,
    attempt: TierPlan,
    free: FreeSpace,
) -> Plan:
    """把选中的档位结果收紧成 :class:`Plan`，并做一遍自检。"""
    if not attempt.feasible:
        raise PlanError(attempt.reason or "该档位不可行")
    ops = tuple(attempt.ops)
    if not ops:
        raise PlanError("计划里没有任何搬迁操作")
    validate_plan(volume, file, ops, free)
    return Plan(
        volume=volume,
        file=file,
        tier=attempt.tier,
        ops=ops,
        segments_after=attempt.segments_after,
        target_lcn=attempt.target_lcn,
        target_span=attempt.target_span,
        distance_after=attempt.distance_after,
        after_runs=attempt.after_runs,
        blockers=attempt.blockers,
        blocker_bytes=attempt.blocker_bytes,
        notes=attempt.notes,
        window=attempt.window,
    )


def validate_plan(volume: VolumeInfo, file: FileInfo, ops: tuple[MoveOp, ...], free: FreeSpace) -> None:
    """执行前自检。任何一条不满足都拒绝 —— 不给自己留"应该没事"的余地。

    检查四件事：目标区真的空、目标区互不重叠、在卷内、目标文件的 VCN 覆盖
    完整（少搬一段就是文件尾部数据丢失，而且搬完看起来"成功"）。
    """
    dsts: list[Extent] = []
    for op in ops:
        if op.count <= 0:
            raise PlanError(f"操作簇数为 0：{op.path}")
        dst = op.dst_extent
        if dst.end > volume.total_clusters:
            raise PlanError(f"目标区越过卷尾：{dst} > {volume.total_clusters}")
        dsts.append(dst)
    ordered = sorted(dsts, key=lambda e: e.start)
    for prev, cur in zip(ordered, ordered[1:]):
        if cur.start < prev.end:
            raise PlanError(f"多个操作的目标区互相重叠：{prev} / {cur}")
    if sum(e.length for e in dsts) != sum(op.count for op in ops):
        raise PlanError("目标区长度与操作簇数不一致")

    # 按执行顺序模拟一遍：搬走一段，它就腾出源区。清场档的目标区正是
    # 靠前面那些 blocker 让出来的，不能拿"搬之前"的空闲图去判它。
    sim = free.copy()
    for op in ops:
        if not sim.is_free(op.dst_lcn, op.count):
            raise PlanError(f"目标区不是空闲：{op.dst_extent}")
        sim.take(op.dst_lcn, op.count)
        if op.role == "blocker" and op.src_lcn:
            sim.add(Extent(op.src_lcn, op.count))

    # 目标文件的 VCN 覆盖：必须与文件当前的已分配 VCN 区间一一对应。
    expected = _merge_ranges((r.vcn, r.vcn + r.count) for r in file.runs)
    covered = _merge_ranges(
        (op.vcn, op.vcn + op.count) for op in ops if op.role == "target"
    )
    if covered != expected:
        raise PlanError(
            f"目标文件的 VCN 覆盖不完整：计划覆盖 {covered}，文件实际 {expected}"
        )


def noop_plan(volume: VolumeInfo, file: FileInfo) -> Plan:
    """已经贴尾且连续：给出零操作计划，界面据此显示"无需搬迁"。"""
    return Plan(
        volume=volume,
        file=file,
        tier=Tier.AUTO,
        ops=(),
        segments_after=1,
        target_lcn=file.first_lcn,
        target_span=file.allocated_clusters,
        distance_after=0,
        after_runs=(Extent(file.first_lcn, file.allocated_clusters),),
        notes=("这个文件已经是一段、且贴着卷尾，没有可优化的地方。",),
    )


def already_optimal(file: FileInfo, volume: VolumeInfo) -> bool:
    return file.run_count == 1 and file.last_lcn >= volume.total_clusters
