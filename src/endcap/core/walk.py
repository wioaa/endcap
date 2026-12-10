# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""整卷目录遍历：产出所有普通文件。

清场扫描（``scan.py``）和自动找候选（``finder.py``）都要走一遍整卷，**规则必须
一致** —— 分成两份实现，早晚有一处忘记跳过重解析点，然后顺着 junction 绕成环，
或者一头钻进 ``$Recycle.Bin`` 里把回收站的东西当挡路文件。

所以只留这一份走查。
"""

from __future__ import annotations

import os
from typing import Iterator

__all__ = ["SKIP_DIR_NAMES", "iter_files"]

#: 目录属性里的重解析点标记（junction / symlink / mount point）。
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400

#: 这些目录不用进去：回收站里的文件不属于任何用户文件；系统卷信息被系统独占。
SKIP_DIR_NAMES = frozenset({"$recycle.bin", "system volume information"})


def iter_files(root: str) -> Iterator[tuple[str, int, int]]:
    """深度优先遍历 ``root``，产出 ``(路径, 字节数, 文件属性)``。

    只看普通文件；目录、重解析点、回收站与系统卷信息都跳过。
    读不了的目录直接跨过（权限、被删除、正在被独占），不让一个坏目录中断整轮。
    """
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    attributes = entry.stat(follow_symlinks=False).st_file_attributes
                    if attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
                        continue
                    if entry.name.lower() in SKIP_DIR_NAMES:
                        continue
                    stack.append(entry.path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                stat = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            yield entry.path, int(stat.st_size), int(stat.st_file_attributes)
