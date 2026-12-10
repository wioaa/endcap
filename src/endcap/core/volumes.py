# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""卷枚举与探测。

只读探测不需要管理员：盘符列表、文件系统、容量都能拿到，普通权限下界面
照样能把目标画出来；真正写盘时才因为打不开卷句柄被拦。空列表 + 说明，
比让用户对着灰按钮猜要好。
"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes

from ..contract.models import VolumeInfo
from .win32 import Win32Error, is_windows, volume_space

__all__ = [
    "DRIVE_FIXED",
    "DRIVE_REMOVABLE",
    "enumerate_volumes",
    "probe_volume",
    "probe_mount",
    "system_drive",
    "volume_for_letter",
]

DRIVE_UNKNOWN = 0
DRIVE_NO_ROOT_DIR = 1
DRIVE_REMOVABLE = 2
DRIVE_FIXED = 3
DRIVE_REMOTE = 4
DRIVE_CDROM = 5
DRIVE_RAMDISK = 6


def _kernel32():
    lib = ctypes.WinDLL("kernel32", use_last_error=True)
    lib.GetLogicalDriveStringsW.restype = wintypes.DWORD
    lib.GetLogicalDriveStringsW.argtypes = [wintypes.DWORD, wintypes.LPWSTR]
    lib.GetDriveTypeW.restype = wintypes.UINT
    lib.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    lib.GetVolumeInformationW.restype = wintypes.BOOL
    lib.GetVolumeInformationW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.LPDWORD,
        wintypes.LPDWORD,
        wintypes.LPDWORD,
        wintypes.LPWSTR,
        wintypes.DWORD,
    ]
    return lib


def system_drive() -> str:
    return (os.environ.get("SystemDrive", "") + "\\") if is_windows() else ""


def _mount_points(lib) -> list[str]:
    size = lib.GetLogicalDriveStringsW(0, None)
    if not size:
        return []
    buf = ctypes.create_unicode_buffer(size)
    lib.GetLogicalDriveStringsW(size, buf)
    return [p for p in buf[:].split("\x00") if p.strip()]


def probe_volume(mount_point: str) -> VolumeInfo | None:
    """探测单个挂载点。光驱 / 网络盘 / 未就绪返回 ``None``。"""
    if not is_windows():
        return None
    root = mount_point if mount_point.endswith("\\") else mount_point + "\\"
    lib = _kernel32()
    dtype = lib.GetDriveTypeW(root)
    if dtype not in (DRIVE_FIXED, DRIVE_REMOVABLE, DRIVE_RAMDISK):
        return None

    label_buf = ctypes.create_unicode_buffer(261)
    fs_buf = ctypes.create_unicode_buffer(261)
    serial = wintypes.DWORD(0)
    max_len = wintypes.DWORD(0)
    flags = wintypes.DWORD(0)
    ok = lib.GetVolumeInformationW(
        root,
        label_buf,
        261,
        ctypes.byref(serial),
        ctypes.byref(max_len),
        ctypes.byref(flags),
        fs_buf,
        261,
    )
    if not ok:
        return None
    try:
        cluster, total_bytes, free_bytes = volume_space(root)
    except Win32Error:
        return None
    if cluster <= 0 or total_bytes <= 0:
        return None

    is_sys = bool(system_drive()) and root.upper().startswith(system_drive().upper())
    note = ""
    fs = fs_buf.value
    if fs.upper() != "NTFS":
        note = f"{fs or '未知'} 不支持搬簇：本工具只对 NTFS 生效"

    return VolumeInfo(
        mount_point=root,
        device_path="\\\\.\\" + root.rstrip("\\"),
        label=label_buf.value,
        filesystem=fs,
        cluster_size=cluster,
        total_clusters=total_bytes // cluster,
        free_clusters=free_bytes // cluster,
        is_system=is_sys,
        removable=dtype == DRIVE_REMOVABLE,
        note=note,
    )


def probe_mount(mount_point: str) -> VolumeInfo | None:
    return probe_volume(mount_point)


def enumerate_volumes() -> list[VolumeInfo]:
    """列出可整理的卷。系统卷排最前，其余按盘符。"""
    if not is_windows():
        return []
    lib = _kernel32()
    out: list[VolumeInfo] = []
    for mp in sorted(_mount_points(lib)):
        try:
            info = probe_volume(mp)
        except OSError:
            info = None
        if info is not None:
            out.append(info)
    out.sort(key=lambda v: (not v.is_system, v.mount_point))
    return out


def volume_for_letter(letter: str) -> VolumeInfo | None:
    """``"D"`` / ``"D:"`` / ``"D:\\"`` 都能查。"""
    drive = letter.strip().upper().rstrip("\\")
    if not drive.endswith(":"):
        drive += ":"
    return probe_volume(drive + "\\")
