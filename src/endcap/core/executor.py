# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""执行器：按计划逐段调用 ``FSCTL_MOVE_FILE``。

四条不许破的规矩（每条都对应一种能写坏数据的方式）：

1. **每一段搬之前重新查一次布局**。分析与执行之间可能过了几分钟，文件
   被别的程序改过、目标区被占 —— 计划里记的 LCN 就不作数了。
2. **搬完立刻复核**：查这个 VCN 区间现在是不是真的落在目标 LCN 上。只看
   ``DeviceIoControl`` 返回成功是不够的，成功只代表请求被接受。
3. **任何一段失败都不影响已完成的段**。``FSCTL_MOVE_FILE`` 是原子的，
   失败的那一段保持原样，文件不会"半段旧半段新"。
4. **取消只发生在两段之间**。中途打断会让"已完成/未完成"说不清。

单文件工具不需要断点：一次任务最多几十段，重跑一遍的成本远低于维护一份
断点文件的成本（旧项目为此付出了 ``plan_hash`` 与原子替换的复杂度）。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable

from ..contract.models import Extent, FileRun, MoveOp, Plan, Progress
from .bitmap import free_runs
from .freemap import FreeSpace
from .planner import validate_plan
from .win32 import (
    Win32Error,
    close_handle,
    move_file,
    open_file,
    open_volume,
    query_retrieval_pointers,
    read_volume_bitmap,
)

__all__ = ["JobState", "ExecutionReport", "Executor", "verify_final_layout"]


class JobState(str, Enum):
    DONE = "done"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def label(self) -> str:
        return {
            JobState.DONE: "已完成",
            JobState.PARTIAL: "部分完成",
            JobState.FAILED: "失败",
            JobState.CANCELLED: "已取消",
        }[self]


@dataclass(frozen=True, slots=True)
class ExecutionReport:
    state: JobState
    ops_done: int
    ops_total: int
    message: str = ""
    failed_ops: tuple[str, ...] = ()
    final_runs: tuple[FileRun, ...] = ()
    duration_s: float = 0.0

    @property
    def ok(self) -> bool:
        return self.state is JobState.DONE


class Executor:
    def __init__(
        self,
        *,
        on_progress: Callable[[Progress], None] | None = None,
        on_op: Callable[[MoveOp, int, int], None] | None = None,
        on_op_done: Callable[[MoveOp, int, int], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
        retries: int = 2,
    ) -> None:
        self._on_progress = on_progress
        self._on_op = on_op
        self._on_op_done = on_op_done
        self._should_cancel = should_cancel or (lambda: False)
        self._retries = max(0, retries)

    def run(self, plan: Plan) -> ExecutionReport:
        started = time.monotonic()
        if not plan.ops:
            return ExecutionReport(
                state=JobState.DONE,
                ops_done=0,
                ops_total=0,
                message="计划里没有需要搬的段",
                final_runs=self._query(plan.file.path),
                duration_s=time.monotonic() - started,
            )

        # 执行前再读一次位图，确认计划里的目标区**现在**还是空的。
        try:
            bitmap = read_volume_bitmap(plan.volume.device_path, plan.volume.total_clusters)
            fresh = FreeSpace(free_runs(bitmap), bitmap.total_clusters)
            validate_plan(plan.volume, plan.file, plan.ops, fresh)
        except (Win32Error, OSError) as exc:
            return self._fail(started, plan, 0, f"执行前复核失败：{exc}")
        except Exception as exc:  # PlanError
            return ExecutionReport(
                state=JobState.FAILED,
                ops_done=0,
                ops_total=len(plan.ops),
                message=f"磁盘布局在分析与执行之间变了，计划已作废：{exc}",
                duration_s=time.monotonic() - started,
            )

        sim = fresh
        volume_handle = 0
        handles: dict[str, int] = {}
        done = 0
        failed: list[str] = []
        total_clusters = sum(op.count for op in plan.ops)
        moved_clusters = 0

        try:
            volume_handle = open_volume(plan.volume.device_path, writable=True)
            for index, op in enumerate(plan.ops, start=1):
                if self._should_cancel():
                    return self._finish(
                        JobState.CANCELLED, plan, done, started, "已取消（已完成的部分保持有效）"
                    )
                if self._on_op is not None:
                    self._on_op(op, index, len(plan.ops))
                try:
                    handle = handles.get(op.path)
                    if handle is None:
                        handle = open_file(op.path, writable=True)
                        handles[op.path] = handle
                    self._execute_op(volume_handle, handle, op, sim)
                except Win32Error as exc:
                    if exc.error_class == "retryable" and self._retry(volume_handle, handles, op, sim):
                        pass
                    else:
                        failed.append(f"{op.path}：{exc}")
                        # 后面依赖这段源区/目标区的操作已经不可信，直接停。
                        return self._finish(
                            JobState.PARTIAL if done else JobState.FAILED,
                            plan,
                            done,
                            started,
                            f"第 {index}/{len(plan.ops)} 段失败：{exc}",
                            failed,
                            moved_clusters,
                        )
                done += 1
                moved_clusters += op.count
                if self._on_op_done is not None:
                    self._on_op_done(op, done, len(plan.ops))
                self._progress(plan, moved_clusters, total_clusters, started, op)

            state, message = self._verify_final(plan)
            return self._finish(state, plan, done, started, message, tuple(failed), moved_clusters)
        except OSError as exc:
            return self._finish(
                JobState.PARTIAL if done else JobState.FAILED,
                plan,
                done,
                started,
                f"无法开始执行：{exc}",
                tuple(failed),
                moved_clusters,
            )
        finally:
            for handle in handles.values():
                close_handle(handle)
            if volume_handle:
                close_handle(volume_handle)

    # -- 单段 -------------------------------------------------------------

    def _execute_op(self, volume_handle: int, handle: int, op: MoveOp, sim: FreeSpace) -> None:
        before = query_retrieval_pointers(handle)
        if not _range_allocated(before, op.vcn, op.count):
            raise Win32Error(
                f"{op.path} 的 VCN {op.vcn}+{op.count} 已不是连续布局（分析后被改动过），拒绝搬这一段",
                error_class="fatal",
            )
        if not sim.is_free(op.dst_lcn, op.count):
            raise Win32Error(f"目标区 {op.dst_extent} 已被占用", error_class="fatal")

        move_file(volume_handle, handle, op.vcn, op.dst_lcn, op.count)

        after = query_retrieval_pointers(handle)
        if not _range_at(after, op.vcn, op.count, op.dst_lcn):
            raise Win32Error(
                f"搬完复核不通过：VCN {op.vcn}+{op.count} 没落在 LCN {op.dst_lcn}",
                error_class="fatal",
            )

        sim.take(op.dst_lcn, op.count)
        if op.src_lcn:
            sim.add(Extent(op.src_lcn, op.count))

    def _retry(self, volume_handle: int, handles: dict[str, int], op: MoveOp, sim: FreeSpace) -> bool:
        for attempt in range(self._retries):
            time.sleep(0.4 * (attempt + 1))
            if self._should_cancel():
                return False
            handle = handles.get(op.path)
            if handle is None:
                return False
            try:
                self._execute_op(volume_handle, handle, op, sim)
                return True
            except Win32Error as exc:
                if exc.error_class != "retryable":
                    return False
        return False

    # -- 收尾 -------------------------------------------------------------

    def _verify_final(self, plan: Plan) -> tuple[JobState, str]:
        runs = self._query(plan.file.path)
        if not runs:
            return JobState.PARTIAL, "搬完了，但复查时读不到目标文件的簇映射"
        segments = len(runs)
        if segments != plan.segments_after:
            return (
                JobState.PARTIAL,
                f"搬完了，但最终是 {segments} 段（预期 {plan.segments_after} 段）。"
                "可能是期间有别的程序写入了这个文件。",
            )
        if plan.segments_after == 1 and runs[0].lcn != plan.target_lcn:
            return (
                JobState.PARTIAL,
                f"搬完了，但落点是 LCN {runs[0].lcn}（预期 {plan.target_lcn}）。",
            )
        return JobState.DONE, "全部搬到计划位置"

    def _finish(
        self,
        state: JobState,
        plan: Plan,
        done: int,
        started: float,
        message: str,
        failed: tuple[str, ...] = (),
        moved_clusters: int = 0,
    ) -> ExecutionReport:
        runs = self._query(plan.file.path)
        if moved_clusters:
            self._progress(
                plan,
                moved_clusters,
                sum(op.count for op in plan.ops),
                started,
                None,
            )
        return ExecutionReport(
            state=state,
            ops_done=done,
            ops_total=len(plan.ops),
            message=message,
            failed_ops=failed,
            final_runs=runs,
            duration_s=time.monotonic() - started,
        )

    def _fail(self, started: float, plan: Plan, done: int, message: str) -> ExecutionReport:
        return ExecutionReport(
            state=JobState.FAILED,
            ops_done=done,
            ops_total=len(plan.ops),
            message=message,
            duration_s=time.monotonic() - started,
        )

    def _progress(
        self,
        plan: Plan,
        done_clusters: int,
        total_clusters: int,
        started: float,
        op: MoveOp | None,
    ) -> None:
        if self._on_progress is None:
            return
        elapsed = max(1e-6, time.monotonic() - started)
        rate = done_clusters * plan.volume.cluster_size / elapsed / (1024 * 1024)
        remaining = max(0, total_clusters - done_clusters)
        eta = remaining * plan.volume.cluster_size / (rate * 1024 * 1024) if rate > 0.1 else 0.0
        self._on_progress(
            Progress(
                stage="moving",
                done_clusters=done_clusters,
                total_clusters=total_clusters,
                rate_mib_s=rate,
                eta_s=eta,
                message=(f"{op.role} · {op.path}" if op is not None else "收尾"),
            )
        )

    @staticmethod
    def _query(path: str) -> tuple[FileRun, ...]:
        handle = 0
        try:
            handle = open_file(path, writable=False, attributes_only=True)
            raw = query_retrieval_pointers(handle)
        except OSError:
            return ()
        finally:
            close_handle(handle)
        return tuple(
            FileRun(vcn=vcn, lcn=lcn, count=count) for vcn, lcn, count in raw if lcn >= 0
        )


def _range_allocated(runs: tuple[tuple[int, int, int], ...], vcn: int, count: int) -> bool:
    """``[vcn, vcn+count)`` 是不是**每个簇都已分配**。

    注意不能要求"整段落在同一个 run 里"：目标文件本来就是碎的，整段搬
    正是要把它压成一段。这里只拒绝含稀疏洞的区间 —— MOVE_FILE 跨洞搬
    会失败，与其让内核报错，不如自己先拦。
    """
    need = count
    for start_vcn, _lcn, length in runs:
        lo = max(vcn, start_vcn)
        hi = min(vcn + count, start_vcn + length)
        if hi > lo:
            need -= hi - lo
    return need <= 0


def _range_at(runs: tuple[tuple[int, int, int], ...], vcn: int, count: int, dst_lcn: int) -> bool:
    for start_vcn, lcn, length in runs:
        if start_vcn == vcn and length >= count and lcn == dst_lcn:
            return True
    return False


def verify_final_layout(plan: Plan) -> tuple[JobState, str]:
    """给界面/CLI 的低成本复查：只看目标文件现在几段、落点在哪。"""
    return Executor()._verify_final(plan)
