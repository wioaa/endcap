# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""打包入口：一个 exe 兼任三个角色。

* 双击（无参数）—— 图形界面；
* ``--helper`` —— 提权后的执行层，无窗口；
* 其余子命令（``probe`` / ``plan`` / ``volumes`` / ``selftest`` …）—— 命令行。

**为什么只打一个 exe**：PyInstaller 的 onedir 产物，可执行文件必须和
``_internal`` 同级 —— 把 helper 放进 ``bin/`` 后它找不到 ``_internal``，直接弹
"Failed to start embedded python interpreter!" 然后阻塞等待点击。而把三个 exe
平铺在根目录，用户又很容易点到 ``Endcap-cli.exe`` 或 ``Endcap-helper.exe``
（按名称排序它们都排在 ``Endcap.exe`` 前面），表现就是"双击没反应"。

一个 exe + 一份 ``_internal``，两个问题一起消失。
"""

from __future__ import annotations

import sys

#: 走命令行的子命令。其它任何参数都按"启动界面"处理 —— 双击时 argv 是空的。
CLI_COMMANDS = {"gui", "volumes", "probe", "plan", "apply", "demo", "selftest"}
CLI_FLAGS = {"--version", "-V", "-h", "--help"}


def _fatal(exc: BaseException) -> int:
    """留下证据 + 告诉用户去哪看。它自己再失败也不能把异常抛出去。"""
    path = ""
    try:
        from endcap.applog import write_crash

        path = str(write_crash(exc))
    except Exception:
        pass
    try:
        import ctypes

        text = f"启动失败：{type(exc).__name__}: {exc}"
        if path:
            text += f"\n\n详细信息已写入：\n{path}"
        ctypes.windll.user32.MessageBoxW(None, text, "Endcap 无法启动", 0x10)
    except Exception:
        pass
    return 1


def _dispatch(argv: list[str]) -> int:
    if argv and argv[0] == "--helper":
        from endcap.daemon.__main__ import main as helper_main

        return helper_main(argv[1:])
    from endcap.cli import main

    if argv and (argv[0] in CLI_COMMANDS or argv[0] in CLI_FLAGS):
        return main(argv)
    return main(["gui"])


if __name__ == "__main__":
    try:
        code = _dispatch(sys.argv[1:])
    except SystemExit:
        raise
    except BaseException as exc:  # 启动期任何异常都要留痕
        code = _fatal(exc)
    raise SystemExit(code)
