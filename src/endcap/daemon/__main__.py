# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""执行层入口：``Endcap-helper.exe --pipe <名> --token <串> --parent <PID>``。

它没有界面，也不该有：所有交互都在用户态那个进程里。这里的职责只有
「等连接 → 执行请求 → 退出」，以及把日志写到能查的地方。

为什么日志写文件而不是 stderr：打包成窗口程序后没有 stdout，崩溃现场就没了。
"""

from __future__ import annotations

import argparse
import sys
import time
import traceback
from pathlib import Path

from .. import __version__
from ..applog import append

__all__ = ["main", "log_path"]

MAX_LOG_BYTES = 1024 * 1024


def log_path() -> Path | None:
    """执行层日志的落点。可能为 ``None``（所有候选目录都不可写）。"""
    from ..applog import log_dir

    directory = log_dir()
    return None if directory is None else directory / "helper.log"


class _Log:
    def __init__(self, path: Path | None = None) -> None:
        self._path = path

    def __call__(self, text: str) -> None:
        line = f"{time.strftime('%H:%M:%S')} [helper] {text}\n"
        if self._path is not None:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                if self._path.exists() and self._path.stat().st_size > MAX_LOG_BYTES:
                    self._path.unlink()
                with open(self._path, "a", encoding="utf-8") as handle:
                    handle.write(line)
                return
            except OSError:
                pass
        # 没指定路径、或指定的写不了：交给统一的候选目录逻辑。
        append("helper.log", line)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="endcap-helper", add_help=True)
    parser.add_argument("--pipe", required=False, default="", help="命名管道名（不含 \\\\.\\pipe\\ 前缀）")
    parser.add_argument("--token", default="", help="一次性握手令牌")
    parser.add_argument("--parent", type=int, default=0, help="只接受这个 PID 的连接")
    parser.add_argument(
        "--client-sid",
        default="",
        help="发起方进程的用户 SID；UAC 换账号提权时靠它放开管道 ACL",
    )
    parser.add_argument("--log", default="", help="日志文件路径")
    parser.add_argument("--idle-exit", type=float, default=0.0, help="空闲多少秒后退出（0 = 默认值）")
    parser.add_argument("--version", action="store_true", help="打印版本并退出")
    args = parser.parse_args(argv)

    if args.version:
        print(f"Endcap helper {__version__}")
        return 0
    if not args.pipe:
        print("需要 --pipe", file=sys.stderr)
        return 2

    log = _Log(Path(args.log) if args.log else None)
    log(
        f"启动 v{__version__}，管道 {args.pipe}，父进程 {args.parent or '任意'}"
        f"，调用方 SID {args.client_sid or '（同账户）'}"
    )

    from endcap.daemon.server import IDLE_EXIT_S, HelperServer
    from endcap.daemon.session import JobSession

    # 用绝对导入而不是相对：打包后入口脚本会被改成顶层脚本，相对导入的父包
    # 可能还没初始化，`from .server` 会直接 ImportError。
    server = HelperServer(
        args.pipe,
        token=args.token,
        parent_pid=args.parent,
        session=JobSession(),
        idle_exit_s=args.idle_exit or IDLE_EXIT_S,
        client_sid=args.client_sid,
        log=log,
    )
    try:
        return server.serve_forever()
    except Exception as exc:  # pragma: no cover
        log(f"顶层异常：{exc}\n{traceback.format_exc()}")
        return 3


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
