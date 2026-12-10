# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""界面与执行层之间的数据格式：帧编码 + 模型编解码。

为什么要把编解码单独放一层：执行层（管理员）与界面层（普通用户）是两个
进程，中间只允许传**纯数据**。任何一边直接 pickle 或传递对象，都会把
两个进程的类定义绑死 —— 升级一半就崩。

帧格式是 ``4 字节小端长度 + UTF-8 JSON``。没有用 pickle 的三个理由：
跨版本不安全、体积大、出问题时人眼看不见。
"""

from __future__ import annotations

import json
import struct
from json import JSONDecodeError
from typing import Any, Iterable

from .models import (
    Extent,
    FileInfo,
    FileRun,
    MoveOp,
    Plan,
    Tier,
    TierPlan,
    VolumeInfo,
)

__all__ = [
    "AnalysisView",
    "FrameDecoder",
    "ProtocolError",
    "decode_frame",
    "encode_frame",
    "pack_analysis",
    "pack_candidate",
    "pack_extents",
    "pack_file",
    "pack_plan",
    "pack_progress",
    "pack_tierplan",
    "pack_volume",
    "unpack_analysis",
    "unpack_candidate",
    "unpack_extents",
    "unpack_file",
    "unpack_plan",
    "unpack_tierplan",
    "unpack_volume",
]

#: 单帧上限。分析结果含 2048 个占用率、上千段 runs，正常几 MB；超过它只可能
#: 是协议错乱或对端被替换，直接断开比继续解析安全。
MAX_FRAME_BYTES = 32 * 1024 * 1024


class ProtocolError(Exception):
    """帧格式错误。不可恢复，调用方应断开连接。"""


def encode_frame(obj: dict[str, Any]) -> bytes:
    payload = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(payload) > MAX_FRAME_BYTES:
        raise ProtocolError(f"消息太大：{len(payload)} 字节")
    return struct.pack("<I", len(payload)) + payload


class FrameDecoder:
    """把字节流切成消息。支持一次读到半帧、一次读到多帧。"""

    def __init__(self, max_bytes: int = MAX_FRAME_BYTES) -> None:
        self._buffer = bytearray()
        self._max = max_bytes

    def feed(self, chunk: bytes) -> list[dict[str, Any]]:
        self._buffer.extend(chunk)
        out: list[dict[str, Any]] = []
        while True:
            if len(self._buffer) < 4:
                return out
            (size,) = struct.unpack_from("<I", self._buffer, 0)
            if size == 0:
                raise ProtocolError("收到空帧")
            if size > self._max:
                raise ProtocolError(f"帧长度 {size} 超出上限 {self._max}")
            if len(self._buffer) < 4 + size:
                return out
            body = bytes(self._buffer[4 : 4 + size])
            del self._buffer[: 4 + size]
            try:
                message = json.loads(body.decode("utf-8"))
            except (JSONDecodeError, UnicodeDecodeError) as exc:
                raise ProtocolError(f"帧不是合法 JSON：{exc}") from exc
            if not isinstance(message, dict):
                raise ProtocolError("帧内容必须是对象")
            out.append(message)


def decode_frame(blob: bytes) -> dict[str, Any]:
    """单帧解码，测试与 CLI 用。多余字节视为错误。"""
    messages = FrameDecoder().feed(blob)
    if len(messages) != 1:
        raise ProtocolError(f"期望 1 帧，实际 {len(messages)} 帧")
    return messages[0]


# --------------------------------------------------------------------------
# 模型
# --------------------------------------------------------------------------


def pack_extents(extents: Iterable[Extent]) -> list[list[int]]:
    return [[e.start, e.length] for e in extents]


def unpack_extents(raw: Iterable[Iterable[int]]) -> tuple[Extent, ...]:
    return tuple(Extent(int(a), int(b)) for a, b in raw)


def pack_volume(volume: VolumeInfo) -> dict[str, Any]:
    return {
        "mount_point": volume.mount_point,
        "device_path": volume.device_path,
        "label": volume.label,
        "filesystem": volume.filesystem,
        "cluster_size": volume.cluster_size,
        "total_clusters": volume.total_clusters,
        "free_clusters": volume.free_clusters,
        "is_system": volume.is_system,
        "removable": volume.removable,
        "note": volume.note,
    }


def unpack_volume(raw: dict[str, Any]) -> VolumeInfo:
    return VolumeInfo(
        mount_point=str(raw["mount_point"]),
        device_path=str(raw["device_path"]),
        label=str(raw.get("label", "")),
        filesystem=str(raw["filesystem"]),
        cluster_size=int(raw["cluster_size"]),
        total_clusters=int(raw["total_clusters"]),
        free_clusters=int(raw["free_clusters"]),
        is_system=bool(raw.get("is_system", False)),
        removable=bool(raw.get("removable", False)),
        note=str(raw.get("note", "")),
    )


def pack_file(file: FileInfo) -> dict[str, Any]:
    return {
        "path": file.path,
        "mount_point": file.mount_point,
        "device_path": file.device_path,
        "size_bytes": file.size_bytes,
        "cluster_size": file.cluster_size,
        "runs": [[r.vcn, r.lcn, r.count] for r in file.runs],
        "attributes": file.attributes,
        "mtime_ns": file.mtime_ns,
        "has_sparse": file.has_sparse,
        "volume_clusters": file.volume_clusters,
    }


def unpack_file(raw: dict[str, Any]) -> FileInfo:
    return FileInfo.build(
        path=str(raw["path"]),
        mount_point=str(raw["mount_point"]),
        device_path=str(raw["device_path"]),
        size_bytes=int(raw["size_bytes"]),
        cluster_size=int(raw["cluster_size"]),
        runs=tuple(FileRun(int(a), int(b), int(c)) for a, b, c in raw.get("runs", [])),
        attributes=int(raw.get("attributes", 0)),
        mtime_ns=int(raw.get("mtime_ns", 0)),
        has_sparse=bool(raw.get("has_sparse", False)),
        volume_clusters=int(raw.get("volume_clusters", 0)),
    )


def _pack_op(op: MoveOp) -> dict[str, Any]:
    return {
        "path": op.path,
        "vcn": op.vcn,
        "count": op.count,
        "dst_lcn": op.dst_lcn,
        "role": op.role,
        "src_lcn": op.src_lcn,
    }


def _unpack_op(raw: dict[str, Any]) -> MoveOp:
    return MoveOp(
        path=str(raw["path"]),
        vcn=int(raw["vcn"]),
        count=int(raw["count"]),
        dst_lcn=int(raw["dst_lcn"]),
        role=str(raw.get("role", "target")),
        src_lcn=int(raw.get("src_lcn", 0)),
    )


def pack_tierplan(plan: TierPlan) -> dict[str, Any]:
    return {
        "tier": plan.tier.value,
        "feasible": plan.feasible,
        "reason": plan.reason,
        "notes": list(plan.notes),
        "segments_after": plan.segments_after,
        "target_lcn": plan.target_lcn,
        "target_span": plan.target_span,
        "distance_after": plan.distance_after,
        "blockers": list(plan.blockers),
        "blocker_bytes": plan.blocker_bytes,
        "window": None if plan.window is None else [plan.window.start, plan.window.length],
        "moved_clusters": plan.moved_clusters,
        "after_runs": pack_extents(plan.after_runs),
    }


def unpack_tierplan(raw: dict[str, Any]) -> TierPlan:
    window = raw.get("window")
    return TierPlan(
        tier=Tier(raw["tier"]),
        feasible=bool(raw["feasible"]),
        reason=str(raw.get("reason", "")),
        notes=tuple(raw.get("notes", ())),
        after_runs=unpack_extents(raw.get("after_runs", ())),
        segments_after=int(raw.get("segments_after", 0)),
        target_lcn=int(raw.get("target_lcn", 0)),
        target_span=int(raw.get("target_span", 0)),
        distance_after=int(raw.get("distance_after", 0)),
        blockers=tuple(raw.get("blockers", ())),
        blocker_bytes=int(raw.get("blocker_bytes", 0)),
        window=None if window is None else Extent(int(window[0]), int(window[1])),
        moved_clusters=int(raw.get("moved_clusters", 0)),
    )


def pack_plan(plan: Plan) -> dict[str, Any]:
    return {
        "volume": pack_volume(plan.volume),
        "file": pack_file(plan.file),
        "tier": plan.tier.value,
        "ops": [_pack_op(op) for op in plan.ops],
        "segments_after": plan.segments_after,
        "target_lcn": plan.target_lcn,
        "target_span": plan.target_span,
        "distance_after": plan.distance_after,
        "after_runs": pack_extents(plan.after_runs),
        "blockers": list(plan.blockers),
        "blocker_bytes": plan.blocker_bytes,
        "notes": list(plan.notes),
        "window": None if plan.window is None else [plan.window.start, plan.window.length],
    }


def unpack_plan(raw: dict[str, Any]) -> Plan:
    window = raw.get("window")
    return Plan(
        volume=unpack_volume(raw["volume"]),
        file=unpack_file(raw["file"]),
        tier=Tier(raw["tier"]),
        ops=tuple(_unpack_op(op) for op in raw.get("ops", ())),
        segments_after=int(raw["segments_after"]),
        target_lcn=int(raw.get("target_lcn", 0)),
        target_span=int(raw.get("target_span", 0)),
        distance_after=int(raw.get("distance_after", 0)),
        after_runs=unpack_extents(raw.get("after_runs", ())),
        blockers=tuple(raw.get("blockers", ())),
        blocker_bytes=int(raw.get("blocker_bytes", 0)),
        notes=tuple(raw.get("notes", ())),
        window=None if window is None else Extent(int(window[0]), int(window[1])),
    )


def pack_progress(progress) -> dict[str, Any]:
    return {
        "stage": progress.stage,
        "done_clusters": progress.done_clusters,
        "total_clusters": progress.total_clusters,
        "rate_mib_s": round(progress.rate_mib_s, 1),
        "eta_s": round(progress.eta_s, 1),
        "message": progress.message,
    }


# --------------------------------------------------------------------------
# 分析视图
# --------------------------------------------------------------------------


class AnalysisView:
    """界面拿得到的分析结果：**没有** FreeSpace，也没有位图。

    界面不该重算计划 —— 重算就要自由空间，要自由空间就要管理员。所以档位
    切换是一次远程请求，界面只负责显示 ``plan``。这个约束换来的是：界面
    进程永远不需要提权，也不需要持有几十万条空闲区间。
    """

    __slots__ = (
        "volume",
        "file",
        "attempts",
        "requested_tier",
        "chosen_tier",
        "plan",
        "occupancy",
        "warnings",
        "note",
        "elapsed_s",
        "blocker_extents",
    )

    def __init__(
        self,
        *,
        volume: VolumeInfo,
        file: FileInfo,
        attempts: dict[Tier, TierPlan],
        requested_tier: Tier,
        chosen_tier: Tier,
        plan: Plan | None,
        occupancy: tuple[int, ...],
        warnings: tuple[str, ...] = (),
        note: str = "",
        elapsed_s: float = 0.0,
        blocker_extents: tuple[Extent, ...] = (),
    ) -> None:
        self.volume = volume
        self.file = file
        self.attempts = attempts
        self.requested_tier = requested_tier
        self.chosen_tier = chosen_tier
        self.plan = plan
        self.occupancy = occupancy
        self.warnings = warnings
        self.note = note
        self.elapsed_s = elapsed_s
        # 清场档要挪走的文件占的簇。地图上标成琥珀色，让"要动别人"看得见。
        self.blocker_extents = blocker_extents

    @property
    def choice(self) -> TierPlan | None:
        if self.chosen_tier is Tier.AUTO:
            return None
        return self.attempts.get(self.chosen_tier)

    @property
    def needs_move(self) -> bool:
        return self.plan is not None and bool(self.plan.ops)

    def with_tier(self, tier: Tier, attempt: TierPlan | None, plan: Plan | None) -> "AnalysisView":
        return AnalysisView(
            volume=self.volume,
            file=self.file,
            attempts=self.attempts,
            requested_tier=tier,
            chosen_tier=tier,
            plan=plan,
            occupancy=self.occupancy,
            warnings=self.warnings,
            note=self.note,
            elapsed_s=self.elapsed_s,
            blocker_extents=self.blocker_extents,
        )


def pack_analysis(view: AnalysisView) -> dict[str, Any]:
    return {
        "volume": pack_volume(view.volume),
        "file": pack_file(view.file),
        "attempts": {tier.value: pack_tierplan(p) for tier, p in view.attempts.items()},
        "requested_tier": view.requested_tier.value,
        "chosen_tier": view.chosen_tier.value,
        "plan": None if view.plan is None else pack_plan(view.plan),
        "occupancy": list(view.occupancy),
        "warnings": list(view.warnings),
        "note": view.note,
        "elapsed_s": round(view.elapsed_s, 2),
        "blocker_extents": pack_extents(view.blocker_extents),
    }


def unpack_analysis(raw: dict[str, Any]) -> AnalysisView:
    attempts: dict[Tier, TierPlan] = {}
    for key, value in raw.get("attempts", {}).items():
        plan = unpack_tierplan(value)
        attempts[plan.tier] = plan
    # 协议缺档位不该让界面崩：补齐成"不可行"，至少能解释。
    for tier in (Tier.SAFE, Tier.BALANCED, Tier.COMPACT, Tier.CLEAR):
        attempts.setdefault(
            tier, TierPlan(tier=tier, feasible=False, reason="执行层没有返回这一档")
        )
    return AnalysisView(
        volume=unpack_volume(raw["volume"]),
        file=unpack_file(raw["file"]),
        attempts=attempts,
        requested_tier=Tier(raw.get("requested_tier", "auto")),
        chosen_tier=Tier(raw.get("chosen_tier", "auto")),
        plan=None if raw.get("plan") is None else unpack_plan(raw["plan"]),
        occupancy=tuple(int(v) for v in raw.get("occupancy", ())),
        warnings=tuple(raw.get("warnings", ())),
        note=str(raw.get("note", "")),
        elapsed_s=float(raw.get("elapsed_s", 0.0)),
        blocker_extents=unpack_extents(raw.get("blocker_extents", ())),
    )


def pack_candidate(candidate) -> dict[str, Any]:
    return {
        "path": candidate.path,
        "size_bytes": candidate.size_bytes,
        "runs": candidate.runs,
        "distance_clusters": candidate.distance_clusters,
        "score": candidate.score,
    }


def unpack_candidate(raw: dict[str, Any]):
    from .models import Candidate

    return Candidate(
        path=str(raw["path"]),
        size_bytes=int(raw["size_bytes"]),
        runs=int(raw.get("runs", 0)),
        distance_clusters=int(raw.get("distance_clusters", 0)),
        score=float(raw.get("score", 0.0)),
    )
