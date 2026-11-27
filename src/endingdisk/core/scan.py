"""卷尾挡路文件扫描（清场档专用）。

清场档要知道"卷尾那 n 个簇现在被谁占着"。NTFS 的 ``$MFT`` 能秒级回答，
但解析 MFT 需要另写一套记录/runlist 解析器，而本工具只需要**一个窗口**
的归属。所以走目录遍历 + 逐文件 ``GET_RETRIEVAL_POINTERS``：慢，但只在
前三档都失败时才触发，而且可以随时取消。

识别的是**片段**不是整文件：一个 200 GiB 的包只有 3 个簇压在卷尾，
就只把那 3 个簇挪走。整个文件搬一遍是另一个量级的操作。
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Callable

from ..contract.models import Extent, FileInfo, FileRun, VolumeInfo
from .planner import BlockerSpan
from .safety import is_protected
from .win32 import close_handle, open_file, query_retrieval_pointers

__all__ = ["ScanResult", "scan_blockers"]

#: 一次清场扫描最多跑多久。超过就带着"已找到的"返回，并在 notes 里说明
#: 不完整 —— 拿半份结果去规划，可能漏掉挡路文件而给出不可执行的计划。
DEFAULT_TIME_LIMIT_S = 180.0


@dataclass(frozen=True, slots=True)
class ScanResult:
    spans: tuple[BlockerSpan, ...]
    protected: tuple[str, ...]
    files_seen: int
    elapsed_s: float
    complete: bool
    note: str = ""

    @property
    def blocker_paths(self) -> tuple[str, ...]:
        return tuple(sorted({s.path for s in self.spans}))


def scan_blockers(
    volume: VolumeInfo,
    window: Extent,
    *,
    exclude: tuple[str, ...] = (),
    on_progress: Callable[[int, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    time_limit_s: float = DEFAULT_TIME_LIMIT_S,
) -> ScanResult:
    started = time.monotonic()
    excluded = {os.path.normcase(os.path.abspath(p)) for p in exclude}
    pieces: dict[str, list[FileRun]] = {}
    protected: set[str] = set()
    seen = 0
    complete = True
    note = ""

    stack = [volume.mount_point]
    while stack:
        if should_cancel is not None and should_cancel():
            complete = False
            note = "扫描被取消"
            break
        if time.monotonic() - started > time_limit_s:
            complete = False
            note = f"超过 {time_limit_s:.0f} 秒，只扫到一部分目录"
            break
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    attrs = entry.stat(follow_symlinks=False).st_file_attributes
                    if attrs & 0x400:  # 重解析点：跳过，避免目录环
                        continue
                    name = entry.name.lower()
                    if name in ("$recycle.bin", "system volume information"):
                        continue
                    stack.append(entry.path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue

            seen += 1
            if seen % 512 == 0 and time.monotonic() - started > time_limit_s:
                complete = False
                note = f"超过 {time_limit_s:.0f} 秒，只扫到一部分目录"
                stack.clear()
                break
            if on_progress is not None and seen % 2000 == 0:
                on_progress(seen, entry.path)
            path = entry.path
            if os.path.normcase(os.path.abspath(path)) in excluded:
                continue
            hits = _pieces_in_window(path, window)
            if not hits:
                continue
            try:
                attributes = entry.stat(follow_symlinks=False).st_file_attributes
            except OSError:
                attributes = 0
            blocked, _why = is_protected(path, attributes)
            if blocked:
                protected.add(path)
                continue
            pieces.setdefault(path, []).extend(hits)

    spans = tuple(
        BlockerSpan(path=path, runs=tuple(sorted(runs, key=lambda r: r.vcn)))
        for path, runs in sorted(pieces.items())
    )
    if on_progress is not None:
        on_progress(seen, "扫描完成")
    return ScanResult(
        spans=spans,
        protected=tuple(sorted(protected)),
        files_seen=seen,
        elapsed_s=time.monotonic() - started,
        complete=complete,
        note=note,
    )


def _pieces_in_window(path: str, window: Extent) -> list[FileRun]:
    handle = 0
    try:
        handle = open_file(path, writable=False, attributes_only=True)
        raw = query_retrieval_pointers(handle)
    except OSError:
        return []
    finally:
        close_handle(handle)
    out: list[FileRun] = []
    for vcn, lcn, count in raw:
        if lcn < 0:
            continue
        ext = Extent(lcn, count)
        hit = ext.intersection(window)
        if hit is None:
            continue
        out.append(
            FileRun(
                vcn=vcn + (hit.start - lcn),
                lcn=hit.start,
                count=hit.length,
            )
        )
    return out


def window_for_file(file: FileInfo, volume: VolumeInfo) -> Extent:
    need = file.allocated_clusters
    return Extent(max(0, volume.total_clusters - need), need)
