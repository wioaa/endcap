# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""命令行入口。

CLI 与界面走**同一条内核路径**：``Analyzer`` → ``make_plan`` → ``Executor``。
没有"给脚本用的简化版" —— 两套实现必然漂移，而搬簇漂移的代价是数据。
"""

from __future__ import annotations

import argparse
import sys

from . import APP_NAME, __version__
from .contract.models import TIER_BLURBS, TIER_LABELS, Tier
from .core.analyzer import AnalysisError, Analyzer, estimate_seconds
from .core.demo import DemoExecutor, build_demo_scene
from .core.executor import Executor, JobState
from .core.planner import PlanParams
from .core.volumes import enumerate_volumes
from .ui.format import fmt_bytes, fmt_count, fmt_duration, fmt_percent

__all__ = ["main"]


def _tier(value: str) -> Tier:
    try:
        return Tier(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"未知档位 {value}") from exc


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="endcap",
        description=f"{APP_NAME} {__version__} —— 把一个大文件搬到卷尾并压成连续段",
    )
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    sub = parser.add_subparsers(dest="command")

    gui = sub.add_parser("gui", help="图形界面")
    gui.add_argument("--demo", action="store_true", help="合成卷演示，不碰真实磁盘")
    gui.add_argument("--shot", metavar="PNG", help="截图后退出（视觉验收用）")
    gui.add_argument(
        "--script",
        choices=["", "scan", "analyzed", "move", "done"],
        default="",
        help="演示模式下自动走到某个状态再截图",
    )
    gui.add_argument("--shot-delay", type=int, default=0, help="截图前等待毫秒数")
    gui.add_argument("--demo-delay", type=float, default=0.12, help="演示搬簇每段延时（秒）")

    sub.add_parser("volumes", help="列出可整理的卷")

    probe = sub.add_parser("probe", help="看一个文件的碎片布局")
    probe.add_argument("file")

    plan = sub.add_parser("plan", help="分析并打印四个档位")
    plan.add_argument("file")
    plan.add_argument("--tier", type=_tier, default=Tier.AUTO)
    plan.add_argument("--segments", type=int, default=4, help="紧凑/清场最多分段")
    plan.add_argument("--json", action="store_true", help="输出 JSON")

    apply_cmd = sub.add_parser("apply", help="按方案执行搬簇")
    apply_cmd.add_argument("file")
    apply_cmd.add_argument("--tier", type=_tier, default=Tier.AUTO)
    apply_cmd.add_argument("--segments", type=int, default=4)
    apply_cmd.add_argument("--yes", action="store_true", help="跳过确认")

    sub.add_parser("demo", help="跑一遍合成卷的四档规划与模拟搬运")
    sub.add_parser("selftest", help="合成卷端到端自检")
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command in (None, "gui"):
        from .ui.app import run_gui

        return run_gui(
            demo=bool(getattr(args, "demo", False)),
            shot=getattr(args, "shot", None),
            script=str(getattr(args, "script", "") or ""),
            demo_delay=float(getattr(args, "demo_delay", 0.12) or 0.12),
            shot_delay=(getattr(args, "shot_delay", 0) or None),
        )
    if args.command == "volumes":
        return _cmd_volumes()
    if args.command == "probe":
        return _cmd_probe(args.file)
    if args.command == "plan":
        return _cmd_plan(args)
    if args.command == "apply":
        return _cmd_apply(args)
    if args.command == "demo":
        return _cmd_demo()
    if args.command == "selftest":
        return _cmd_selftest()
    parser.print_help()
    return 1


def _cmd_volumes() -> int:
    volumes = enumerate_volumes()
    if not volumes:
        print("没有找到可整理的本地卷")
        return 1
    print(f"{'盘符':<5} {'标签':<16} {'文件系统':<8} {'簇':>8} {'总容量':>12} {'空闲':>12} {'已用':>7}")
    for v in volumes:
        used = 1 - v.free_clusters / max(1, v.total_clusters)
        print(
            f"{v.letter:<5} {(v.label or '未命名'):<16} {v.filesystem:<8} "
            f"{fmt_bytes(v.cluster_size, digits=0):>8} {fmt_bytes(v.total_bytes):>12} "
            f"{fmt_bytes(v.free_bytes):>12} {fmt_percent(used, digits=0):>7}"
        )
    return 0


def _cmd_probe(path: str) -> int:
    from .core.fileprobe import FileProbeError, probe_file_with_volume

    try:
        file, volume = probe_file_with_volume(path)
    except FileProbeError as exc:
        print(f"[失败] {exc}")
        return 1
    print(f"文件   {file.path}")
    print(f"卷     {volume.mount_point} {volume.label} ({volume.filesystem}, {fmt_bytes(volume.cluster_size, digits=0)} 簇)")
    print(f"大小   {fmt_bytes(file.size_bytes)}")
    print(f"布局   {fmt_count(file.run_count)} 段 · 已分配 {fmt_bytes(file.allocated_clusters * file.cluster_size)}")
    print(f"碎片   间隙 {fmt_bytes(file.gap_clusters * file.cluster_size)} · 碎片率 {fmt_percent(file.frag_ratio)}")
    print(f"位置   首簇 {fmt_count(file.first_lcn)} · 末簇 {fmt_count(file.last_lcn)} · 距卷尾 {fmt_bytes(file.tail_gap_bytes)}")
    if file.has_sparse:
        print("注意   文件含稀疏洞，分段档位不开放")
    for index, run in enumerate(sorted(file.runs, key=lambda r: -r.count)[:5], start=1):
        print(f"  第 {index} 大段：{fmt_bytes(run.count * file.cluster_size)} · LCN {fmt_count(run.lcn)}")
    return 0


def _analyze(path: str, tier: Tier, segments: int):
    analyzer = Analyzer()
    return analyzer.analyze(path, tier=tier, params=PlanParams(max_segments=segments))


def _print_attempts(analysis) -> None:
    for tier in (Tier.SAFE, Tier.BALANCED, Tier.COMPACT, Tier.CLEAR):
        attempt = analysis.attempts.get(tier)
        if attempt is None:
            continue
        head = f"{TIER_LABELS[tier]:<2}"
        if attempt.feasible:
            extra = f" · 额外搬 {len(attempt.blockers)} 个文件 {fmt_bytes(attempt.blocker_bytes)}" if attempt.blockers else ""
            print(
                f"  {head} 可行 · {attempt.segments_after} 段 · "
                f"{'贴尾' if attempt.distance_after == 0 else '距尾 ' + fmt_bytes(attempt.distance_after * analysis.volume.cluster_size)}"
                f"{extra}"
            )
        else:
            print(f"  {head} 不可行 — {attempt.reason}")


def _cmd_plan(args) -> int:
    import json

    try:
        analysis = _analyze(args.file, args.tier, args.segments)
    except AnalysisError as exc:
        print(f"[失败] {exc.reason}")
        return 1
    if args.json:
        payload = {
            "volume": analysis.volume.to_dict(),
            "file": analysis.file.to_dict(),
            "chosen": analysis.chosen_tier.value,
            "attempts": {t.value: p.to_dict() for t, p in analysis.attempts.items()},
            "plan": analysis.plan.to_dict() if analysis.plan else None,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if analysis.plan else 2

    print(f"卷     {analysis.volume.mount_point} {analysis.volume.label}")
    print(f"文件   {analysis.file.path}")
    print(f"       {fmt_count(analysis.file.run_count)} 段 · {fmt_bytes(analysis.file.size_bytes)} · 碎片率 {fmt_percent(analysis.file.frag_ratio)}")
    print("档位：")
    _print_attempts(analysis)
    for warning in analysis.warnings:
        print(f"注意   {warning}")
    if analysis.plan is None:
        print(f"结论   没有可行方案（{analysis.note or '卷尾附近缺少空间'}）")
        return 2
    plan = analysis.plan
    print(
        f"结论   {TIER_LABELS[analysis.chosen_tier]} · {plan.segments_after} 段 · "
        f"落点 LCN {fmt_count(plan.target_lcn)} · 预计 {fmt_duration(estimate_seconds(plan))}"
    )
    for op in plan.ops:
        print(f"  op {op.role:<7} VCN {fmt_count(op.vcn):>10}+{fmt_count(op.count):<10} → LCN {fmt_count(op.dst_lcn)}")
    return 0


def _cmd_apply(args) -> int:
    try:
        analysis = _analyze(args.file, args.tier, args.segments)
    except AnalysisError as exc:
        print(f"[失败] {exc.reason}")
        return 1
    if analysis.plan is None:
        print(f"[没有方案] {analysis.note or '四个档位都不可行'}")
        return 2
    plan = analysis.plan
    print(f"方案 {TIER_LABELS[analysis.chosen_tier]} · {plan.segments_after} 段 · {fmt_bytes(plan.moved_bytes)}")
    if plan.blockers:
        print(f"清场会额外搬动 {len(plan.blockers)} 个文件：")
        for path in plan.blockers:
            print(f"  - {path}")
    if not args.yes:
        print("这是预览。确认加 --yes 执行。")
        return 1

    report = Executor().run(plan)
    print(f"结果 {report.state.label}：{report.message}")
    print(f"段数 {len(report.final_runs)} · 耗时 {fmt_duration(report.duration_s)}")
    for line in report.failed_ops:
        print(f"  ! {line}")
    return 0 if report.state is JobState.DONE else 1


def _cmd_demo() -> int:
    scene = build_demo_scene()
    analysis = scene.analysis
    print(f"演示卷 {analysis.volume.letter} · {fmt_bytes(analysis.volume.total_bytes)}")
    print(f"文件   {analysis.file.run_count} 段 · {fmt_bytes(analysis.file.size_bytes)} · 碎片率 {fmt_percent(analysis.file.frag_ratio)}")
    _print_attempts(analysis)
    print(f"自动选择 {TIER_LABELS[analysis.chosen_tier]}")
    if analysis.plan:
        for op in analysis.plan.ops:
            print(f"  op {op.role:<7} VCN {fmt_count(op.vcn):>10}+{fmt_count(op.count):<10} → LCN {fmt_count(op.dst_lcn)}")
    return 0


def _cmd_selftest() -> int:
    scene = build_demo_scene()
    plan = scene.analysis.plan
    if plan is None:
        print("[FAIL] 演示场景没有产生方案")
        return 1
    report = DemoExecutor(scene, delay_s=0.0).run(plan)
    ok = report.state is JobState.DONE and len(report.final_runs) == 1
    if not ok:
        print(f"[FAIL] {report.state.value} · {report.message} · {len(report.final_runs)} 段")
        return 1
    run = report.final_runs[0]
    tail_ok = run.lcn + run.count == scene.analysis.volume.total_clusters
    print(f"[PASS] {len(plan.ops)} 段操作 → 1 段，{fmt_bytes(run.count * scene.analysis.volume.cluster_size)}")
    print(f"       落点 LCN {fmt_count(run.lcn)}，贴尾={tail_ok}")
    return 0 if tail_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
