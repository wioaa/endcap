# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""界面侧的客户端：连接执行层、发请求、收进度。

一次只有一个请求在飞（单文件工具，任务天然串行），所以协议不需要多路复用：
响应按 ``id`` 归位，事件（进度/阶段/单段完成）交给当前请求的回调。

两条管道各走一个方向：请求从主线程写到 ``<名>``，响应与进度由读线程从
``<名>-evt`` 拿回来。这样写请求时不会有阻塞中的 ``ReadFile`` 卡住句柄 ——
同步句柄上的 I/O 是串行的，共用一个句柄必然死锁（服务端注释里有详细说明）。
"""

from __future__ import annotations

import os
import secrets
import sys
import threading
from typing import Any, Callable

from .ipc import (
    ConnectionClosed,
    MessageReader,
    PipeClient,
    PipeTransport,
    current_user_sid,
    send_message,
)
from .server import events_name

__all__ = [
    "HelperError",
    "HelperClient",
    "helper_command",
    "helper_workdir",
    "new_pipe_name",
    "spawn_helper",
]

EventCallback = Callable[[dict[str, Any]], None]


class HelperError(Exception):
    def __init__(self, message: str, *, code: str = "error", needs_admin: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.needs_admin = needs_admin


def new_pipe_name() -> str:
    """管道名带 128 位随机数。猜不到 = 连不上，这是第一道门。"""
    return f"Endcap-{secrets.token_hex(16)}"


def helper_command(
    pipe_name: str, token: str, parent_pid: int, client_sid: str = ""
) -> tuple[str, str]:
    """返回 ``(可执行文件, 参数串)``。打包后用自己的 exe，源码跑用 python。

    ``--client-sid`` 是本进程的用户 SID。常规提权（同一账户）时 helper 自己
    就能取到同一个值，不需要它；但 UAC 里输入**另一个管理员账号**时，helper
    的令牌属于那个账户，界面就过不了管道 ACL 了。带上这个 SID，helper 才能
    把访问权放给真正的调用者。
    """
    args = f'--pipe "{pipe_name}" --token {token} --parent {parent_pid}'
    if client_sid:
        args += f' --client-sid "{client_sid}"'
    if getattr(sys, "frozen", False):
        # 打包后只有一个 exe：执行层由它自己以 --helper 模式再起一份。
        # 不能把 helper 单独放进子目录 —— onedir 产物必须和 _internal 同级，
        # 挪走就找不到运行时，弹 "Failed to start embedded python interpreter!"。
        return sys.executable, "--helper " + args
    exe = sys.executable
    pythonw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.exists(pythonw):
        exe = pythonw
    return exe, f'-m endcap.daemon {args}'


def helper_workdir(exe: str) -> str | None:
    """执行层的工作目录。

    打包后就是 exe 所在目录（它自己找得到 ``_internal``）。

    源码模式下执行层是 ``pythonw -m endcap.daemon``：``-m`` 只把**当前目录**
    放进 ``sys.path``，所以工作目录必须是 ``src``，否则子进程 import 不到包、
    在没有控制台的情况下静默退出 —— 表现成「点了没反应 / 日志一条都没有」。
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(exe) or None
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def spawn_helper(pipe_name: str, token: str, parent_pid: int) -> None:
    """用 UAC 拉起执行层。

    ``ShellExecuteW`` 返回值 > 32 才算成功；5 是用户点了「否」。这两种情况
    必须分开报 —— 「你在 UAC 上点了取消」和「程序坏了」是两回事。
    """
    import ctypes

    exe, params = helper_command(pipe_name, token, parent_pid, current_user_sid())
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    shell32.ShellExecuteW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        ctypes.c_int,
    ]
    workdir = helper_workdir(exe)
    result = shell32.ShellExecuteW(None, "runas", exe, params, workdir, 0)
    code = int(result or 0)
    if code <= 32:
        if code == 5:
            raise HelperError("你取消了管理员授权，执行层没有启动。", code="elevation_denied")
        raise HelperError(f"无法启动执行层（ShellExecute={code}）", code="spawn_failed")


class HelperClient:
    def __init__(self, pipe_name: str, token: str, *, connect_timeout: float = 60.0) -> None:
        self.pipe_name = pipe_name
        self._token = token
        self._connect_timeout = connect_timeout
        self._req: PipeTransport | None = None
        self._evt: PipeTransport | None = None
        self._reader: MessageReader | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._pending: dict[int, dict[str, Any]] = {}
        self._next_id = 1
        self._closed = False
        self._error: str = ""
        self.info: dict[str, Any] = {}

    # -- 生命周期 ---------------------------------------------------------

    def connect(self) -> dict[str, Any]:
        req = PipeClient(self.pipe_name).connect(self._connect_timeout)
        try:
            evt = PipeClient(events_name(self.pipe_name)).connect(self._connect_timeout)
        except OSError:
            req.close()
            raise
        self._req = req
        self._evt = evt
        self._reader = MessageReader(evt)
        self._thread = threading.Thread(target=self._read_loop, name="helper-reader", daemon=True)
        self._thread.start()
        self.info = self.request("hello", token=self._token, timeout=15.0)
        return self.info

    @property
    def alive(self) -> bool:
        return not self._closed and self._thread is not None and self._thread.is_alive()

    def close(self, *, say_bye: bool = True) -> None:
        if self._closed:
            return
        if say_bye and self.alive:
            try:
                self.request("quit", timeout=1.5)
            except Exception:
                pass
        self._closed = True
        for transport in (self._req, self._evt):
            if transport is not None:
                transport.close()
        self._wake_all("连接已关闭")

    # -- 请求 -------------------------------------------------------------

    def request(
        self,
        op: str,
        *,
        on_event: EventCallback | None = None,
        timeout: float | None = None,
        **payload: Any,
    ) -> dict[str, Any]:
        if self._req is None:
            raise HelperError("执行层没有连接", code="not_connected")
        with self._lock:
            request_id = self._next_id
            self._next_id += 1
            slot: dict[str, Any] = {
                "event": threading.Event(),
                "response": None,
                "on_event": on_event,
            }
            self._pending[request_id] = slot
        try:
            send_message(self._req, {"id": request_id, "op": op, **payload})
        except ConnectionClosed as exc:
            self._pending.pop(request_id, None)
            self._closed = True
            raise HelperError(f"执行层连接已断开：{exc}", code="disconnected") from exc

        if not slot["event"].wait(timeout):
            self._pending.pop(request_id, None)
            raise HelperError(f"{op} 超时（{timeout:.0f} 秒）", code="timeout")
        response = slot["response"]
        if response is None:
            raise HelperError(self._error or "执行层没有返回", code="disconnected")
        if not response.get("ok"):
            raise HelperError(
                str(response.get("error") or "执行层返回失败"),
                code=str(response.get("code") or "error"),
                needs_admin=bool(response.get("needs_admin")),
            )
        return dict(response.get("data") or {})

    # -- 读线程 -----------------------------------------------------------

    def _read_loop(self) -> None:
        assert self._reader is not None
        while not self._closed:
            try:
                message = self._reader.read()
            except (ConnectionClosed, OSError) as exc:
                self._closed = True
                self._wake_all(f"执行层连接中断：{exc}")
                return
            except Exception as exc:  # pragma: no cover - 协议错误
                self._closed = True
                self._wake_all(f"执行层返回了无法解析的数据：{exc}")
                return
            request_id = message.get("id")
            if "event" in message:
                slot = self._pending.get(request_id)
                if slot is not None and slot["on_event"] is not None:
                    try:
                        slot["on_event"](message)
                    except Exception:  # pragma: no cover - 界面回调不该拖死读线程
                        pass
                continue
            slot = self._pending.pop(request_id, None)
            if slot is None:
                continue
            slot["response"] = message
            slot["event"].set()

    def _wake_all(self, reason: str) -> None:
        self._error = reason
        pending = list(self._pending.values())
        self._pending.clear()
        for slot in pending:
            slot["response"] = None
            slot["event"].set()
