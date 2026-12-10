# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""Win32 薄封装：卷枚举、文件簇映射、簇搬运、卷位图。

这一层只做系统调用，不含任何规划逻辑。所有 ``ctypes`` 结构都显式声明
``argtypes/restype`` —— 64 位参数不声明会被截断成 32 位，而调用仍然
"成功"返回，这是最坏的一种错误。

关键取舍（照抄 LBA Mover 的结论，不是新发明）：

* 已挂载卷上**唯一**能精确控制落点的原语是 ``FSCTL_MOVE_FILE``。裸写在
  已挂载文件系统上会覆盖 ``$MFT`` 指着的簇区，损坏是"看起来成功了"那种。
* ``FSCTL_MOVE_FILE`` 只接受卷句柄 + 文件句柄 + VCN/LCN/簇数，用户态零
  数据 IO。它改的是**原文件**的 runlist，不产生新文件、不需要额外空间。
* 搬簇的卷句柄**不能锁卷**：锁了就打不开卷上的文件。这与裸写路径刚好相反。
"""

from __future__ import annotations

import ctypes
import os
import struct
from ctypes import wintypes
from dataclasses import dataclass

__all__ = [
    "Win32Error",
    "VolumeBitmap",
    "is_windows",
    "is_admin",
    "open_volume",
    "open_file",
    "close_handle",
    "query_retrieval_pointers",
    "move_file",
    "read_volume_bitmap",
    "volume_space",
    "query_file_meta",
    "volume_root_for_path",
    "relaunch_as_admin",
    "long_path",
    "classify_winerror",
]

IS_WINDOWS = os.name == "nt"

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
FILE_SHARE_DELETE = 0x00000004
OPEN_EXISTING = 3
FILE_ATTRIBUTE_NORMAL = 0x00000080
FILE_ATTRIBUTE_HIDDEN = 0x00000002
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
FILE_READ_ATTRIBUTES = 0x00000080

INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

FSCTL_GET_RETRIEVAL_POINTERS = 0x00090073
FSCTL_MOVE_FILE = 0x00090074
FSCTL_GET_VOLUME_BITMAP = 0x0009006F

ERROR_HANDLE_EOF = 38
ERROR_MORE_DATA = 234
ERROR_INSUFFICIENT_BUFFER = 122
ERROR_ACCESS_DENIED = 5
ERROR_SHARING_VIOLATION = 32
ERROR_LOCK_VIOLATION = 33

#: 一次读多少簇的位图。8M 簇 = 1 MiB 位图；4 KiB 簇的 4 TiB 卷要读 4 次。
_BITMAP_CHUNK_CLUSTERS = 8 * 1024 * 1024
#: 位图总量上限。超过它说明卷大到不该用这个工具（或簇太小），直接报错
#: 而不是悄悄读一半 —— 读一半的自由空间图会把已用区当成空闲。
_MAX_BITMAP_BYTES = 256 * 1024 * 1024

#: 查簇映射的缓冲。8 KiB 能放 510 段；不够时按 4 倍增长。
_RETRIEVAL_INITIAL_BYTES = 8 * 1024
_MAX_RETRIEVAL_BYTES = 4 * 1024 * 1024


class Win32Error(OSError):
    """带 Windows 错误码的异常。``error_class`` 决定重试还是放弃。"""

    def __init__(self, message: str, *, winerror: int = 0, error_class: str = "fatal") -> None:
        super().__init__(winerror, message)
        self.message = message
        self.winerror = int(winerror)
        self.error_class = error_class

    def __str__(self) -> str:
        if self.winerror:
            return f"{self.message}（WinError {self.winerror}: {ctypes.FormatError(self.winerror).strip()}）"
        return self.message


def classify_winerror(code: int) -> str:
    """把常见 WinError 翻成重试策略。未知错误一律 fatal —— 猜"可重试"会让
    一个必败的操作反复重试，用户看到的是卡死而不是报错。"""
    if code in (ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION, 31, 121):
        return "retryable"
    if code == ERROR_ACCESS_DENIED:
        return "fatal"
    return "fatal"


def is_windows() -> bool:
    return IS_WINDOWS


def is_admin() -> bool:
    if not IS_WINDOWS:
        return False
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.IsUserAnAdmin.restype = wintypes.BOOL
        return bool(shell32.IsUserAnAdmin())
    except OSError:
        return False


def _kernel32():
    lib = ctypes.WinDLL("kernel32", use_last_error=True)
    lib.CreateFileW.restype = wintypes.HANDLE
    lib.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    lib.CloseHandle.restype = wintypes.BOOL
    lib.CloseHandle.argtypes = [wintypes.HANDLE]
    lib.DeviceIoControl.restype = wintypes.BOOL
    lib.DeviceIoControl.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    lib.GetFileSizeEx.restype = wintypes.BOOL
    lib.GetFileSizeEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_longlong)]
    lib.GetVolumePathNameW.restype = wintypes.BOOL
    lib.GetVolumePathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    lib.GetDiskFreeSpaceW.restype = wintypes.BOOL
    lib.GetDiskFreeSpaceW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    lib.GetDiskFreeSpaceExW.restype = wintypes.BOOL
    lib.GetDiskFreeSpaceExW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(ctypes.c_ulonglong),
        ctypes.POINTER(ctypes.c_ulonglong),
        ctypes.POINTER(ctypes.c_ulonglong),
    ]
    return lib


class _MOVE_FILE_DATA(ctypes.Structure):
    """``FSCTL_MOVE_FILE`` 入参。只有源文件句柄，**没有目标文件句柄** ——
    这正是它能"原地改 runlist"的原因。"""

    _fields_ = [
        ("FileHandle", wintypes.HANDLE),
        ("StartingVcn", ctypes.c_longlong),
        ("StartingLcn", ctypes.c_longlong),
        ("ClusterCount", wintypes.DWORD),
    ]


class _FILE_INFO(ctypes.Structure):
    _fields_ = [
        ("dwFileAttributes", wintypes.DWORD),
        ("ftCreationTime", wintypes.FILETIME),
        ("ftLastAccessTime", wintypes.FILETIME),
        ("ftLastWriteTime", wintypes.FILETIME),
        ("dwVolumeSerialNumber", wintypes.DWORD),
        ("nFileSizeHigh", wintypes.DWORD),
        ("nFileSizeLow", wintypes.DWORD),
        ("nNumberOfLinks", wintypes.DWORD),
        ("nFileIndexHigh", wintypes.DWORD),
        ("nFileIndexLow", wintypes.DWORD),
    ]


def long_path(path: str) -> str:
    """超过 248 字符加 ``\\\\?\\`` 前缀。少一个反斜杠的错误只在超长路径上出现。"""
    prefix = "\\\\?\\"
    if path.startswith(prefix):
        return path
    p = path if os.path.isabs(path) else os.path.abspath(path)
    return prefix + p if len(p) >= 248 else p


def open_volume(device_path: str, *, writable: bool = False) -> int:
    """打开 ``\\\\.\\X:``。**不锁卷** —— 见模块文档。"""
    access = GENERIC_READ | (GENERIC_WRITE if writable else 0)
    handle = _kernel32().CreateFileW(
        device_path,
        access,
        FILE_SHARE_READ | FILE_SHARE_WRITE,
        None,
        OPEN_EXISTING,
        0,
        None,
    )
    if not handle or handle == INVALID_HANDLE_VALUE:
        err = ctypes.get_last_error()
        raise Win32Error(
            f"打开卷失败 {device_path}（整理需要管理员权限）",
            winerror=err,
            error_class=classify_winerror(err),
        )
    return int(handle)


def open_file(path: str, *, writable: bool = True, attributes_only: bool = False) -> int:
    """打开文件。``attributes_only`` 只要 ``FILE_READ_ATTRIBUTES``，
    能打开一批被别人独占的大文件 —— 查簇映射不需要读数据。"""
    access = FILE_READ_ATTRIBUTES if attributes_only else (GENERIC_READ | (GENERIC_WRITE if writable else 0))
    handle = _kernel32().CreateFileW(
        long_path(path),
        access,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None,
        OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS,
        None,
    )
    if not handle or handle == INVALID_HANDLE_VALUE:
        err = ctypes.get_last_error()
        raise Win32Error(
            f"打开文件失败 {path}",
            winerror=err,
            error_class=classify_winerror(err),
        )
    return int(handle)


def close_handle(handle: int) -> None:
    if handle:
        try:
            _kernel32().CloseHandle(wintypes.HANDLE(handle))
        except OSError:
            pass


def _alloc_buffer(size: int) -> tuple[ctypes.Array, int]:
    """``VirtualAlloc`` 一块对齐缓冲，供 METHOD_NEITHER 的 IOCTL 共用读写。"""
    kernel32 = _kernel32()
    kernel32.VirtualAlloc.restype = ctypes.c_void_p
    kernel32.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
    kernel32.VirtualFree.restype = wintypes.BOOL
    kernel32.VirtualFree.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD]
    addr = kernel32.VirtualAlloc(None, size, 0x1000 | 0x2000, 0x04)  # COMMIT|RESERVE, PAGE_READWRITE
    if not addr:
        raise MemoryError(f"VirtualAlloc {size} 字节失败")
    return kernel32, int(addr)


def _free_buffer(kernel32, addr: int) -> None:
    try:
        kernel32.VirtualFree(ctypes.c_void_p(addr), 0, 0x8000)
    except OSError:
        pass


def query_retrieval_pointers(handle: int) -> tuple[tuple[int, int, int], ...]:
    """返回 ``((vcn, lcn, count), ...)``；``lcn == -1`` 表示稀疏洞。

    两个必须按原样保留的处理：

    * ``ERROR_HANDLE_EOF`` 表示文件不占簇（极小文件 / 零长度）。当错误处理
      会把一大批小文件误判成"打不开"。
    * 缓冲不足时驱动**不报错**，只把填好的部分写回来。必须按
      ``16 + 段数*16 > 实际字节数`` 判断截断，否则碎片多的文件会静默丢段，
      丢掉的簇随后会被当成空闲 —— 这是能写坏数据的错误。
    """
    if not IS_WINDOWS:
        raise Win32Error("查簇映射只能在 Windows 上使用")
    kernel32, addr = _alloc_buffer(_RETRIEVAL_INITIAL_BYTES)
    size = _RETRIEVAL_INITIAL_BYTES
    try:
        for _ in range(8):
            ctypes.memmove(addr, struct.pack("<q", 0), 8)  # STARTING_VCN_INPUT_BUFFER
            returned = wintypes.DWORD(0)
            ok = kernel32.DeviceIoControl(
                wintypes.HANDLE(handle),
                FSCTL_GET_RETRIEVAL_POINTERS,
                ctypes.c_void_p(addr),
                8,
                ctypes.c_void_p(addr),
                size,
                ctypes.byref(returned),
                None,
            )
            if not ok:
                err = ctypes.get_last_error()
                if err == ERROR_HANDLE_EOF:
                    return ()
                if err in (ERROR_MORE_DATA, ERROR_INSUFFICIENT_BUFFER):
                    new_size = min(_MAX_RETRIEVAL_BYTES, size * 4)
                    if new_size == size:
                        break
                    _free_buffer(kernel32, addr)
                    kernel32, addr = _alloc_buffer(new_size)
                    size = new_size
                    continue
                raise Win32Error("查询文件簇映射失败", winerror=err, error_class=classify_winerror(err))

            raw = ctypes.string_at(addr, size)
            filled = int(returned.value) or size
            if len(raw) < 16:
                break
            extent_count = struct.unpack_from("<I", raw, 0)[0]
            if 16 + extent_count * 16 > filled:
                new_size = min(_MAX_RETRIEVAL_BYTES, size * 4)
                if new_size == size:
                    raise Win32Error("簇映射缓冲反复不足：文件碎片异常多")
                _free_buffer(kernel32, addr)
                kernel32, addr = _alloc_buffer(new_size)
                size = new_size
                continue
            parsed = _parse_retrieval(raw)
            if parsed is not None:
                return parsed
            break
    finally:
        _free_buffer(kernel32, addr)
    raise Win32Error("解析簇映射失败（缓冲内容不可信）")


def _parse_retrieval(raw: bytes) -> tuple[tuple[int, int, int], ...] | None:
    """``DWORD ExtentCount; LARGE_INTEGER StartingVcn; {NextVcn, Lcn}[]``。"""
    if len(raw) < 16:
        return None
    extent_count = struct.unpack_from("<I", raw, 0)[0]
    starting_vcn = struct.unpack_from("<q", raw, 8)[0]
    if extent_count == 0:
        return ()
    available = (len(raw) - 16) // 16
    out: list[tuple[int, int, int]] = []
    prev_vcn = starting_vcn
    for i in range(min(extent_count, available)):
        next_vcn, lcn = struct.unpack_from("<qq", raw, 16 + i * 16)
        count = next_vcn - prev_vcn
        if count > 0:
            out.append((prev_vcn, lcn, count))
        prev_vcn = next_vcn
    return tuple(out)


def move_file(volume_handle: int, file_handle: int, vcn: int, lcn: int, count: int) -> None:
    """把文件 VCN ``[vcn, vcn+count)`` 搬到 LCN ``lcn`` 起的连续区。

    调用方必须保证目标区是空闲的。``lcn`` 越界或目标被占，NTFS 返回
    ``ERROR_INVALID_PARAMETER`` / 共享冲突，不会"部分成功"。
    """
    if count <= 0:
        raise Win32Error("簇数必须为正", error_class="fatal")
    if vcn < 0 or lcn < 0:
        raise Win32Error("VCN / LCN 不能为负", error_class="fatal")
    data = _MOVE_FILE_DATA(
        FileHandle=wintypes.HANDLE(file_handle),
        StartingVcn=vcn,
        StartingLcn=lcn,
        ClusterCount=count,
    )
    returned = wintypes.DWORD(0)
    ok = _kernel32().DeviceIoControl(
        wintypes.HANDLE(volume_handle),
        FSCTL_MOVE_FILE,
        ctypes.byref(data),
        ctypes.sizeof(data),
        None,
        0,
        ctypes.byref(returned),
        None,
    )
    if not ok:
        err = ctypes.get_last_error()
        raise Win32Error(
            f"搬簇失败（VCN {vcn} → LCN {lcn}，{count} 簇）",
            winerror=err,
            error_class=classify_winerror(err),
        )


# --------------------------------------------------------------------------
# 卷位图
# --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class VolumeBitmap:
    """卷簇分配位图。``bit == 1`` 表示已分配。"""

    offset: int
    bits: bytes
    total_clusters: int
    free_clusters: int

    def is_used(self, lcn: int) -> bool:
        if lcn < self.offset or lcn >= self.offset + self.total_clusters:
            return True  # 覆盖范围外一律当已用，宁可少搬
        idx = lcn - self.offset
        return bool(self.bits[idx >> 3] & (1 << (idx & 7)))

    @property
    def covered_clusters(self) -> int:
        return self.total_clusters

    def used_fraction(self, start: int, length: int) -> float:
        """区间内已用比例，用于画图。抽样到字节级别，不逐簇数。"""
        if length <= 0:
            return 0.0
        start = max(start, self.offset)
        end = min(start + length, self.offset + self.total_clusters)
        if end <= start:
            return 1.0
        first_byte = (start - self.offset) >> 3
        last_byte = ((end - 1 - self.offset) >> 3) + 1
        chunk = self.bits[first_byte:last_byte]
        if not chunk:
            return 1.0
        used = sum(_POPCOUNT[b] for b in chunk)
        return min(1.0, used / (len(chunk) * 8))


_POPCOUNT = bytes(bin(i).count("1") for i in range(256))


def read_volume_bitmap(device_path: str, total_clusters_hint: int) -> VolumeBitmap:
    """读整卷位图。需要管理员（卷句柄本身就要）。

    分块读：每次按"要多少簇"算出精确缓冲大小。**`ERROR_MORE_DATA` 属于正常返回**
    —— 这个 IOCTL 总是把从起始 LCN 到卷尾的位图往缓冲里灌，灌不下就返回 234 并
    只填一部分，头部里的 ``BitCount`` 就是这次真正给了多少簇。
    """
    if total_clusters_hint <= 0:
        raise Win32Error("卷簇数未知，无法读位图")
    if total_clusters_hint // 8 > _MAX_BITMAP_BYTES:
        raise Win32Error(
            f"卷太大：位图需要 {total_clusters_hint // 8 // (1024 * 1024)} MiB，超过上限"
        )
    handle = open_volume(device_path, writable=False)
    try:
        kernel32 = _kernel32()
        chunks: list[tuple[int, bytes]] = []
        lcn = 0
        total = 0
        while lcn < total_clusters_hint:
            want = min(_BITMAP_CHUNK_CLUSTERS, total_clusters_hint - lcn)
            buf_size = 16 + (want + 7) // 8
            out = ctypes.create_string_buffer(buf_size)
            inp = ctypes.c_longlong(lcn)
            returned = wintypes.DWORD(0)
            ok = kernel32.DeviceIoControl(
                wintypes.HANDLE(handle),
                FSCTL_GET_VOLUME_BITMAP,
                ctypes.byref(inp),
                8,
                out,
                buf_size,
                ctypes.byref(returned),
                None,
            )
            if not ok:
                err = ctypes.get_last_error()
                # ERROR_MORE_DATA **不是失败**：这个 IOCTL 会把「从起始 LCN 到卷尾」
                # 的位图尽量往缓冲里灌，灌不下就返回 234，但缓冲里是**有效数据**，
                # 头部已经写好了实际的起始 LCN 和本次给出的簇数。把它当致命错误，
                # 结果是任何一块盘都扫不了（实测 C: 直接报「需要管理员权限」，
                # 因为 winerror 被吞成了 0）。
                if err != ERROR_MORE_DATA:
                    raise Win32Error(
                        "读取卷位图失败",
                        winerror=err,
                        error_class=classify_winerror(err),
                    )
            start_lcn, bit_count = struct.unpack_from("<qq", out.raw[:16])
            # 装不下的那次只填了缓冲这么多，按字节数裁一下，别把越界部分当数据。
            bit_count = min(bit_count, (buf_size - 16) * 8)
            if bit_count <= 0:
                break
            if start_lcn != lcn:
                lcn = start_lcn
            body = out.raw[16 : 16 + (bit_count + 7) // 8]
            chunks.append((start_lcn, body))
            total += bit_count
            lcn = start_lcn + bit_count

        offset = chunks[0][0] if chunks else 0
        merged = bytearray((total + 7) // 8)
        for start, body in chunks:
            base_bit = start - offset
            byte_shift = base_bit >> 3
            bit_shift = base_bit & 7
            if bit_shift == 0:
                merged[byte_shift : byte_shift + len(body)] = body
            else:
                _shift_into(merged, byte_shift, bit_shift, body)
        bits = bytes(merged)
        used = int.from_bytes(bits, "little").bit_count()
        free = total - used
        return VolumeBitmap(
            offset=offset,
            bits=bits,
            total_clusters=total,
            free_clusters=max(0, free),
        )
    finally:
        close_handle(handle)


def _shift_into(dst: bytearray, byte_shift: int, bit_shift: int, src: bytes) -> None:
    """把 ``src`` 的位串按 ``bit_shift`` 左移后 OR 进 ``dst``（跨字节拼接）。"""
    carry = 0
    for i, byte in enumerate(src):
        value = (byte << bit_shift) | carry
        pos = byte_shift + i
        if pos < len(dst):
            dst[pos] |= value & 0xFF
        carry = value >> 8
    if carry and byte_shift + len(src) < len(dst):
        dst[byte_shift + len(src)] |= carry


# --------------------------------------------------------------------------
# 其它探测
# --------------------------------------------------------------------------


def volume_space(mount_point: str) -> tuple[int, int, int]:
    """返回 ``(cluster_size, total_bytes, free_bytes)``。不需要管理员。"""
    lib = _kernel32()
    root = mount_point if mount_point.endswith("\\") else mount_point + "\\"
    spc = wintypes.DWORD(0)
    bps = wintypes.DWORD(0)
    free_c = wintypes.DWORD(0)
    total_c = wintypes.DWORD(0)
    cluster = 4096
    if lib.GetDiskFreeSpaceW(
        root, ctypes.byref(spc), ctypes.byref(bps), ctypes.byref(free_c), ctypes.byref(total_c)
    ):
        cluster = max(512, int(spc.value) * int(bps.value))
    free = ctypes.c_ulonglong(0)
    total = ctypes.c_ulonglong(0)
    avail = ctypes.c_ulonglong(0)
    if not lib.GetDiskFreeSpaceExW(root, ctypes.byref(free), ctypes.byref(total), ctypes.byref(avail)):
        err = ctypes.get_last_error()
        raise Win32Error(f"读取卷容量失败 {root}", winerror=err)
    return cluster, int(total.value), int(free.value)


def volume_root_for_path(path: str) -> str:
    """文件所在卷的挂载点，如 ``I:\\``。"""
    lib = _kernel32()
    buf = ctypes.create_unicode_buffer(261)
    if not lib.GetVolumePathNameW(path, buf, 261):
        err = ctypes.get_last_error()
        raise Win32Error(f"无法确定文件所在卷 {path}", winerror=err)
    return buf.value


def query_file_meta(handle: int) -> tuple[int, int, int]:
    """返回 ``(size_bytes, attributes, mtime_ns)``。"""
    size = ctypes.c_longlong(0)
    if not _kernel32().GetFileSizeEx(wintypes.HANDLE(handle), ctypes.byref(size)):
        err = ctypes.get_last_error()
        raise Win32Error("读取文件大小失败", winerror=err)
    lib = _kernel32()
    lib.GetFileInformationByHandle.restype = wintypes.BOOL
    lib.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(_FILE_INFO)]
    info = _FILE_INFO()
    ok = lib.GetFileInformationByHandle(wintypes.HANDLE(handle), ctypes.byref(info))
    attrs = int(info.dwFileAttributes) if ok else 0
    mtime = (int(info.ftLastWriteTime.dwHighDateTime) << 32) | int(info.ftLastWriteTime.dwLowDateTime)
    return int(size.value), attrs, mtime * 100  # FILETIME 100ns → ns


def relaunch_as_admin() -> bool:
    """以管理员身份重启当前进程。返回是否成功发起（不等待 UAC 结果）。"""
    if not IS_WINDOWS:
        return False
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.ShellExecuteW.restype = ctypes.c_void_p
        shell32.ShellExecuteW.argtypes = [
            wintypes.HWND,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            ctypes.c_int,
        ]
        import sys

        args = " ".join(f'"{a}"' for a in sys.argv[1:])
        if getattr(sys, "frozen", False):
            params = args
        else:
            # 源码运行时 sys.argv[0] 是 __main__.py，直接拼参数会把 "gui"
            # 当脚本路径。必须显式补 -m endcap。
            params = f"-m endcap {args}".strip()
        result = shell32.ShellExecuteW(None, "runas", sys.executable, params, None, 1)
        return int(result or 0) > 32
    except OSError:
        return False
