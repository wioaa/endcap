# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""保护层：哪些文件不许碰。

单文件工具的诱惑是"用户自己选的，肯定没问题"。但用户完全可能选到
``pagefile.sys``、``$MFT`` 或者 Windows 目录里的文件 —— 那时把责任推给
用户是不成立的。所以规划与执行两头都过一遍同一份规则：

* :func:`check_target` —— 分析前拦，给出人话理由；
* :func:`is_protected` —— 清场档挑"挡路文件"时过滤。

两道都做，是因为"规划时拦住了"依赖调用方记得调用。少一处就是漏洞。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PureWindowsPath

from ..contract.models import FileInfo, VolumeInfo

__all__ = [
    "PROTECTED_NAMES",
    "PROTECTED_PATHS",
    "ProtectionVerdict",
    "check_target",
    "is_protected",
    "normalize_path",
]

#: 这些文件被系统长期独占，或者搬走会影响启动。
PROTECTED_NAMES = frozenset(
    {
        "pagefile.sys",
        "hiberfil.sys",
        "swapfile.sys",
        "dumpstack.log.tmp",
        "bootmgr",
        "bootnxt",
        "ntldr",
        "ntdetect.com",
        "boot.ini",
        "bcd",
        "memory.dmp",
        "$mft",
        "$logfile",
        "$bitmap",
        "$boot",
    }
)

#: 目录前缀（小写、反斜杠、无盘符）。这些目录本身不该被"整理"。
PROTECTED_PATHS: tuple[str, ...] = (
    "windows\\winsxs",
    "windows\\system32",
    "windows\\syswow64",
    "windows\\servicing",
    "windows\\installer",
    "windows\\assembly",
    "windows\\boot",
    "windows\\fonts",
    "$recycle.bin",
    "system volume information",
    "$winreagent",
    "recovery",
    "programdata\\microsoft\\windows defender",
    "programdata\\microsoft\\windows\\system",
)

#: 文件属性位
FILE_ATTRIBUTE_SYSTEM = 0x00000004
FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
FILE_ATTRIBUTE_OFFLINE = 0x00001000
FILE_ATTRIBUTE_SPARSE_FILE = 0x00000200


def normalize_path(path: str) -> str:
    """去盘符、去前导分隔符、统一小写。用于前缀比对。"""
    p = path.replace("/", "\\").strip().strip('"')
    if p.startswith("\\\\?\\"):
        p = p[4:]
    if len(p) > 2 and p[1] == ":":
        p = p[2:]
    return p.lstrip("\\").lower()


@dataclass(frozen=True, slots=True)
class ProtectionVerdict:
    ok: bool
    reason: str = ""
    warning: str = ""


def is_protected(path: str, attributes: int = 0) -> tuple[bool, str]:
    """``(是否保护, 原因)``。清场档挑挡路文件时用。"""
    name = PureWindowsPath(path).name.lower()
    if name in PROTECTED_NAMES:
        return True, f"{name} 是系统元文件"
    norm = normalize_path(path)
    for prefix in PROTECTED_PATHS:
        if norm.startswith(prefix):
            return True, f"位于受保护目录 {prefix}"
    if attributes & FILE_ATTRIBUTE_SYSTEM:
        return True, "带系统属性"
    if attributes & FILE_ATTRIBUTE_REPARSE_POINT:
        return True, "是重解析点（符号链接/挂载点）"
    if attributes & FILE_ATTRIBUTE_OFFLINE:
        return True, "文件内容已离线（云端占位）"
    return False, ""


def check_target(file: FileInfo, volume: VolumeInfo) -> ProtectionVerdict:
    """分析前的准入判定。拒绝时必须说清"为什么"，不能只说"不支持"。"""
    if not volume.supports_move:
        return ProtectionVerdict(
            False,
            f"{volume.mount_point} 是 {volume.filesystem or '未知文件系统'}。"
            "搬簇依赖 NTFS 的 FSCTL_MOVE_FILE，其它文件系统上强行搬会损坏数据。",
        )
    if file.allocated_clusters <= 0:
        return ProtectionVerdict(False, "这个文件不占任何簇（空文件 / 全在 MFT 记录里），没有可搬的内容")
    blocked, why = is_protected(file.path, file.attributes)
    if blocked:
        return ProtectionVerdict(False, f"拒绝搬这个文件：{why}")
    if file.size_bytes < 32 * 1024 * 1024:
        return ProtectionVerdict(
            True,
            "",
            "文件不到 32 MiB。单文件搬簇的固定开销（开卷、复核、审计）比收益大，"
            "小文件建议用整卷工具处理。",
        )
    if file.has_sparse:
        # 整段搬 VCN [0, n) 时 n 是"已分配簇数"，洞会让 VCN 与簇数对不上，
        # 搬完可能漏掉文件尾部。与其猜，不如明确拒绝。
        return ProtectionVerdict(
            False,
            "文件含稀疏洞（未分配区间）。整段搬簇按 VCN 覆盖校验，洞会让"
            "\"段数\"与\"簇数\"对不上，可能漏搬尾部数据；本工具只处理每个簇都已分配的文件。",
        )
    return ProtectionVerdict(True)
