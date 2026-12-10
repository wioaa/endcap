# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""准入判定：不该动的文件在分析前就要被拦下，而不是搬到一半才发现。"""

from __future__ import annotations

from endcap.contract.models import FileInfo, FileRun, VolumeInfo
from endcap.core.safety import check_target, is_protected

CLUSTER = 4096
DEVICE = r"\\.\D:"
ROOT = "D:\\"


def volume(fs: str = "NTFS") -> VolumeInfo:
    return VolumeInfo(ROOT, DEVICE, "T", fs, CLUSTER, 1000, 500)


def file_with(
    name: str = "a.bin",
    runs=((0, 100, 10),),
    sparse: bool = False,
    size: int = 40 * 1024 * 1024,
) -> FileInfo:
    return FileInfo.build(
        path=ROOT + name,
        mount_point=ROOT,
        device_path=DEVICE,
        size_bytes=size,
        cluster_size=CLUSTER,
        runs=tuple(FileRun(*r) for r in runs),
        has_sparse=sparse,
        volume_clusters=1000,
    )


def test_reject_sparse_file():
    verdict = check_target(file_with(sparse=True), volume())
    assert not verdict.ok
    assert "稀疏" in verdict.reason


def test_reject_protected_names():
    assert is_protected(r"C:\pagefile.sys")[0]
    assert is_protected(r"C:\Windows\System32\drivers\x.sys")[0]
    verdict = check_target(file_with("pagefile.sys"), volume())
    assert not verdict.ok
    assert "拒绝" in verdict.reason


def test_reject_non_ntfs():
    verdict = check_target(file_with(), volume("exFAT"))
    assert not verdict.ok
    assert "NTFS" in verdict.reason


def test_small_file_allowed_with_warning():
    verdict = check_target(file_with(size=1024 * 1024), volume())
    assert verdict.ok
    assert "32 MiB" in verdict.warning
