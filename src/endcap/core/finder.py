"""自动找候选：规则模型 + 全盘筛选 + 排名。"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

from ..contract.models import Candidate, Extent, FindRules, VolumeInfo
from .safety import is_protected
from .walk import iter_files
from .win32 import close_handle, open_file, query_retrieval_pointers

__all__ = ["DEFAULT_TIME_LIMIT_S", "FindResult", "PRESETS", "find_candidates"]

#: 一轮扫描最多跑多久。7 TiB 的盘走完目录树可能要好几分钟；超时**带着已找到的
#: 结果**返回并标注不完整 —— 候选只是"建议"，给半份也比让人干等强。
DEFAULT_TIME_LIMIT_S = 180.0

MIB = 1024 * 1024
GIB = 1024 * MIB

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


@dataclass(frozen=True, slots=True)
class FindResult:
    candidates: tuple[Candidate, ...]
    files_seen: int
    big_files: int
    tail_clusters: int
    elapsed_s: float
    complete: bool
    note: str = ""

    @property
    def best(self) -> Candidate | None:
        return self.candidates[0] if self.candidates else None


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

    seen = 0
    big = 0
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
        layout = _last_end(path)
        if layout is None:
            continue
        last_end, runs = layout
        if last_end <= tail_start:
            # 整个文件都在尾区之外：搬它要跨过的距离超出规则允许的范围。
            continue
        distance = max(0, total - last_end)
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
    )


def _last_end(path: str) -> tuple[int, int] | None:
    """文件最后一段的结束簇号，以及段数。读不到布局返回 ``None``。"""
    handle = 0
    try:
        handle = open_file(path, writable=False, attributes_only=True)
        raw = query_retrieval_pointers(handle)
    except OSError:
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
