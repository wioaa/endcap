# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""演示场景与内存执行器：端到端验"137 段 → 1 段贴尾"。"""

from __future__ import annotations

from endcap.contract.models import Tier
from endcap.core.demo import DemoExecutor, build_demo_scene


def test_demo_scene_is_fragmented_and_tail_blocked():
    scene = build_demo_scene()
    a = scene.analysis
    assert a.file.run_count == 137
    assert a.file.frag_ratio > 0.5
    assert a.volume.total_clusters == 2 * 1024**4 // (64 * 1024)
    assert not a.attempts[Tier.SAFE].feasible
    assert not a.attempts[Tier.BALANCED].feasible
    assert a.attempts[Tier.COMPACT].feasible
    assert a.attempts[Tier.CLEAR].feasible
    assert a.chosen_tier is Tier.CLEAR
    assert a.plan is not None and a.plan.segments_after == 1


def test_demo_clear_plan_has_blockers_before_target():
    plan = build_demo_scene().analysis.plan
    assert plan is not None
    assert plan.blockers
    roles = [op.role for op in plan.ops]
    assert roles[-1] == "target"
    assert roles[:-1] and all(r == "blocker" for r in roles[:-1])
    assert plan.target_lcn + plan.file.allocated_clusters == plan.volume.total_clusters


def test_demo_executor_reaches_single_tail_segment():
    scene = build_demo_scene()
    plan = scene.analysis.plan
    assert plan is not None
    report = DemoExecutor(scene, delay_s=0.0).run(plan)
    assert report.state.value == "done"
    assert len(report.final_runs) == 1
    run = report.final_runs[0]
    assert run.count == plan.file.allocated_clusters
    assert run.lcn + run.count == scene.volume.total_clusters


def test_demo_compact_tier_keeps_three_segments():
    scene = build_demo_scene(tier=Tier.COMPACT)
    analysis = scene.analysis
    assert analysis.plan is not None
    assert analysis.plan.segments_after == 3
    report = DemoExecutor(scene, delay_s=0.0).run(analysis.plan)
    assert len(report.final_runs) == 3


def test_demo_cluster_conservation():
    scene = build_demo_scene()
    total = sum(r.count for r in scene.analysis.file.runs)
    report = DemoExecutor(scene, delay_s=0.0).run(scene.analysis.plan)
    assert sum(r.count for r in report.final_runs) == total
