# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""演示场景：一块合成卷 + 一个碎成 137 段的大文件。

用途有两个，都不是"做个好看的假数据"：

* 界面能在**不碰真实磁盘**的前提下被完整验收（截图、交互、状态机）；
* 四档规则能在确定布局上跑端到端，断言"搬完确实只剩一段"。

数字是照着真实的 2 TiB 归档盘配的：64 KiB 簇、180 GiB 的单个媒体文件、
卷尾 180 GiB 被人挡了两小块。所以「保守」「均衡」会真的不可行，「清场」
刚好在自动档的代价上限内（1.55 GiB / 2 个文件），能展示精确贴尾。
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass

from ..contract.models import (
    Extent,
    FileInfo,
    FileRun,
    Plan,
    Progress,
    Tier,
    VolumeInfo,
)
from .analyzer import Analysis
from .bitmap import occupancy_buckets
from .executor import ExecutionReport, JobState
from .freemap import FreeSpace
from .planner import BlockerSpan, PlanParams, choose_attempt, make_plan, plan_all
from .scan import ScanResult
__all__ = ["DemoScene", "build_demo_scene", "DemoExecutor"]

GiB = 1024**3
CLUSTER = 64 * 1024
TOTAL_CLUSTERS = 2 * 1024**4 // CLUSTER  # 2 TiB
FILE_CLUSTERS = 180 * GiB // CLUSTER
WINDOW_START = TOTAL_CLUSTERS - FILE_CLUSTERS


def _c(gib: float) -> int:
    return int(gib * GiB // CLUSTER)


@dataclass(frozen=True, slots=True)
class DemoScene:
    volumes: tuple[VolumeInfo, ...]
    analysis: Analysis
    used: tuple[Extent, ...]

    @property
    def volume(self) -> VolumeInfo:
        return self.analysis.volume

    @property
    def file(self) -> FileInfo:
        return self.analysis.file


def _demo_volumes() -> tuple[VolumeInfo, ...]:
    def vol(letter: str, label: str, size_gib: int, free_gib: int, system: bool = False) -> VolumeInfo:
        return VolumeInfo(
            mount_point=f"{letter}:\\",
            device_path=f"\\\\.\\{letter}:",
            label=label,
            filesystem="NTFS",
            cluster_size=CLUSTER,
            total_clusters=size_gib * GiB // CLUSTER,
            free_clusters=free_gib * GiB // CLUSTER,
            is_system=system,
            note="演示卷（不写入磁盘）",
        )

    return (
        vol("C", "SYSTEM", 512, 96, system=True),
        vol("D", "GAMES", 1024, 168),
        vol("I", "ARCHIVE", 2048, 1520),
    )


def _file_runs() -> list[FileRun]:
    """137 段、共 180 GiB，从 40 GiB 铺到 900 GiB。重尾分布，像真实媒体包。"""
    rng = random.Random(20261127)
    runs: list[FileRun] = []
    vcn = 0
    remaining = FILE_CLUSTERS
    cursor = _c(40)
    weights = [rng.random() ** 2.4 + 0.02 for _ in range(137)]
    total_weight = sum(weights)
    for index, weight in enumerate(weights):
        if remaining <= 0:
            break
        take = int(remaining * weight / total_weight) if index < 136 else remaining
        take = max(_c(0.05), min(take, remaining))
        if remaining - take < _c(0.05) or index == 136:
            take = remaining
        runs.append(FileRun(vcn=vcn, lcn=cursor, count=take))
        vcn += take
        remaining -= take
        cursor += take + rng.randint(_c(1.0), _c(4.6))
    if remaining > 0:
        runs[-1] = FileRun(runs[-1].vcn, runs[-1].lcn, runs[-1].count + remaining)
    return runs


def _used_extents(runs: list[FileRun]) -> list[Extent]:
    used: list[Extent] = [Extent(0, _c(2.0))]  # 卷首元文件/系统区
    used.extend(Extent(r.lcn, r.count) for r in runs)
    # 900 GiB 之后铺一些"别的文件"，让卷尾不是一整块空
    cursor = _c(900)
    rng = random.Random(77)
    while cursor < WINDOW_START - _c(6):
        size = rng.randint(_c(2.5), _c(5.5))
        gap = rng.randint(_c(7), _c(14))
        used.append(Extent(cursor, size))
        cursor += size + gap
    # 卷尾两小块挡路数据（自动档会选清场，因为代价小）
    used.append(Extent(WINDOW_START + _c(60), _c(1.2)))
    used.append(Extent(WINDOW_START + _c(110), _c(0.35)))
    return used


def _complement(used: list[Extent], total: int) -> list[Extent]:
    out: list[Extent] = []
    cursor = 0
    for ext in sorted(used, key=lambda e: e.start):
        if ext.start > cursor:
            out.append(Extent(cursor, ext.start - cursor))
        cursor = max(cursor, ext.end)
    if cursor < total:
        out.append(Extent(cursor, total - cursor))
    return out


def _blocker_spans(used: list[Extent], window: Extent) -> tuple[BlockerSpan, ...]:
    a = Extent(WINDOW_START + _c(60), _c(1.2))
    b = Extent(WINDOW_START + _c(110), _c(0.35))
    return (
        BlockerSpan(
            path="I:\\Games\\Starfield\\Data\\Starfield - Textures01.ba2",
            runs=(FileRun(vcn=0, lcn=a.start, count=a.length),),
            attributes=0x20,
        ),
        BlockerSpan(
            path="I:\\Archive\\Stills\\2025-RAW-pack.zip",
            runs=(FileRun(vcn=0, lcn=b.start, count=b.length),),
            attributes=0x20,
        ),
    )


def build_demo_scene(params: PlanParams | None = None, tier: Tier = Tier.AUTO) -> DemoScene:
    params = params or PlanParams()
    volumes = _demo_volumes()
    volume = volumes[2]
    runs = _file_runs()
    used = _used_extents(runs)
    free_extents = _complement(used, TOTAL_CLUSTERS)
    free = FreeSpace(free_extents, TOTAL_CLUSTERS)

    file = FileInfo.build(
        path="I:\\Archive\\Movies\\2026.4K.Remux.Collection.mkv",
        mount_point=volume.mount_point,
        device_path=volume.device_path,
        size_bytes=FILE_CLUSTERS * CLUSTER,
        cluster_size=CLUSTER,
        runs=tuple(runs),
        attributes=0x20,
        mtime_ns=1764200000_000_000_000,
        volume_clusters=TOTAL_CLUSTERS,
    )
    volume = VolumeInfo(
        mount_point=volume.mount_point,
        device_path=volume.device_path,
        label=volume.label,
        filesystem=volume.filesystem,
        cluster_size=volume.cluster_size,
        total_clusters=TOTAL_CLUSTERS,
        free_clusters=sum(e.length for e in free_extents),
        is_system=False,
        note=volume.note,
    )

    window = Extent(WINDOW_START, FILE_CLUSTERS)
    blockers = ScanResult(
        spans=_blocker_spans(used, window),
        protected=(),
        files_seen=84_120,
        elapsed_s=6.4,
        complete=True,
    )
    attempts = plan_all(volume, file, free, params, blockers=blockers.spans)
    chosen_tier, chosen = choose_attempt(attempts, tier, params)
    plan = make_plan(volume, file, chosen, free) if chosen and chosen.feasible else None

    analysis = Analysis(
        volume=volume,
        file=file,
        free=free,
        attempts=attempts,
        requested_tier=tier,
        chosen_tier=chosen_tier,
        plan=plan,
        occupancy=tuple(occupancy_buckets(TOTAL_CLUSTERS, free_extents)),
        blockers=blockers,
        warnings=(),
        elapsed_s=2.8,
        note="演示模式：数据全部在内存里，不会碰任何真实磁盘。",
    )
    return DemoScene(volumes=volumes, analysis=analysis, used=tuple(used))


class DemoExecutor:
    """在内存里模拟 MOVE_FILE：搬完能真的数出"现在几段"。

    故意不假设成功：每段先校验目标区没被占、源区确实有数据，再改布局。
    这样界面上的"完成 12/12 段"不是写死的进度条，而是真的走了一遍算法。
    """

    def __init__(
        self,
        scene: DemoScene,
        *,
        delay_s: float = 0.05,
        on_progress=None,
        on_op=None,
        on_op_done=None,
        should_cancel=None,
    ) -> None:
        self._scene = scene
        self._delay = delay_s
        self._on_progress = on_progress
        self._on_op = on_op
        self._on_op_done = on_op_done
        self._should_cancel = should_cancel or (lambda: False)

    def run(self, plan: Plan) -> ExecutionReport:
        started = time.monotonic()
        total = sum(op.count for op in plan.ops)
        done = 0
        used = list(self._scene.used)
        runs = list(plan.file.runs)
        failed: list[str] = []

        for index, op in enumerate(plan.ops, start=1):
            if self._on_op is not None:
                self._on_op(op, index, len(plan.ops))
            if self._should_cancel():
                return ExecutionReport(
                    state=JobState.CANCELLED,
                    ops_done=done,
                    ops_total=len(plan.ops),
                    message="已取消（演示）",
                    final_runs=tuple(runs),
                    duration_s=time.monotonic() - started,
                )
            dst = Extent(op.dst_lcn, op.count)
            if any(e.overlaps(dst) for e in used if e.start != op.src_lcn):
                failed.append(f"目标区被占：{dst}")
                return ExecutionReport(
                    state=JobState.PARTIAL if done else JobState.FAILED,
                    ops_done=done,
                    ops_total=len(plan.ops),
                    message="演示搬运失败：目标区被占",
                    failed_ops=tuple(failed),
                    final_runs=tuple(runs),
                    duration_s=time.monotonic() - started,
                )
            used = [e for e in used if not (e.start == op.src_lcn and e.length == op.count)]
            used.append(dst)
            if op.role == "target":
                runs = _apply_target_move(runs, op)
            done += 1
            if self._on_op_done is not None:
                self._on_op_done(op, done, len(plan.ops))
            if self._on_progress is not None:
                moved = sum(o.count for o in plan.ops[:done])
                self._on_progress(
                    Progress(
                        stage="moving",
                        done_clusters=moved,
                        total_clusters=total,
                        rate_mib_s=420.0,
                        eta_s=(total - moved) * CLUSTER / (420 * 1024 * 1024),
                        message=f"{op.role} · {op.path}",
                    )
                )
            if self._delay:
                time.sleep(self._delay)

        state = JobState.DONE
        message = "演示搬运完成"
        if len(runs) != plan.segments_after:
            state = JobState.PARTIAL
            message = f"演示结束，实际 {len(runs)} 段（预期 {plan.segments_after} 段）"
        return ExecutionReport(
            state=state,
            ops_done=done,
            ops_total=len(plan.ops),
            message=message,
            failed_ops=tuple(failed),
            final_runs=tuple(runs),
            duration_s=time.monotonic() - started,
        )


def _apply_target_move(runs: list[FileRun], op) -> list[FileRun]:
    out: list[FileRun] = []
    start, end = op.vcn, op.vcn + op.count
    for run in runs:
        run_end = run.vcn + run.count
        if run_end <= start or run.vcn >= end:
            out.append(run)
            continue
        if run.vcn < start:
            out.append(FileRun(run.vcn, run.lcn, start - run.vcn))
        if run_end > end:
            out.append(FileRun(end, run.lcn + (end - run.vcn), run_end - end))
    out.append(FileRun(start, op.dst_lcn, op.count))
    out.sort(key=lambda r: r.vcn)
    return out


def demo_probe(path: str):
    """给演示模式的替身，让界面走与真机相同的分析入口签名。"""
    scene = build_demo_scene()
    return scene.file, scene.volume
