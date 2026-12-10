# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""自动找候选：规则模型 + 全盘筛选 + 排名。"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

from ..contract.models import Candidate, Extent, FindRules, VolumeInfo
from .safety import is_protected
from .walk import iter_files
from .win32 import close_handle, open_file, query_retrieval_pointers

__all__ = [
    "DEFAULT_TIME_LIMIT_S",
    "FindResult",
    "PRESETS",
    "PRESET_LABELS",
    "SORT_LABELS",
    "SORT_PRESETS",
    "find_candidates",
    "order_candidates",
    "window_of",
]

#: 一轮扫描最多跑多久。7 TiB 的盘走完目录树可能要好几分钟；超时**带着已找到的
#: 结果**返回并标注不完整 —— 候选只是"建议"，给半份也比让人干等强。
DEFAULT_TIME_LIMIT_S = 180.0

MIB = 1024 * 1024
GIB = 1024 * MIB

#: 卷不支持查询簇映射时 FSCTL 回的码：``ERROR_INVALID_FUNCTION`` /
#: ``ERROR_NOT_SUPPORTED``。空量句柄能开、但 FSCTL 一律失败。
_UNSUPPORTED_VOLUME = frozenset({1, 50})

#: 连续几个文件都撞上同一个「不支持」，就当是卷的问题而不是个别文件。
_UNSUPPORTED_STRIKES = 3

#: 三档预设。语义：**只看够大的、离卷尾够近的**。
#:
#: * ``loose``  —— 扫得宽，多数盘都能翻出几个候选；
#: * ``normal`` —— 默认值；
#: * ``strict`` —— 只要大的、且已经贴着卷尾的（搬起来最省）。
#:
#: ``tail_percent`` 用**占卷容量的百分比**而不是绝对字节：4 TiB 和 256 GiB 的盘
#: 用同一套数字都说得通。
PRESETS: dict[str, FindRules] = {
    "loose": FindRules(min_size_bytes=512 * MIB, tail_percent=25.0),
    "normal": FindRules(min_size_bytes=1 * GIB, tail_percent=12.5),
    "strict": FindRules(min_size_bytes=2 * GIB, tail_percent=5.0),
}

#: 界面上的叫法。
PRESET_LABELS: dict[str, str] = {
    "loose": "宽松",
    "normal": "标准",
    "strict": "严格",
}

#: 队列的处理顺序。候选只有一个排序，但「先搬哪个」和「排第几」不是一回事：
#: 排名看的是收益/代价，队列还要考虑先后顺序带来的时间感。
#:
#: * ``score``     —— 与扫描结果一致（大小 ÷ 距离），均衡；
#: * ``size_desc`` —— 大的先搬，单位时间腾出的卷尾最多；
#: * ``size_asc``  —— 小的先搬，队列前几分钟就能看到完成，适合先验证；
#: * ``distance``  —— 已经贴着卷尾的先搬，单次要跨的距离最短。
SORT_PRESETS: tuple[str, ...] = ("score", "size_desc", "size_asc", "distance")

SORT_LABELS: dict[str, str] = {
    "score": "综合评分",
    "size_desc": "大文件优先",
    "size_asc": "小文件优先",
    "distance": "距卷尾最近",
}


def order_candidates(
    candidates: tuple[Candidate, ...] | list[Candidate], preset: str
) -> list[Candidate]:
    """按预设重排队列。未知预设退回 ``score``，调用方不必先校验。"""
    items = list(candidates)
    if preset == "size_desc":
        items.sort(key=lambda c: (-c.size_bytes, c.distance_clusters, c.path))
    elif preset == "size_asc":
        items.sort(key=lambda c: (c.size_bytes, c.distance_clusters, c.path))
    elif preset == "distance":
        items.sort(key=lambda c: (c.distance_clusters, -c.size_bytes, c.path))
    else:
        items.sort(key=lambda c: (-c.score, c.distance_clusters, -c.size_bytes, c.path))
    return items


@dataclass(frozen=True, slots=True)
class FindResult:
    candidates: tuple[Candidate, ...]
    files_seen: int
    big_files: int
    tail_clusters: int
    elapsed_s: float
    complete: bool
    note: str = ""
    #: 打开了但读不到簇映射的文件数（被别的进程独占、权限不够等）。
    unreadable: int = 0
    #: 有没有真的按尾区筛过。``False`` 时候选可以是卷上任意位置的。
    tail_filtered: bool = False

    @property
    def best(self) -> Candidate | None:
        return self.candidates[0] if self.candidates else None


class UnsupportedVolume(RuntimeError):
    """这块卷的文件系统不支持 ``FSCTL_GET_RETRIEVAL_POINTERS``。

    典型是虚拟卷、部分网络卷与某些非 NTFS 实现：句柄能打开，FSCTL 一律回
    ``ERROR_INVALID_FUNCTION``。这种盘上「按簇布局找文件」根本无从谈起，
    必须在**前几个文件**就失败退出，而不是扫完整棵目录树再报「没找到候选」。
    """


def find_candidates(
    volume: VolumeInfo,
    rules: FindRules,
    *,
    on_progress: Callable[[int, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    time_limit_s: float = DEFAULT_TIME_LIMIT_S,
) -> FindResult:
    """按规则在整卷找"适合钉到卷尾"的文件，按 ``score`` 降序返回。

    两段式，**顺序很要紧**：

    1. 走目录树，按**大小**筛（``os.scandir`` 的 ``st_size`` 是现成的，不额外
       花系统调用）。百万文件的卷上这一步就砍掉 99.9%；
    2. 只对通过大小门槛的少数文件查簇映射（``FSCTL_GET_RETRIEVAL_POINTERS``），
       算出它最后一段结束在哪儿、离卷尾多远，再按距离筛。

    反过来（先查簇映射再筛大小）在 7 TiB 盘上等于要跑上百万次 ioctl。
    """
    started = time.monotonic()
    total = volume.total_clusters
    tail_clusters = max(1, int(total * rules.tail_percent / 100.0))
    tail_start = max(0, total - tail_clusters)
    cluster_bytes = max(1, volume.cluster_size)
    use_tail_filter = bool(rules.tail_filter and rules.tail_percent < 100.0)

    seen = 0
    big = 0
    unreadable = 0
    unsupported = 0
    found: list[Candidate] = []
    complete = True
    note = ""

    for path, size, attributes in iter_files(volume.mount_point):
        if should_cancel is not None and should_cancel():
            complete = False
            note = "扫描被取消"
            break
        if time.monotonic() - started > time_limit_s:
            complete = False
            note = f"超过 {time_limit_s:.0f} 秒，只扫了一部分目录"
            break

        seen += 1
        if size < rules.min_size_bytes:
            continue
        big += 1
        if on_progress is not None and big % 16 == 0:
            on_progress(seen, path)

        blocked, _why = is_protected(path, attributes)
        if blocked:
            continue
        try:
            layout = _last_end(path)
        except OSError as exc:
            winerror = getattr(exc, "winerror", 0)
            if winerror in _UNSUPPORTED_VOLUME:
                # 前几个文件就连着吃同一个错误，说明不是个别文件的问题：
                # 这块卷不支持查询簇映射，继续扫只会白等。
                unsupported += 1
                if unsupported >= _UNSUPPORTED_STRIKES:
                    raise UnsupportedVolume(
                        f"{volume.letter} 的文件系统不支持查询文件簇布局"
                        f"（WinError {winerror}），自动找在这块盘上用不了"
                    ) from exc
            unreadable += 1
            continue
        if layout is None:
            unreadable += 1
            continue
        last_end, runs = layout
        distance = max(0, total - last_end)
        if use_tail_filter and last_end <= tail_start:
            # 整个文件都在尾区之外：用户要的是"只留贴着卷尾的"。
            continue
        found.append(
            Candidate(
                path=path,
                size_bytes=int(size),
                runs=runs,
                distance_clusters=distance,
                # 收益 / 代价：卷尾能钉住多少数据 ÷ 要跨多远。分母加 1 是为了
                # 让"最后一段正好贴着卷尾"（distance=0）不至于除零。
                score=float(size) / (1.0 + distance * cluster_bytes),
            )
        )

    found.sort(key=lambda c: (-c.score, c.distance_clusters, -c.size_bytes))
    if on_progress is not None:
        on_progress(seen, "扫描完成")
    return FindResult(
        candidates=tuple(found[: rules.max_candidates]),
        files_seen=seen,
        big_files=big,
        tail_clusters=tail_clusters,
        elapsed_s=time.monotonic() - started,
        complete=complete,
        note=note,
        unreadable=unreadable,
        tail_filtered=use_tail_filter,
    )


def _last_end(path: str) -> tuple[int, int] | None:
    """文件最后一段的结束簇号，以及段数。读不到布局返回 ``None``。

    **"打不开"和"卷不支持"要分开**：前者是这张文件的事（被独占、权限不够），
    跳过就行；后者是整块卷的 FSCTL 不支持，调用方要立刻放弃 —— 否则一张
    ``ERROR_INVALID_FUNCTION`` 的盘会白扫几分钟再报「没找到候选」。
    """
    handle = 0
    try:
        handle = open_file(path, writable=False, attributes_only=True)
    except OSError:
        return None
    try:
        raw = query_retrieval_pointers(handle)
    except OSError as exc:
        if getattr(exc, "winerror", 0) in _UNSUPPORTED_VOLUME:
            raise
        return None
    finally:
        close_handle(handle)
    last_end = 0
    runs = 0
    for _vcn, lcn, count in raw:
        if lcn < 0:
            continue
        runs += 1
        last_end = max(last_end, lcn + count)
    if runs == 0:
        return None
    return last_end, runs


def window_of(volume: VolumeInfo, rules: FindRules) -> Extent:
    """规则对应的「尾区」区间，界面上要把它画出来。"""
    length = max(1, int(volume.total_clusters * rules.tail_percent / 100.0))
    return Extent(max(0, volume.total_clusters - length), min(length, volume.total_clusters))
