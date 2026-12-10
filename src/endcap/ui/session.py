# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""界面与执行层之间的三种连接方式。

它们的接口完全一样：``call(op, payload, emit) -> dict``，返回的都是
`contract.wire` 里那套纯数据。所以主窗口只写一遍，三种后端都能跑：

* :class:`RemoteSession` —— 普通用户启动，操作走命名管道交给管理员 helper。
  这是**默认**路径，也是唯一能碰真实磁盘的路径。
* :class:`LocalSession` —— 界面本身就以管理员身份运行时，直接在进程内跑。
  少一次 IPC，但界面也就在管理员权限下了（用户自己选的）。
* :class:`DemoSession` —— 演示模式：合成卷 + 内存搬运，一步都不碰磁盘。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Callable

from ..contract.models import Extent, Plan, Tier, VolumeInfo
from ..contract.wire import AnalysisView, pack_analysis, pack_file, pack_volume
from ..core.bitmap import occupancy_buckets
from ..core.demo import DemoExecutor, DemoScene, build_demo_scene
from ..core.planner import PlanError, PlanParams, choose_attempt, make_plan
from ..daemon.client import HelperClient
from ..daemon.session import (
    MAP_BUCKETS,
    JobSession,
    _blocker_extents,
    _op_event,
    pack_report,
)

__all__ = ["DemoSession", "LocalSession", "RemoteSession", "Session"]

Emit = Callable[[dict[str, Any]], None]


class RemoteSession:
    def __init__(self, client: HelperClient) -> None:
        self._client = client

    @property
    def info(self) -> dict[str, Any]:
        return self._client.info

    @property
    def alive(self) -> bool:
        return self._client.alive

    def call(self, op: str, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        return self._client.request(op, on_event=emit, **payload)

    def close(self) -> None:
        self._client.close()


class LocalSession:
    def __init__(self, session: JobSession | None = None) -> None:
        self._session = session or JobSession()
        self.info = {"elevated": self._session.elevated, "local": True}

    @property
    def alive(self) -> bool:
        return True

    def call(self, op: str, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        return self._session.call(op, payload, emit)

    def close(self) -> None:
        pass


class DemoSession:
    """演示用的执行层：同一套 op，数据全在内存里。

    它刻意**复用真实的规划器与档位取舍**，只有「读位图」和「搬簇」被替换。
    所以演示里看到的「自动 → 清场 → 1 段贴尾」不是写死的动画，是真算出来的。
    """

    def __init__(self, scene: DemoScene | None = None, *, delay_s: float = 0.12) -> None:
        self._scene = scene or build_demo_scene()
        self._delay = delay_s
        self._volume: VolumeInfo | None = None
        self._extents: dict[str, tuple] = {}
        self._tier = Tier.AUTO
        self._params = PlanParams()
        self._cancel = False
        #: 搬完之后文件的新布局。演示里的"磁盘"不会真的变，但界面必须看到真相。
        self._applied: tuple = ()
        self.info = {"elevated": False, "demo": True}

    @property
    def alive(self) -> bool:
        return True

    @property
    def scene(self) -> DemoScene:
        return self._scene

    def call(self, op: str, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        handler = getattr(self, f"_op_{op}", None)
        if handler is None:
            raise ValueError(f"演示模式不支持：{op}")
        return handler(payload or {}, emit)

    # -- op ---------------------------------------------------------------

    def _op_hello(self, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        return {"version": "demo", "elevated": False, "demo": True}

    def _op_volumes(self, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        return {"volumes": [pack_volume(v) for v in self._scene.volumes]}

    def _op_scan(self, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        mount = str(payload.get("mount") or "")
        volume = next((v for v in self._scene.volumes if v.mount_point == mount), None)
        if volume is None:
            raise ValueError(f"演示卷里没有 {mount}")
        emit({"event": "stage", "text": f"读取 {volume.letter} 的卷位图（演示）"})
        extents = self._extents_for(volume)
        self._volume = volume
        occupancy = tuple(
            int(round(v * 1000))
            for v in occupancy_buckets(volume.total_clusters, extents, MAP_BUCKETS)
        )
        return {
            "volume": pack_volume(volume),
            "occupancy": list(occupancy),
            "buckets": MAP_BUCKETS,
            "extent_count": len(extents),
            "elapsed_s": 0.6,
        }

    def _op_map(self, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        if self._volume is None:
            raise ValueError("还没有扫描过磁盘")
        total = self._volume.total_clusters
        start = max(0, min(int(payload.get("start") or 0), total))
        length = max(1, min(int(payload.get("length") or 0) or total, total - start))
        buckets = max(8, min(int(payload.get("buckets") or 512), 4096))
        extents = self._extents_for(self._volume)
        local = [
            Extent(max(0, e.start - start), min(e.end, start + length) - max(e.start, start))
            for e in extents
            if e.end > start and e.start < start + length
        ]
        values = occupancy_buckets(length, local, buckets)
        free_clusters = sum(e.length for e in local)
        return {
            "start": start,
            "length": length,
            "buckets": buckets,
            "occupancy": [int(round(v * 1000)) for v in values],
            "free_clusters": free_clusters,
            "used_clusters": length - free_clusters,
        }

    def _op_probe(self, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        path = str(payload.get("path") or "")
        scene = self._scene
        file = scene.file
        if path and path != file.path:
            # 演示模式没有真实布局可读：保留名字，其余照抄示例文件。
            file = replace(file, path=path)
        return {"file": pack_file(file), "volume": pack_volume(scene.volume)}

    def _op_analyze(self, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        tier = Tier(str(payload.get("tier") or "auto"))
        self._tier = tier
        if self._applied:
            # 已经搬过：这一份"盘"上它就是单段贴尾，不该再报 137 段。
            return {"analysis": pack_analysis(self._applied_view())}
        self._params = PlanParams(
            max_segments=int(payload.get("max_segments") or self._params.max_segments)
        )
        self._cancel = False
        emit({"event": "stage", "text": "读取文件布局（演示）"})
        emit({"event": "stage", "text": "规划四个档位（演示）"})
        return {"analysis": pack_analysis(self._view(tier))}

    def _op_tier(self, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        tier = Tier(str(payload.get("tier") or "auto"))
        return {"analysis": pack_analysis(self._view(tier))}

    def _op_apply(self, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        view = self._view(self._tier)
        plan = view.plan
        if plan is None or not plan.ops:
            raise ValueError("没有可执行的计划")
        self._cancel = False

        def on_progress(progress) -> None:
            from ..contract.wire import pack_progress

            emit({"event": "progress", **pack_progress(progress)})

        def on_op(op, index: int, total: int) -> None:
            emit(_op_event("op_start", op, index, total))

        def on_op_done(op, index: int, total: int) -> None:
            emit(_op_event("op_done", op, index, total))

        executor = DemoExecutor(
            self._scene,
            delay_s=self._delay,
            on_progress=on_progress,
            on_op=on_op,
            on_op_done=on_op_done,
            should_cancel=lambda: self._cancel,
        )
        report = executor.run(plan)
        if report.ok and report.final_runs:
            self._applied = report.final_runs
        return {"report": pack_report(report)}

    def _op_cancel(self, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        self._cancel = True
        return {"cancelled": True}

    # -- 内部 -------------------------------------------------------------

    def _extents_for(self, volume: VolumeInfo):
        cached = self._extents.get(volume.letter)
        if cached is not None:
            return cached
        if volume.mount_point == self._scene.volume.mount_point:
            extents = tuple(self._scene.analysis.free.items)
        else:
            extents = _synthetic_free(volume)
        self._extents[volume.letter] = extents
        return extents

    def _applied_view(self) -> AnalysisView:
        from ..contract.models import FileInfo, FileRun

        runs = tuple(self._applied)
        old = self._scene.file
        size = sum(r.count for r in runs) * max(1, old.cluster_size)
        file = FileInfo.build(
            path=old.path,
            mount_point=old.mount_point,
            device_path=old.device_path,
            size_bytes=max(size, 0),
            cluster_size=old.cluster_size,
            runs=runs,
            attributes=old.attributes,
            mtime_ns=old.mtime_ns,
            volume_clusters=old.volume_clusters,
        )
        volume = self._scene.volume
        return AnalysisView(
            volume=volume,
            file=file,
            attempts={},
            requested_tier=Tier.AUTO,
            chosen_tier=Tier.AUTO,
            plan=Plan(
                volume=volume,
                file=file,
                tier=Tier.AUTO,
                ops=(),
                segments_after=len(runs),
                target_lcn=runs[0].lcn if runs else 0,
                target_span=sum(r.count for r in runs),
                distance_after=max(0, volume.total_clusters - file.last_lcn),
                after_runs=tuple(r.extent for r in runs),
                notes=("演示模式：这个文件已经整理过，无需再搬。",),
            ),
            occupancy=tuple(int(round(v * 1000)) for v in self._scene.analysis.occupancy),
            note="已经搬到卷尾，不需要再整理。",
        )

    def _view(self, tier: Tier) -> AnalysisView:
        analysis = self._scene.analysis
        if tier is Tier.AUTO:
            chosen_tier, attempt = choose_attempt(analysis.attempts, Tier.AUTO, self._params)
        else:
            chosen_tier, attempt = tier, analysis.attempts.get(tier)
        plan = None
        if attempt is not None and attempt.feasible:
            try:
                plan = make_plan(analysis.volume, analysis.file, attempt, analysis.free)
            except PlanError:
                plan = None
        return AnalysisView(
            volume=analysis.volume,
            file=analysis.file,
            attempts=dict(analysis.attempts),
            requested_tier=tier,
            chosen_tier=chosen_tier,
            plan=plan,
            occupancy=tuple(int(round(v * 1000)) for v in analysis.occupancy),
            warnings=tuple(analysis.warnings),
            note="演示模式：数据全部在内存里，不会碰任何真实磁盘。",
            elapsed_s=analysis.elapsed_s,
            blocker_extents=_blocker_extents(analysis),
        )


def _synthetic_free(volume: VolumeInfo):
    """给演示里的其它盘造一份"看起来像真的"的空闲分布。"""
    import random

    rng = random.Random(sum(ord(c) for c in volume.letter) * 31 + 7)
    target = max(1, int(volume.free_clusters))
    total = max(target, volume.total_clusters)
    out: list[Extent] = []
    cursor = max(1, total // 40)
    remaining = target
    while remaining > 0 and cursor < total:
        size = min(remaining, int(rng.uniform(0.002, 0.02) * total) + 8)
        out.append(Extent(cursor, size))
        remaining -= size
        cursor += size + int(rng.uniform(0.001, 0.01) * total) + 4
    return tuple(out)


Session = RemoteSession | LocalSession | DemoSession
