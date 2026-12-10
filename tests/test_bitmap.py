# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""卷位图 → 空闲区间 / 占用采样。"""

from __future__ import annotations

import ctypes

import pytest

from endcap.contract.models import Extent
from endcap.core.bitmap import free_runs, occupancy_buckets
from endcap.core.win32 import VolumeBitmap


def make_bitmap(used: list[tuple[int, int]], total: int, offset: int = 0) -> VolumeBitmap:
    bits = bytearray((total + 7) // 8)
    for start, length in used:
        for lba in range(start, start + length):
            idx = lba - offset
            if 0 <= idx < total:
                bits[idx >> 3] |= 1 << (idx & 7)
    return VolumeBitmap(
        offset=offset,
        bits=bytes(bits),
        total_clusters=total,
        free_clusters=total - sum(length for _, length in used),
    )


def test_all_free():
    bm = make_bitmap([], 64)
    assert free_runs(bm) == [Extent(0, 64)]


def test_free_runs_with_mixed_bytes():
    bm = make_bitmap([(0, 5), (10, 2)], 40)
    runs = free_runs(bm)
    assert runs[0] == Extent(5, 5)
    assert runs[1] == Extent(12, 28)


def test_free_runs_merges_across_byte_boundary():
    bm = make_bitmap([(6, 2)], 32)  # 跨 0/1 字节边界
    assert free_runs(bm) == [Extent(0, 6), Extent(8, 24)]


def test_free_runs_clips_padding_bits():
    bm = make_bitmap([(29, 1)], 30)
    runs = free_runs(bm)
    assert runs == [Extent(0, 29)]
    assert sum(e.length for e in runs) == 29


def test_free_runs_respects_offset():
    bm = make_bitmap([(100, 2)], total=10, offset=100)
    assert free_runs(bm) == [Extent(102, 8)]


def test_occupancy_buckets():
    bm = make_bitmap([(0, 50)], 100)
    runs = free_runs(bm)
    occ = occupancy_buckets(100, runs, buckets=2)
    assert occ == [1.0, 0.0]
    occ4 = occupancy_buckets(100, runs, buckets=4)
    assert occ4[0] == 1.0 and occ4[1] == 1.0
    assert occ4[2] == 0.0 and occ4[3] == 0.0


class _FakeKernel32:
    """假的 kernel32：按脚本吐 ``FSCTL_GET_VOLUME_BITMAP`` 的结果。

    每一项是 ``(起始 LCN, 簇数, 位图字节, 错误码)``；错误码 234 表示
    ``ERROR_MORE_DATA`` —— 真实驱动在缓冲装不下时就是这么回的。
    """

    def __init__(self, replies):
        self.replies = list(replies)
        self.ioctl_calls = 0

    def CreateFileW(self, *args):  # noqa: N802 - 名字对齐 Win32
        return 0x1234

    def CloseHandle(self, handle):  # noqa: N802
        return 1

    def DeviceIoControl(  # noqa: N802
        self, handle, code, in_buf, in_size, out, out_size, returned, overlapped
    ):
        import struct

        start, count, body, err = self.replies.pop(0)
        self.ioctl_calls += 1
        header = struct.pack("<qq", start, count)
        ctypes.memmove(out, header + body, 16 + len(body))
        ctypes.set_last_error(err)
        return 0 if err else 1


def test_read_volume_bitmap_accepts_error_more_data(monkeypatch):
    """``ERROR_MORE_DATA`` 是正常返回，不能当失败。

    这个 IOCTL 总是把"从起始 LCN 到卷尾"的位图往缓冲里灌，灌不下就返回 234，
    但缓冲里是有效数据、头部里的 BitCount 就是本次给了多少簇。把它当致命错误
    的话，**任何一块盘都扫不了**（实测 C: 报的是"需要管理员权限"，因为
    winerror 被吞成了 0，误导性极强）。
    """
    from endcap.core import win32

    fake = _FakeKernel32(
        [
            (0, 8, b"\x00", win32.ERROR_MORE_DATA),
            (8, 8, b"\x00", 0),
        ]
    )
    monkeypatch.setattr(win32, "_kernel32", lambda: fake)
    bm = win32.read_volume_bitmap("X:", 16)
    assert fake.ioctl_calls == 2, "装不下的那次应当继续按返回的簇数往后读"
    assert bm.total_clusters == 16
    assert bm.free_clusters == 16


def test_read_volume_bitmap_still_fails_on_real_errors(monkeypatch):
    """除了 MORE_DATA，其它错误码必须照旧报错（并带上码，别再吞成 0）。"""
    from endcap.core import win32

    fake = _FakeKernel32([(0, 8, b"\x00", 5)])
    monkeypatch.setattr(win32, "_kernel32", lambda: fake)
    with pytest.raises(win32.Win32Error) as info:
        win32.read_volume_bitmap("X:", 16)
    assert info.value.winerror == 5
    assert "WinError 5" in str(info.value)
