# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""帧协议与模型编解码。

这一层出错的后果是"界面显示的和执行层算的不是一回事"，所以正反两个方向
都要逐字段验一遍，而不是只断言"能解析"。
"""

from __future__ import annotations

import pytest

from endcap.contract.models import (
    Extent,
    FileInfo,
    FileRun,
    MoveOp,
    Plan,
    Tier,
    TierPlan,
    VolumeInfo,
)
from endcap.contract.wire import (
    AnalysisView,
    FrameDecoder,
    ProtocolError,
    decode_frame,
    encode_frame,
    pack_analysis,
    pack_file,
    pack_plan,
    pack_volume,
    unpack_analysis,
    unpack_file,
    unpack_plan,
    unpack_volume,
)


def volume() -> VolumeInfo:
    return VolumeInfo("D:\\", "\\\\.\\D:", "DATA", "NTFS", 4096, 10_000, 4_000, note="测试卷")


def file_info() -> FileInfo:
    runs = (FileRun(0, 100, 60), FileRun(60, 500, 40))
    return FileInfo.build(
        path="D:\\a.mkv",
        mount_point="D:\\",
        device_path="\\\\.\\D:",
        size_bytes=100 * 4096,
        cluster_size=4096,
        runs=runs,
        volume_clusters=10_000,
    )


def test_frame_roundtrip_handles_split_and_batched_reads():
    blob = encode_frame({"id": 1, "op": "ping"}) + encode_frame({"id": 2, "op": "scan"})
    decoder = FrameDecoder()
    assert decoder.feed(blob[:3]) == [], "半帧不该提前吐出"
    first = decoder.feed(blob[3:20])
    second = decoder.feed(blob[20:])
    assert [m["op"] for m in first + second] == ["ping", "scan"]


def test_multibyte_text_survives():
    message = {"path": "D:\\电影\\合集.mkv", "note": "中文不能乱码"}
    assert decode_frame(encode_frame(message)) == message


def test_frame_rejects_absurd_length():
    decoder = FrameDecoder(max_bytes=1024)
    with pytest.raises(ProtocolError):
        decoder.feed(b"\xff\xff\xff\xff" + b"x")
    with pytest.raises(ProtocolError):
        FrameDecoder().feed(b"\x00\x00\x00\x00")


def test_volume_roundtrip():
    assert unpack_volume(pack_volume(volume())) == volume()


def test_file_roundtrip_keeps_runs_and_derived():
    original = file_info()
    restored = unpack_file(pack_file(original))
    assert restored.runs == original.runs
    assert restored.run_count == original.run_count
    assert restored.span_clusters == original.span_clusters
    assert restored.frag_ratio == pytest.approx(original.frag_ratio)


def test_analysis_roundtrip_carries_every_tier():
    plan = Plan(
        volume=volume(),
        file=file_info(),
        tier=Tier.SAFE,
        ops=(MoveOp("D:\\a.mkv", 0, 100, 9000, "target", 100),),
        segments_after=1,
        target_lcn=9000,
        target_span=100,
        distance_after=0,
        after_runs=(Extent(9000, 100),),
        blocker_bytes=1024,
    )
    attempts = {
        Tier.SAFE: TierPlan(tier=Tier.SAFE, feasible=True, segments_after=1, target_lcn=9000),
        Tier.BALANCED: TierPlan(
            tier=Tier.BALANCED, feasible=False, reason="尾部窗口里没有整段空闲"
        ),
        Tier.COMPACT: TierPlan(tier=Tier.COMPACT, feasible=False, reason="装不下"),
        Tier.CLEAR: TierPlan(tier=Tier.CLEAR, feasible=False, reason="没扫描"),
    }
    view = AnalysisView(
        volume=volume(),
        file=file_info(),
        attempts=attempts,
        requested_tier=Tier.AUTO,
        chosen_tier=Tier.SAFE,
        plan=plan,
        occupancy=(0, 500, 1000),
        warnings=("文件较小",),
        note="自动选了保守",
        elapsed_s=1.25,
        blocker_extents=(Extent(9900, 20),),
    )
    restored = unpack_analysis(pack_analysis(view))
    assert restored.chosen_tier is Tier.SAFE
    assert restored.plan is not None and restored.plan.ops[0].dst_lcn == 9000
    assert restored.attempts[Tier.BALANCED].reason.startswith("尾部窗口")
    assert restored.occupancy == (0, 500, 1000)
    assert restored.blocker_extents == (Extent(9900, 20),)
    assert restored.warnings == ("文件较小",)


def test_analysis_survives_missing_tier():
    """执行层少给一档时，界面该显示"不可行"而不是崩掉。"""
    view = AnalysisView(
        volume=volume(),
        file=file_info(),
        attempts={Tier.SAFE: TierPlan(tier=Tier.SAFE, feasible=True)},
        requested_tier=Tier.AUTO,
        chosen_tier=Tier.SAFE,
        plan=None,
        occupancy=(),
    )
    raw = pack_analysis(view)
    raw["attempts"].pop("safe")
    restored = unpack_analysis(raw)
    assert set(restored.attempts) == {Tier.SAFE, Tier.BALANCED, Tier.COMPACT, Tier.CLEAR}
    assert not restored.attempts[Tier.SAFE].feasible


def test_plan_roundtrip_keeps_window_and_hash():
    plan = Plan(
        volume=volume(),
        file=file_info(),
        tier=Tier.CLEAR,
        ops=(MoveOp("D:\\a.mkv", 0, 60, 9000, "target", 100),),
        segments_after=2,
        target_lcn=9000,
        target_span=60,
        distance_after=940,
        after_runs=(Extent(9000, 60), Extent(9060, 40)),
        blockers=("D:\\b.bin",),
        blocker_bytes=4096,
        window=Extent(9000, 100),
    )
    restored = unpack_plan(pack_plan(plan))
    assert restored.window == Extent(9000, 100)
    assert restored.blockers == ("D:\\b.bin",)
    assert restored.plan_hash == plan.plan_hash
