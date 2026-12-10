# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""运行期日志：界面与执行层共用一套落盘策略。

`--windowed` 打包出来的程序没有控制台，Python 的 traceback 会直接消失 ——
用户看到的只是"双击没反应"，而内存里那行错误谁也拿不到。所以：

* 启动链路上每一步都往 ``app.log`` 写一行（版本、是否已显示窗口、退出码）；
* 真抛了异常，单独落一份 ``crash.log`` 并弹框告诉用户文件在哪。

**位置不只一个**：默认 ``%LOCALAPPDATA%\\Endcap``，写不进去就退到 exe
同目录，再退到当前目录。打包后的进程环境可能和开发时不一样（环境变量、
工作目录都可能变），只认一个路径迟早会遇到"日志一条都没有、现场全丢"。
"""

from __future__ import annotations

import os
import sys
import time
import traceback
from pathlib import Path

__all__ = ["append", "candidates", "log_dir", "write", "write_crash"]

#: 单个日志文件的上限。超了就删掉重建，避免无界增长。
MAX_BYTES = 1024 * 1024

#: 探测时直接写这个文件 —— 它就是界面日志本身，没有额外的临时文件。
_PROBE_NAME = "app.log"

#: 探测一次就记住，别每次写日志都试一遍。
_WRITABLE: Path | None = None
_PROBED = False


def candidates() -> list[Path]:
    """按优先级列出可能的日志目录。

    **程序目录优先**：这是个便携工具，日志放在 exe 旁边最容易被找到，也不会
    因为 `%LOCALAPPDATA%` 在当前进程里写不进去而"一条日志都没有"（实测打包后
    的进程写那里会失败，而同样的用户从 shell 写是成功的 —— 与其纠结这个差异，
    不如选一个确定能用的位置）。
    """
    out: list[Path] = []
    if getattr(sys, "frozen", False):
        try:
            out.append(Path(sys.executable).resolve().parent)
        except OSError:
            pass
    local = os.environ.get("LOCALAPPDATA")
    if local:
        out.append(Path(local) / "Endcap")
    try:
        out.append(Path.home() / "AppData" / "Local" / "Endcap")
    except RuntimeError:
        pass
    out.append(Path.cwd())
    return out


def log_dir() -> Path | None:
    """第一个真正写进去了的目录。全都失败时返回 ``None``。"""
    global _WRITABLE, _PROBED
    if _PROBED:
        return _WRITABLE
    # 探测必须**真的写一次目标文件**，不能用"建个临时文件再删掉"：
    # 杀毒软件的实时扫描会在刚创建的文件上加锁，unlink 报 WinError 32，
    # 于是一个明明可写的目录被误判成不可写（实测踩过）。
    stamp = f"{time.strftime('%Y-%m-%d %H:%M:%S')} [app] 日志已就绪\n"
    for candidate in candidates():
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            with open(candidate / _PROBE_NAME, "a", encoding="utf-8") as handle:
                handle.write(stamp)
        except OSError as exc:
            # 命令行启动时能看到这行；双击看不到，但那时也用不上。
            try:
                sys.stderr.write(f"[applog] 跳过 {candidate}：{exc}\n")
            except Exception:
                pass
            continue
        _WRITABLE = candidate
        break
    _PROBED = True
    return _WRITABLE


def append(name: str, text: str) -> str:
    """追加一行到 ``name``，返回实际写到的路径（失败时为空串）。"""
    directory = log_dir()
    if directory is None:
        return ""
    path = directory / name
    try:
        if path.exists() and path.stat().st_size > MAX_BYTES:
            path.unlink()
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text)
    except OSError:
        return ""
    return str(path)


def write(message: str) -> None:
    append("app.log", f"{time.strftime('%Y-%m-%d %H:%M:%S')} [app] {message}\n")


def write_crash(exc: BaseException) -> str:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    detail = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    return append("crash.log", f"\n===== {stamp} =====\n{detail}")
