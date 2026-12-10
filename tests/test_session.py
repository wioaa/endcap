# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""执行层会话：在不碰真实磁盘的前提下走完 scan → map → analyze → tier → apply。

手法是把三个外部依赖换掉：

* ``bitmap_reader`` —— 用合成的卷位图，代替 ``FSCTL_GET_VOLUME_BITMAP``；
* ``probe``         —— 用固定的文件布局，代替读真实 runlist；
* ``executor_factory`` —— 用内存执行器，代替 ``FSCTL_MOVE_FILE``。

换掉的只是"怎么读写磁盘"，规划、选档、事件流、错误处理全是生产代码。
"""

from __future__ import annotations

import pytest

from endcap.contract.models import (
    Extent,
    FileInfo,
    FileRun,
    Plan,
    Tier,
    VolumeInfo,
)
from endcap.contract.wire import unpack_analysis, unpack_volume
from endcap.core.executor import ExecutionReport, JobState
from endcap.core.win32 import VolumeBitmap
from endcap.daemon.session import MAP_BUCKETS, JobSession, RequestError

CLUSTER = 4096
TOTAL = 20_000


def make_bitmap(total: int, used: list[Extent]) -> VolumeBitmap:
    bits = bytearray((total + 7) // 8)
    for extent in used:
        for lcn in range(extent.start, min(extent.end, total)):
            bits[lcn >> 3] |= 1 << (lcn & 7)
    used_count = sum(1 for b in bits for i in range(8) if b & (1 << i))
    return VolumeBitmap(0, bytes(bits), total, total - used_count)


def make_volume() -> VolumeInfo:
    return VolumeInfo("D:\\", "\\\\.\\D:", "TEST", "NTFS", CLUSTER, TOTAL, 0)


def make_file(runs: tuple[FileRun, ...], size_clusters: int) -> FileInfo:
    return FileInfo.build(
        path="D:\\data\\big.bin",
        mount_point="D:\\",
        device_path="\\\\.\\D:",
        size_bytes=size_clusters * CLUSTER,
        cluster_size=CLUSTER,
        runs=runs,
        volume_clusters=TOTAL,
    )


class FakeExecutor:
    def __init__(self, emit) -> None:
        self._emit = emit
        self.seen: list[Plan] = []

    def run(self, plan: Plan) -> ExecutionReport:
        self.seen.append(plan)
        total = sum(op.count for op in plan.ops)
        for index, op in enumerate(plan.ops, start=1):
            self._emit({"event": "op_start", "index": index, "total": len(plan.ops),
                        "role": op.role, "path": op.path, "count": op.count,
                        "src_lcn": op.src_lcn, "dst_lcn": op.dst_lcn})
            self._emit({"event": "progress", "stage": "moving", "done_clusters": op.count,
                        "total_clusters": total, "rate_mib_s": 400.0, "eta_s": 0.0})
            self._emit({"event": "op_done", "index": index, "total": len(plan.ops),
                        "role": op.role, "path": op.path, "count": op.count,
                        "src_lcn": op.src_lcn, "dst_lcn": op.dst_lcn})
        return ExecutionReport(
            state=JobState.DONE,
            ops_done=len(plan.ops),
            ops_total=len(plan.ops),
            message="完成",
            final_runs=plan.after_runs and tuple(
                FileRun(i, e.start, e.length) for i, e in enumerate(plan.after_runs)
            ) or (),
            duration_s=0.5,
        )


def build_session(*, free_tail: int = 2000, runs=None) -> tuple[JobSession, list[dict]]:
    runs = runs or ((0, 100, 60), (60, 5000, 40))
    used = [Extent(r[1], r[2]) for r in runs]
    used.append(Extent(0, 20))
    if free_tail < 2000:
        # 在卷尾放一个挡路的小文件
        used.append(Extent(TOTAL - free_tail - 50, 50))
    bitmap = make_bitmap(TOTAL, used)
    file = make_file(tuple(FileRun(*r) for r in runs), sum(r[2] for r in runs))
    volume = make_volume()
    events: list[dict] = []
    holder: dict[str, object] = {}

    def factory(emit):
        executor = FakeExecutor(emit)
        holder["executor"] = executor
        return executor

    session = JobSession(
        bitmap_reader=lambda device, total: bitmap,
        probe=lambda path: (file, volume),
        executor_factory=factory,
    )
    session._events = events  # type: ignore[attr-defined]
    session._holder = holder  # type: ignore[attr-defined]
    return session, events


def test_scan_reports_volume_and_occupancy():
    session, events = build_session()
    data = session.call("scan", {"mount": "D:\\"}, events.append)
    volume = unpack_volume(data["volume"])
    assert volume.total_clusters == TOTAL
    assert volume.free_clusters == TOTAL - 120
    assert len(data["occupancy"]) == MAP_BUCKETS
    assert data["extent_count"] >= 2
    assert any(e.get("event") == "stage" for e in events)


def test_map_slice_is_normalized_to_the_window():
    session, events = build_session()
    session.call("scan", {"mount": "D:\\"}, events.append)
    data = session.call("map", {"start": 4900, "length": 200, "buckets": 40}, events.append)
    assert data["start"] == 4900 and data["length"] == 200
    assert len(data["occupancy"]) == 40
    # 窗口 4900..5100 里只有文件的第二段 5000..5040 被占
    assert data["used_clusters"] == 40
    assert data["free_clusters"] == 200 - 40


def test_map_before_scan_is_an_error():
    session, events = build_session()
    with pytest.raises(RequestError) as info:
        session.call("map", {"start": 0, "length": 10, "buckets": 8}, events.append)
    assert info.value.code == "no_volume"


def test_analyze_plans_all_tiers():
    session, events = build_session()
    session.call("scan", {"mount": "D:\\"}, events.append)
    data = session.call("analyze", {"path": "D:\\data\\big.bin", "tier": "auto"}, events.append)
    view = unpack_analysis(data["analysis"])
    assert set(view.attempts) == {Tier.SAFE, Tier.BALANCED, Tier.COMPACT, Tier.CLEAR}
    # 卷尾有 2000 簇连续空闲，100 簇的文件在保守档就能贴尾
    assert view.attempts[Tier.SAFE].feasible
    assert view.chosen_tier is Tier.SAFE
    assert view.plan is not None and view.plan.segments_after == 1
    assert view.plan.distance_after == 0


def test_tier_switch_replans_without_client_state():
    session, events = build_session()
    session.call("scan", {"mount": "D:\\"}, events.append)
    session.call("analyze", {"path": "D:\\data\\big.bin", "tier": "auto"}, events.append)
    data = session.call("tier", {"tier": "compact"}, events.append)
    view = unpack_analysis(data["analysis"])
    assert view.requested_tier is Tier.COMPACT
    assert view.plan is not None and view.plan.segments_after >= 1


def test_tier_before_analyze_is_rejected():
    session, events = build_session()
    with pytest.raises(RequestError) as info:
        session.call("tier", {"tier": "compact"}, events.append)
    assert info.value.code == "no_analysis"


def test_apply_emits_op_events_and_reports_done():
    session, events = build_session()
    session.call("scan", {"mount": "D:\\"}, events.append)
    session.call("analyze", {"path": "D:\\data\\big.bin", "tier": "auto"}, events.append)
    events.clear()
    data = session.call("apply", {}, events.append)
    report = data["report"]
    assert report["state"] == "done"
    assert report["ops_done"] == report["ops_total"] >= 1
    kinds = [e["event"] for e in events]
    assert kinds.count("op_start") == report["ops_total"]
    assert kinds.count("op_done") == report["ops_total"]
    assert "progress" in kinds


def test_apply_without_plan_is_rejected():
    session, events = build_session()
    with pytest.raises(RequestError) as info:
        session.call("apply", {}, events.append)
    assert info.value.code == "no_plan"


def test_unknown_op_is_rejected():
    session, events = build_session()
    with pytest.raises(RequestError) as info:
        session.call("rm_rf", {}, events.append)
    assert info.value.code == "unknown_op"


def test_probe_error_becomes_request_error():
    def boom(path: str):
        raise OSError("读不到")

    session = JobSession(bitmap_reader=lambda *a: None, probe=boom)
    with pytest.raises(RequestError):
        session.call("probe", {"path": "D:\\x"}, lambda event: None)


def test_analysis_is_dropped_after_apply():
    """搬完之后旧计划必须作废 —— 拿旧 LCN 再算一次会给出错的落点。"""
    session, events = build_session()
    session.call("scan", {"mount": "D:\\"}, events.append)
    session.call("analyze", {"path": "D:\\data\\big.bin", "tier": "auto"}, events.append)
    session.call("apply", {}, events.append)
    with pytest.raises(RequestError) as info:
        session.call("tier", {"tier": "compact"}, events.append)
    assert info.value.code == "no_analysis"


def test_scan_caches_bitmap_for_analyze():
    """扫描时读到的位图不该在随后的分析里再读一遍。"""
    reads: list[str] = []

    def reader(device: str, total: int):
        reads.append(device)
        used = [Extent(0, 20), Extent(100, 60), Extent(5000, 40)]
        return make_bitmap(TOTAL, used)

    file = make_file(((FileRun(0, 100, 60), FileRun(60, 5000, 40))), 100)
    session = JobSession(bitmap_reader=reader, probe=lambda path: (file, make_volume()))
    events: list[dict] = []
    session.call("scan", {"mount": "D:\\"}, events.append)
    session.call("analyze", {"path": "D:\\data\\big.bin", "tier": "auto"}, events.append)
    assert len(reads) == 1, f"位图被读了 {len(reads)} 次"


def test_demo_reports_single_run_after_applying():
    """演示模式搬完再分析，必须看到"1 段"，而不是又回到 137 段。"""
    from endcap.contract.wire import unpack_analysis
    from endcap.ui.session import DemoSession

    session = DemoSession(delay_s=0.0)
    mount = "I:" + chr(92)
    session.call("scan", {"mount": mount}, lambda event: None)
    first = unpack_analysis(
        session.call("analyze", {"path": mount + "x.mkv", "tier": "auto"}, lambda event: None)[
            "analysis"
        ]
    )
    assert first.file.run_count > 100
    session.call("apply", {}, lambda event: None)
    again = unpack_analysis(
        session.call("analyze", {"path": mount + "x.mkv", "tier": "auto"}, lambda event: None)[
            "analysis"
        ]
    )
    assert again.file.run_count == 1
    assert again.plan is not None and not again.plan.ops


# --------------------------------------------------------------------------
# 自动找候选
# --------------------------------------------------------------------------


def test_find_returns_ranked_candidates_and_rules_echo():
    """``find`` 只做转手：规则钳制 + 打包 + 元信息，排名由 finder 给。"""
    from endcap.contract.models import Candidate
    from endcap.contract.wire import unpack_candidate
    from endcap.core.finder import FindResult

    seen_rules = {}
    events: list[dict] = []

    def fake_find(vol, rules, *, on_progress=None, should_cancel=None, time_limit_s=0):
        seen_rules["rules"] = rules
        if on_progress:
            on_progress(120, "扫到一半")
        return FindResult(
            candidates=(
                Candidate("D:/data/a.bin", 8 * CLUSTER, 3, 0, 8.0),
                Candidate("D:/data/b.bin", 4 * CLUSTER, 1, 40, 0.5),
            ),
            files_seen=900,
            big_files=2,
            tail_clusters=2500,
            elapsed_s=1.5,
            complete=True,
        )

    session = JobSession(finder=fake_find, scan_time_limit=30)
    data = session.call(
        "find",
        {"mount": "D:/", "min_size_bytes": 1024, "tail_percent": 12.5},
        events.append,
    )
    assert seen_rules["rules"].min_size_bytes == 1024
    assert seen_rules["rules"].tail_percent == 12.5
    assert [unpack_candidate(c).path for c in data["candidates"]] == [
        "D:/data/a.bin",
        "D:/data/b.bin",
    ]
    assert data["files_seen"] == 900 and data["big_files"] == 2
    assert data["complete"] is True
    assert any(e.get("event") == "scan" for e in events)


def test_find_clamps_absurd_rules():
    """界面传 0 / 负数 / 超大值都要被钳到能跑的范围内，不能让执行层去扫整块盘。"""
    from endcap.core.finder import FindResult

    seen = {}
    events: list[dict] = []

    def fake_find(vol, rules, **kwargs):
        seen["rules"] = rules
        return FindResult((), 0, 0, 0, 0.0, True)

    session = JobSession(finder=fake_find)
    session.call("find", {"mount": "D:/", "min_size_bytes": -5, "tail_percent": 0}, events.append)
    assert seen["rules"].min_size_bytes == 0
    assert seen["rules"].tail_percent >= 0.5

    session.call(
        "find", {"mount": "D:/", "tail_percent": 500, "max_candidates": 9999}, events.append
    )
    assert seen["rules"].tail_percent == 100.0
    assert seen["rules"].max_candidates == 200


def test_find_without_mount_is_rejected():
    session = JobSession(finder=lambda *a, **k: None)
    with pytest.raises(RequestError) as info:
        session.call("find", {}, lambda event: None)
    assert info.value.code == "bad_request"


def test_find_passes_tail_filter_and_echoes_it():
    """尾区过滤是独立开关：界面开 / 关必须原样传到 finder，并回显在规则里。"""
    from endcap.core.finder import FindResult

    seen: dict[str, object] = {}

    def fake_find(vol, rules, **kwargs):
        seen["rules"] = rules
        return FindResult((), 0, 0, 0, 0.0, True)

    session = JobSession(finder=fake_find)
    data = session.call(
        "find",
        {"mount": "D:/", "min_size_bytes": 1024, "tail_percent": 12.5, "tail_filter": True},
        lambda event: None,
    )
    rules = seen["rules"]
    assert rules.tail_filter is True
    assert data["rules"]["tail_filter"] is True
    assert data["tail_filtered"] is False, "FindResult 没给就是没过滤"

    session.call("find", {"mount": "D:/", "tail_filter": False}, lambda event: None)
    assert seen["rules"].tail_filter is False


def test_find_maps_unsupported_volume_to_its_own_code():
    """卷不支持查询簇映射 ≠ 没找到候选：要给界面一个能解释的错误码。"""
    from endcap.core.finder import UnsupportedVolume

    def boom(*args, **kwargs):
        raise UnsupportedVolume("D: 的文件系统不支持查询文件簇布局（WinError 1）")

    session = JobSession(finder=boom)
    with pytest.raises(RequestError) as info:
        session.call("find", {"mount": "D:/"}, lambda event: None)
    assert info.value.code == "unsupported_volume"
    assert "不支持" in str(info.value)
