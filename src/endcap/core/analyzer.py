# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""分析与预演：把「选一个文件」变成「四档方案 + 一个建议」。

这一层是内核里唯一同时接触设备与规划的模块。它不碰 Qt，界面通过回调
拿进度；因此 CLI、测试、无头脚本能用同一条路径。

分析为什么需要管理员：规划必须知道**哪儿是空的**，来源只有卷位图
（``FSCTL_GET_VOLUME_BITMAP``），而打开卷句柄本身就要管理员。文件自己
的碎片布局不需要权限，但"只看文件、不看空位"编不出任何落点 —— 与其给
一个假预演，不如明确要求提权。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from typing import Callable

from ..contract.models import (
    Extent,
    FileInfo,
    Plan,
    Tier,
    TierPlan,
    VolumeInfo,
)
from .bitmap import free_runs, occupancy_buckets
from .fileprobe import FileProbeError, probe_file_with_volume
from .freemap import FreeSpace
from .planner import (
    BlockerSpan,
    PlanError,
    PlanParams,
    already_optimal,
    choose_attempt,
    make_plan,
    noop_plan,
    plan_all,
    plan_tier,
)
from .safety import check_target
from .scan import ScanResult, scan_blockers
from .win32 import Win32Error, read_volume_bitmap

__all__ = ["Analysis", "AnalysisError", "Analyzer", "estimate_seconds"]


class AnalysisError(Exception):
    """分析无法继续。``reason`` 是给用户看的一句话，不是堆栈。"""

    def __init__(self, reason: str, *, needs_admin: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.needs_admin = needs_admin


@dataclass(frozen=True, slots=True)
class Analysis:
    volume: VolumeInfo
    file: FileInfo
    free: FreeSpace
    attempts: dict[Tier, TierPlan]
    requested_tier: Tier
    chosen_tier: Tier
    plan: Plan | None
    occupancy: tuple[float, ...]
    blockers: ScanResult | None
    warnings: tuple[str, ...]
    elapsed_s: float
    note: str = ""

    @property
    def choice(self) -> TierPlan | None:
        if self.chosen_tier is Tier.AUTO:
            return None
        return self.attempts.get(self.chosen_tier)

    @property
    def needs_clear_scan(self) -> bool:
        return self.blockers is None

    def feasible_tiers(self) -> tuple[Tier, ...]:
        return tuple(t for t in (Tier.SAFE, Tier.BALANCED, Tier.COMPACT, Tier.CLEAR) if self.attempts[t].feasible)


class Analyzer:
    """可注入位图读取器，便于在合成卷上做端到端测试。"""

    def __init__(
        self,
        *,
        bitmap_reader: Callable[[str, int], object] | None = None,
        probe: Callable[[str], tuple[FileInfo, VolumeInfo]] | None = None,
    ) -> None:
        self._read_bitmap = bitmap_reader or read_volume_bitmap
        self._probe = probe or probe_file_with_volume

    def analyze(
        self,
        path: str,
        *,
        tier: Tier = Tier.AUTO,
        params: PlanParams = PlanParams(),
        on_stage: Callable[[str], None] | None = None,
        on_scan: Callable[[int, str], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
        scan_time_limit: float = 120.0,
    ) -> Analysis:
        started = time.monotonic()
        warnings: list[str] = []
        notes: list[str] = []

        def stage(text: str) -> None:
            if on_stage is not None:
                on_stage(text)
            if should_cancel is not None and should_cancel():
                raise AnalysisError("已取消")

        stage("读取文件布局")
        try:
            file, volume = self._probe(path)
        except FileProbeError as exc:
            raise AnalysisError(str(exc)) from exc

        verdict = check_target(file, volume)
        if not verdict.ok:
            raise AnalysisError(verdict.reason)
        if verdict.warning:
            warnings.append(verdict.warning)

        if not volume.supports_move:
            raise AnalysisError(f"{volume.mount_point} 不是 NTFS，不能搬簇")

        stage("读取卷位图（需要管理员）")
        try:
            bitmap = self._read_bitmap(volume.device_path, volume.total_clusters)
        except Win32Error as exc:
            raise AnalysisError(
                f"读不到 {volume.letter} 的卷位图：{exc.message}。搬簇必须知道哪些簇是空的，"
                "而打开卷句柄需要管理员权限。",
                needs_admin=exc.winerror in (5, 0),
            ) from exc
        except OSError as exc:
            raise AnalysisError(f"读取卷位图失败：{exc}", needs_admin=True) from exc

        total = int(getattr(bitmap, "total_clusters", volume.total_clusters))
        free_count = int(getattr(bitmap, "free_clusters", volume.free_clusters))
        volume = replace(volume, total_clusters=total, free_clusters=free_count)
        file = replace(file, volume_clusters=total)

        stage("整理空闲区间")
        extents = free_runs(bitmap)  # type: ignore[arg-type]
        free = FreeSpace(extents, total)
        occupancy = tuple(occupancy_buckets(total, extents))

        if should_cancel is not None and should_cancel():
            raise AnalysisError("已取消")

        if already_optimal(file, volume):
            notes.append("文件已经单段贴尾，不需要搬迁。")
            return Analysis(
                volume=volume,
                file=file,
                free=free,
                attempts={t: TierPlan(tier=t, feasible=False, reason="文件已贴尾") for t in (Tier.SAFE, Tier.BALANCED, Tier.COMPACT, Tier.CLEAR)},
                requested_tier=tier,
                chosen_tier=Tier.AUTO,
                plan=noop_plan(volume, file),
                occupancy=occupancy,
                blockers=None,
                warnings=tuple(warnings),
                elapsed_s=time.monotonic() - started,
                note="无需搬迁",
            )

        stage("规划四个档位")
        attempts = plan_all(volume, file, free, params, blockers=None)

        # 什么时候值得花几分钟去扫"谁挡在卷尾"：
        #   * 用户明确点了清场；
        #   * 自动档在保守/均衡都失败后，如果紧凑要拆成 3 段以上，单段贴尾
        #     的收益才足以抵掉一次扫描。紧凑两段就能解决时，不去扫。
        # 扫描本身可取消、有时限；扫不完就判清场不可行，绝不拿半份归属去规划。
        compact_attempt = attempts.get(Tier.COMPACT)
        needs_clear = compact_attempt is None or not compact_attempt.feasible or compact_attempt.segments_after > 2
        need_scan = tier is Tier.CLEAR or (
            tier is Tier.AUTO
            and not any(attempts[t].feasible for t in (Tier.SAFE, Tier.BALANCED))
            and needs_clear
        )
        blockers: ScanResult | None = None
        if need_scan:
            stage("扫描卷尾挡路文件（清场档）")
            blockers = scan_blockers(
                volume,
                Extent(max(0, total - file.allocated_clusters), file.allocated_clusters),
                exclude=(file.path,),
                on_progress=on_scan,
                should_cancel=should_cancel,
                time_limit_s=scan_time_limit,
            )
            attempts[Tier.CLEAR] = plan_tier(
                volume, file, free, Tier.CLEAR, params, blockers.spans
            )
            if blockers.protected:
                warnings.append(
                    f"卷尾有 {len(blockers.protected)} 个受保护文件（系统/重解析点），清场档不会动它们。"
                )
                if attempts[Tier.CLEAR].feasible:
                    # 这些文件的簇还在窗口里，搬完 blocker 也凑不出完整空闲；
                    # 与其让 make_plan 在自检时炸掉，不如现在就说清为什么不行。
                    attempts[Tier.CLEAR] = replace(
                        attempts[Tier.CLEAR],
                        feasible=False,
                        ops=(),
                        reason="卷尾有受保护文件挡路（系统文件 / 重解析点），清场档不能动它们。",
                    )
            if not blockers.complete:
                warnings.append(f"挡路扫描不完整：{blockers.note}。清场结果可能不可靠。")
                attempts[Tier.CLEAR] = replace(
                    attempts[Tier.CLEAR],
                    feasible=False,
                    reason=f"挡路扫描不完整（{blockers.note}），不敢据此清场。",
                )

        chosen_tier, tier_plan = choose_attempt(attempts, tier, params)
        plan: Plan | None = None
        if tier_plan is not None and tier_plan.feasible:
            try:
                plan = make_plan(volume, file, tier_plan, free)
            except PlanError as exc:
                attempts[tier_plan.tier] = replace(
                    tier_plan, feasible=False, ops=(), reason=f"计划自检未通过：{exc}"
                )
                tier_plan = attempts[tier_plan.tier]
                notes.append(tier_plan.reason)
        if tier_plan is None:
            if tier is Tier.AUTO:
                notes.append("四个档位都不可行：卷尾附近没有可用空间，或文件太大。")
        elif not tier_plan.feasible:
            notes.append(tier_plan.reason)

        return Analysis(
            volume=volume,
            file=file,
            free=free,
            attempts=attempts,
            requested_tier=tier,
            chosen_tier=chosen_tier,
            plan=plan,
            occupancy=occupancy,
            blockers=blockers,
            warnings=tuple(warnings),
            elapsed_s=time.monotonic() - started,
            note="；".join(notes),
        )


def estimate_seconds(plan: Plan, *, rate_mib_s: float = 400.0) -> float:
    """粗估耗时。搬簇是内核复制，机械盘 120~200、SATA SSD 400~550、
    NVMe 1500+。这里给一个中间值并明确标"估算"，不假装精确。"""
    mib = plan.moved_bytes / (1024 * 1024)
    return max(2.0, mib / max(1.0, rate_mib_s))
