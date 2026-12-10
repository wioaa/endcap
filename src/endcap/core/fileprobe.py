# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""文件探测：一个文件在盘上到底占哪些簇。

只需要文件句柄，不需要管理员：``FSCTL_GET_RETRIEVAL_POINTERS`` 要的是
``FILE_READ_ATTRIBUTES``，比 ``GENERIC_READ`` 能打开更多"被占用"的大文件
（Steam 正在校验的包、播放器打开的视频）。真正写盘才需要管理员。
"""

from __future__ import annotations

import os

from ..contract.models import FileInfo, FileRun, VolumeInfo
from .safety import FILE_ATTRIBUTE_SPARSE_FILE
from .volumes import probe_volume
from .win32 import (
    close_handle,
    open_file,
    query_file_meta,
    query_retrieval_pointers,
    volume_root_for_path,
)

__all__ = ["FileProbeError", "probe_file", "probe_file_with_volume"]


class FileProbeError(Exception):
    pass


def probe_file_with_volume(path: str, volume: VolumeInfo | None = None) -> tuple[FileInfo, VolumeInfo]:
    """探测文件并返回 ``(文件布局, 所在卷)``。

    身份用**路径**，不用行号：重扫之后行号会漂，路径不会。
    """
    target = os.path.abspath(path)
    if not os.path.exists(target):
        raise FileProbeError(f"文件不存在：{target}")
    if os.path.isdir(target):
        raise FileProbeError("请选择一个文件，不是目录")

    try:
        root = volume_root_for_path(target)
    except OSError as exc:
        raise FileProbeError(f"无法确定文件所在卷：{exc}") from exc
    vol = volume or probe_volume(root)
    if vol is None:
        raise FileProbeError(f"无法读取 {root} 的卷信息（可能是网络盘或未就绪）")

    handle = 0
    try:
        handle = open_file(target, writable=False, attributes_only=True)
        size, attributes, mtime = query_file_meta(handle)
        raw_runs = query_retrieval_pointers(handle)
    except OSError as exc:
        raise FileProbeError(f"读取文件布局失败：{exc}") from exc
    finally:
        close_handle(handle)

    runs: list[FileRun] = []
    has_sparse = False
    for vcn, lcn, count in raw_runs:
        if lcn < 0:
            has_sparse = True
            continue
        runs.append(FileRun(vcn=vcn, lcn=lcn, count=count))

    info = FileInfo.build(
        path=target,
        mount_point=vol.mount_point,
        device_path=vol.device_path,
        size_bytes=size,
        cluster_size=vol.cluster_size,
        runs=runs,
        attributes=attributes | (FILE_ATTRIBUTE_SPARSE_FILE if has_sparse else 0),
        mtime_ns=mtime,
        has_sparse=has_sparse,
        volume_clusters=vol.total_clusters,
    )
    return info, vol


def probe_file(path: str, volume: VolumeInfo | None = None) -> FileInfo:
    return probe_file_with_volume(path, volume)[0]
