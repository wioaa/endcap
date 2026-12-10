# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""执行层的会话状态机：一次连接内的盘、文件、分析与计划。

这一层刻意与"怎么通信"无关 —— 它只接受 ``(op, payload, emit)``，返回纯
数据。管道服务端、CLI、测试都复用它，所以**提权路径与普通路径跑的是同一
段逻辑**，不存在"界面上好好的、真跑起来另一套"。

三条边界：

1. **计划只存在执行层**。界面想换档位必须再发一次请求；它拿不到自由空间，
   也就无法自己编一份计划让管理员去执行。这是权限边界，不是设计洁癖。
2. **``apply`` 不接受客户端给的 ops**，只执行本会话里已经算好的那份计划。
3. 任何需要管理员的操作失败，都把原因原样带回界面（含 WinError），不吞。
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any, Callable

from ..contract.models import Extent, FindRules, Tier
from ..contract.wire import (
    AnalysisView,
    pack_analysis,
    pack_candidate,
    pack_file,
    pack_plan,
    pack_progress,
    pack_volume,
)
from ..core.analyzer import Analysis, AnalysisError, Analyzer, estimate_seconds
from ..core.bitmap import free_runs, occupancy_buckets
from ..core.executor import ExecutionReport, Executor
from ..core.fileprobe import FileProbeError, probe_file_with_volume
from ..core.finder import UnsupportedVolume, find_candidates
from ..core.planner import PlanError, PlanParams, choose_attempt, make_plan
from ..core.volumes import enumerate_volumes, probe_volume
from ..core.win32 import Win32Error, is_admin

__all__ = ["JobSession", "RequestError", "MAP_BUCKETS", "pack_report"]

#: 整盘地图的采样桶数。界面把桶重采样到自己的格子数：给得比格子多，
#: 换窗口尺寸时就不用重新扫描磁盘。
MAP_BUCKETS = 1536

Emit = Callable[[dict[str, Any]], None]


class RequestError(Exception):
    """请求无法完成。``message`` 是给用户看的，``code`` 给程序判断。"""

    def __init__(self, message: str, *, code: str = "error", needs_admin: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.needs_admin = needs_admin


class JobSession:
    def __init__(
        self,
        *,
        bitmap_reader=None,
        probe=None,
        executor_factory=None,
        finder=None,
        scan_time_limit: float = 120.0,
    ) -> None:
        self._read_bitmap = bitmap_reader
        self._probe = probe or probe_file_with_volume
        self._executor_factory = executor_factory
        self._find = finder or find_candidates
        self._scan_time_limit = scan_time_limit

        self._bitmap_cache: tuple[str, object] | None = None
        self._occupancy_mount = ""
        self._volume = None
        self._extents = ()
        self._occupancy: tuple[int, ...] = ()
        self._file = None
        self._analysis: Analysis | None = None
        self._plan = None
        self._tier = Tier.AUTO
        self._params = PlanParams()
        self._cancel = False
        self._busy = False

    # -- 元信息 -----------------------------------------------------------

    @property
    def elevated(self) -> bool:
        return is_admin()

    def call(self, op: str, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        handler = getattr(self, f"_op_{op}", None)
        if handler is None:
            raise RequestError(f"未知操作：{op}", code="unknown_op")
        return handler(payload or {}, emit)

    # -- 基础 -------------------------------------------------------------

    def _op_ping(self, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        return {
            "elevated": self.elevated,
            "has_volume": self._volume is not None,
            "has_file": self._file is not None,
            "busy": self._busy,
        }

    def _op_volumes(self, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        try:
            volumes = enumerate_volumes()
        except OSError as exc:  # pragma: no cover - 极端环境
            raise RequestError(f"枚举盘符失败：{exc}", code="enum_failed") from exc
        return {"volumes": [pack_volume(v) for v in volumes]}

    # -- 扫描 -------------------------------------------------------------

    def _op_scan(self, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        mount = str(payload.get("mount") or "")
        if not mount:
            raise RequestError("没有指定盘符", code="bad_request")
        volume = probe_volume(mount)
        if volume is None:
            raise RequestError(f"{mount} 不是可整理的本地盘", code="no_volume")
        started = time.monotonic()
        emit({"event": "stage", "text": f"读取 {volume.letter} 的卷位图"})
        bitmap = self._load_bitmap(volume)
        # 缓存给随后的 analyze：同一块盘再读一次位图在 7 TiB 上要多花一两秒。
        self._bitmap_cache = (volume.device_path, bitmap)
        emit({"event": "stage", "text": "整理空闲区间"})
        extents = free_runs(bitmap)
        total = int(getattr(bitmap, "total_clusters", volume.total_clusters))
        free_count = sum(e.length for e in extents)
        volume = replace(volume, total_clusters=total, free_clusters=free_count)
        self._volume = volume
        self._extents = tuple(extents)
        self._occupancy = tuple(
            int(round(v * 1000)) for v in occupancy_buckets(total, extents, MAP_BUCKETS)
        )
        self._occupancy_mount = volume.mount_point
        # 盘一换，之前对文件的分析就作废了。
        if self._file is not None and self._file.mount_point != volume.mount_point:
            self._file = None
            self._analysis = None
            self._plan = None
        return {
            "volume": pack_volume(volume),
            "occupancy": list(self._occupancy),
            "buckets": MAP_BUCKETS,
            "extent_count": len(extents),
            "elapsed_s": round(time.monotonic() - started, 2),
        }

    def _op_map(self, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        """任意区间的占用采样。放大到文件区时用，比整盘图细。"""
        if self._volume is None:
            raise RequestError("还没有扫描过磁盘", code="no_volume")
        start = int(payload.get("start") or 0)
        length = int(payload.get("length") or 0)
        buckets = int(payload.get("buckets") or 512)
        total = self._volume.total_clusters
        start = max(0, min(start, total))
        length = max(1, min(length, total - start))
        buckets = max(8, min(buckets, 4096))
        # 必须**裁剪**到窗口内再平移：直接减 start 会得到负起点，Extent 会拒绝。
        local = []
        for extent in self._extents:
            lo = max(extent.start, start)
            hi = min(extent.end, start + length)
            if hi > lo:
                local.append(Extent(lo - start, hi - lo))
        values = occupancy_buckets(length, local, buckets)
        # local 已经是"相对窗口"的坐标，别再拿绝对边界去裁一次。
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
        if not path:
            raise RequestError("没有指定文件", code="bad_request")
        try:
            file, volume = self._probe(path)
        except FileProbeError as exc:
            raise RequestError(str(exc), code="probe_failed") from exc
        except OSError as exc:
            # Win32Error 也是 OSError；探测失败的原因（无权限/非 NTFS/路径不存在）
            # 原样带回去，别在这里翻译成一句"失败"。
            message = getattr(exc, "message", str(exc))
            raise RequestError(message, code="probe_failed") from exc
        # 只读探测，不动会话里的卷状态：盘还没扫过时，会话不该假装有地图。
        return {"file": pack_file(file), "volume": pack_volume(volume)}

    # -- 自动找候选 -------------------------------------------------------

    def _op_find(self, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        """按规则全盘找"适合钉到卷尾"的文件，返回排名后的候选。

        规则由界面传（三档预设 + 可微调），这里只做范围钳制 —— 界面传 0 或负数
        不该让执行层去扫把整块盘都算成尾区。
        """
        mount = str(payload.get("mount") or "")
        if not mount:
            raise RequestError("没有指定盘符", code="bad_request")
        volume = self._volume
        if volume is None or volume.mount_point != mount:
            volume = probe_volume(mount)
            if volume is None:
                raise RequestError(f"{mount} 不是可整理的本地盘", code="no_volume")

        rules = FindRules(
            min_size_bytes=max(0, int(payload.get("min_size_bytes") or 0)),
            tail_percent=min(100.0, max(0.5, float(payload.get("tail_percent") or 12.5))),
            max_candidates=min(200, max(1, int(payload.get("max_candidates") or 40))),
            tail_filter=bool(payload.get("tail_filter")),
        )
        self._cancel = False
        started = time.monotonic()
        emit(
            {
                "event": "stage",
                "text": (
                    "正在遍历目录，只看卷尾附近的文件"
                    if rules.tail_filter
                    else "正在遍历目录，按大小筛候选文件"
                ),
            }
        )
        try:
            result = self._find(
                volume,
                rules,
                on_progress=lambda seen, text: emit(
                    {"event": "scan", "seen": seen, "text": text}
                ),
                should_cancel=lambda: self._cancel,
                time_limit_s=self._scan_time_limit,
            )
        except UnsupportedVolume as exc:
            # 卷不支持查询簇映射：这是「这块盘干不了」，不是「没找到」。
            raise RequestError(str(exc), code="unsupported_volume") from exc
        except OSError as exc:
            message = getattr(exc, "message", str(exc))
            raise RequestError(f"扫描失败：{message}", code="find_failed") from exc
        emit({"event": "stage", "text": "候选已排序"})
        return {
            "candidates": [pack_candidate(c) for c in result.candidates],
            "files_seen": result.files_seen,
            "big_files": result.big_files,
            "tail_clusters": result.tail_clusters,
            "elapsed_s": round(time.monotonic() - started, 2),
            "complete": result.complete,
            "note": result.note,
            "unreadable": result.unreadable,
            "tail_filtered": result.tail_filtered,
            "rules": {
                "min_size_bytes": rules.min_size_bytes,
                "tail_percent": rules.tail_percent,
                "tail_filter": rules.tail_filter,
            },
            "volume": pack_volume(volume),
        }

    # -- 分析 -------------------------------------------------------------

    def _op_analyze(self, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        path = str(payload.get("path") or "")
        if not path:
            raise RequestError("没有指定文件", code="bad_request")
        tier = Tier(str(payload.get("tier") or "auto"))
        self._params = PlanParams(
            max_segments=int(payload.get("max_segments") or self._params.max_segments)
        )
        self._tier = tier
        self._cancel = False
        started = time.monotonic()
        analyzer = Analyzer(bitmap_reader=self._read_bitmap_cached, probe=self._probe)
        try:
            analysis = analyzer.analyze(
                path,
                tier=tier,
                params=self._params,
                on_stage=lambda text: emit({"event": "stage", "text": text}),
                on_scan=lambda seen, text: emit({"event": "scan", "seen": seen, "text": text}),
                should_cancel=lambda: self._cancel,
                scan_time_limit=self._scan_time_limit,
            )
        except AnalysisError as exc:
            raise RequestError(
                exc.reason, code="analyze_failed", needs_admin=exc.needs_admin
            ) from exc
        self._analysis = analysis
        self._file = analysis.file
        self._volume = analysis.volume
        self._plan = analysis.plan
        self._tier = analysis.requested_tier
        emit({"event": "stage", "text": "规划完成"})
        return {"analysis": pack_analysis(self._view()), "elapsed_s": round(time.monotonic() - started, 2)}

    def _op_tier(self, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        """换档位 = 在执行层重算计划。界面不重算，因为它没有自由空间。"""
        if self._analysis is None:
            raise RequestError("还没有分析过文件", code="no_analysis")
        tier = Tier(str(payload.get("tier") or "auto"))
        analysis = self._analysis
        if tier is Tier.CLEAR and analysis.blockers is None and analysis.file is not None:
            # 清场要先扫挡路文件；缓存里没有就重跑一次完整分析（会扫描）。
            return self._op_analyze(
                {"path": analysis.file.path, "tier": tier.value}, emit
            )
        attempt = analysis.attempts.get(tier) if tier is not Tier.AUTO else None
        if tier is not Tier.AUTO and attempt is None:
            raise RequestError(f"没有「{tier.value}」这一档的结果", code="no_tier")
        chosen_tier, chosen = (
            choose_attempt(analysis.attempts, Tier.AUTO, self._params)
            if tier is Tier.AUTO
            else (tier, attempt)
        )
        plan = None
        if chosen is not None and chosen.feasible:
            try:
                plan = make_plan(analysis.volume, analysis.file, chosen, analysis.free)
            except PlanError as exc:
                raise RequestError(f"计划自检未通过：{exc}", code="plan_failed") from exc
        self._tier = tier
        self._plan = plan
        view = self._view(tier=tier, chosen=chosen_tier, plan=plan)
        return {"analysis": pack_analysis(view)}

    # -- 执行 -------------------------------------------------------------

    def _op_apply(self, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        if self._plan is None:
            raise RequestError("没有可执行的计划", code="no_plan")
        if self._busy:
            raise RequestError("已有任务在执行", code="busy")
        plan = self._plan
        self._busy = True
        self._cancel = False
        try:
            emit(
                {
                    "event": "stage",
                    "text": f"开始搬 {len(plan.ops)} 段，共 {plan.moved_clusters} 簇",
                }
            )
            executor = self._executor(emit)
            report = executor.run(plan)
        finally:
            self._busy = False
            self._bitmap_cache = None
        # 搬完之后文件布局已经变了：这份 analysis 与 plan 都不能再用。
        # 留着它最危险的地方是"换个档位再算一次"——那会拿旧 LCN 编出新计划。
        self._plan = None
        self._analysis = None
        return {"report": pack_report(report), "estimate_s": estimate_seconds(plan)}

    def _op_cancel(self, payload: dict[str, Any], emit: Emit) -> dict[str, Any]:
        self._cancel = True
        return {"cancelled": True}

    # -- 内部 -------------------------------------------------------------

    def _executor(self, emit: Emit):
        if self._executor_factory is not None:
            return self._executor_factory(emit)

        def on_progress(progress) -> None:
            emit({"event": "progress", **pack_progress(progress)})

        def on_op(op, index: int, total: int) -> None:
            emit(_op_event("op_start", op, index, total))

        def on_op_done(op, index: int, total: int) -> None:
            emit(_op_event("op_done", op, index, total))

        return Executor(
            on_progress=on_progress,
            on_op=on_op,
            on_op_done=on_op_done,
            should_cancel=lambda: self._cancel,
        )

    def _load_bitmap(self, volume):
        reader = self._read_bitmap
        if reader is None:
            from ..core.win32 import read_volume_bitmap

            reader = read_volume_bitmap
        try:
            return reader(volume.device_path, volume.total_clusters)
        except Win32Error as exc:
            raise RequestError(
                # 用 str(exc) 而不是 exc.message：后者把 WinError 码吞掉了，
                # 现场只剩一句「需要管理员权限」，而 0/5 之外的原因全都看不出来。
                f"读不到 {volume.letter} 的卷位图：{exc}",
                code="bitmap_failed",
                needs_admin=exc.winerror in (5, 0),
            ) from exc
        except OSError as exc:
            raise RequestError(f"读取卷位图失败：{exc}", code="bitmap_failed", needs_admin=True) from exc

    def _read_bitmap_cached(self, device_path: str, total: int):
        cached = self._bitmap_cache
        if cached is not None and cached[0] == device_path:
            return cached[1]
        reader = self._read_bitmap
        if reader is None:
            from ..core.win32 import read_volume_bitmap

            reader = read_volume_bitmap
        bitmap = reader(device_path, total)
        self._bitmap_cache = (device_path, bitmap)
        return bitmap

    def _view(self, *, tier: Tier | None = None, chosen: Tier | None = None, plan=None) -> AnalysisView:
        analysis = self._analysis
        assert analysis is not None
        if tier is None:
            tier = analysis.requested_tier
        if chosen is None:
            chosen = analysis.chosen_tier
        if plan is None and chosen is not Tier.AUTO:
            attempt = analysis.attempts.get(chosen)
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
            chosen_tier=chosen,
            plan=plan,
            occupancy=(
                self._occupancy
                if self._occupancy and self._occupancy_mount == analysis.volume.mount_point
                else tuple(int(round(v * 1000)) for v in analysis.occupancy)
            ),
            warnings=tuple(analysis.warnings),
            note=analysis.note,
            elapsed_s=analysis.elapsed_s,
            blocker_extents=_blocker_extents(analysis),
        )


def _op_event(kind: str, op, index: int, total: int) -> dict[str, Any]:
    return {
        "event": kind,
        "index": index,
        "total": total,
        "role": op.role,
        "path": op.path,
        "vcn": op.vcn,
        "count": op.count,
        "src_lcn": op.src_lcn,
        "dst_lcn": op.dst_lcn,
    }


def _blocker_extents(analysis: Analysis) -> tuple[Extent, ...]:
    """把扫描到的挡路文件压成簇区间，供地图标色。只取落在卷尾窗口里的。"""
    blockers = analysis.blockers
    if blockers is None or not blockers.spans:
        return ()
    file = analysis.file
    window = Extent(
        max(0, analysis.volume.total_clusters - file.allocated_clusters),
        file.allocated_clusters,
    )
    out: list[Extent] = []
    for span in blockers.spans:
        for run in span.runs:
            piece = Extent(run.lcn, run.count).intersection(window)
            if piece is not None:
                out.append(piece)
    return tuple(sorted(out, key=lambda e: e.start))


def pack_report(report: ExecutionReport) -> dict[str, Any]:
    return {
        "state": report.state.value,
        "label": report.state.label,
        "ok": report.ok,
        "ops_done": report.ops_done,
        "ops_total": report.ops_total,
        "message": report.message,
        "failed_ops": list(report.failed_ops),
        "final_runs": [[r.vcn, r.lcn, r.count] for r in report.final_runs],
        "duration_s": round(report.duration_s, 2),
    }
