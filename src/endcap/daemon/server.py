# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""执行层服务端：两条单向管道、一个会话、一次一个任务。

**为什么是两条管道**：同步（非 OVERLAPPED）句柄上的 I/O 是串行的 —— 一个
阻塞中的 ``ReadFile`` 会把同一句柄上的 ``WriteFile`` 一起卡住。客户端一边等
响应一边发请求，服务端一边发进度一边读取消，只要共用一个句柄就会死锁。
所以拆成：

* ``<名>``      请求：客户端写、服务端读；
* ``<名>-evt``  事件：服务端写、客户端读（响应也走这条）。

两条管道各自严格单向，任何一条上都不会出现"读写抢句柄"。代价是多一次连接，
换来的是不用写 OVERLAPPED + 事件对象那一套。

任务跑在工作线程里，读请求留在主线程 —— 不然「停止」要等整段搬完才生效。
"""

from __future__ import annotations

import os
import threading
import time
import traceback
from typing import Any

from .. import __version__
from ..contract.wire import ProtocolError
from .ipc import (
    ConnectionClosed,
    MessageReader,
    PipeServer,
    PipeTransport,
    current_user_sid,
    security_sddl,
    send_message,
)
from .session import JobSession, RequestError

__all__ = ["HelperServer", "serve", "events_name"]

#: 没有任何客户端连接时的存活时间。界面对话框关了、进程被强杀时，
#: helper 不该永远挂在管理员权限下等着。
IDLE_EXIT_S = 30 * 60

#: 启动后多久还没人来连就自杀。UAC 弹窗可能停留一会儿，但界面连不上时
#: 这个管理员进程不该继续挂着 —— 用户连点几次分析就会攒出一堆。
CONNECT_EXIT_S = 120.0

#: 等客户端建第二条（事件）管道的时间上限。客户端先连请求管道、再连事件管道，
#: 中间可能被杀掉/被拒；无限等下去会让这个提权进程永远卡在 ``ConnectNamedPipe``
#: 里，看门狗也救不了（它看到 ``_req`` 已就绪就跳过）。
EVT_WAIT_S = 20.0

#: 这些操作可能跑几分钟，必须放到工作线程，好让「停止」能被读到。
_LONG_OPS = {"scan", "find", "analyze", "tier", "apply"}


def events_name(pipe_name: str) -> str:
    return f"{pipe_name}-evt"


class HelperServer:
    def __init__(
        self,
        pipe_name: str,
        *,
        token: str = "",
        parent_pid: int = 0,
        session: JobSession | None = None,
        idle_exit_s: float = IDLE_EXIT_S,
        connect_exit_s: float = CONNECT_EXIT_S,
        client_sid: str = "",
        log=None,
    ) -> None:
        # 两条管道都要显式 DACL **和**完整性标签（见 ipc 模块注释）：
        # 提权进程默认建出的管道既没有当前用户 SID，标签又是 High；界面通常
        # Medium、被低完整性启动器拉起时还是 Low，两个层面各拒一次，报的都是
        # WinError 5 —— 所以两样都得给。
        allow = tuple(s for s in (current_user_sid(), client_sid) if s)
        self._log = log or (lambda text: None)
        self._req_pipe = PipeServer(pipe_name, allow_sids=allow)
        self._evt_pipe = PipeServer(events_name(pipe_name), allow_sids=allow)
        self._token = token
        self._parent_pid = parent_pid
        self._session = session or JobSession()
        self._idle_exit_s = idle_exit_s
        self._connect_exit_s = connect_exit_s
        # 把真正交给内核的那串 SDDL 记下来：以后再有「权限不允许」，日志里
        # 一眼就能看出是缺用户 ACE 还是缺完整性标签，不用再猜。
        self._log("管道安全描述符：" + (security_sddl(allow) or "（默认 DACL，界面多半连不上）"))
        self._send_lock = threading.Lock()
        self._req: PipeTransport | None = None
        self._evt: PipeTransport | None = None
        self._reader: MessageReader | None = None
        self._job_thread: threading.Thread | None = None
        self._last_activity = time.monotonic()
        self._ever_connected = False
        self._label_logged = False
        self._evt_deadline = 0.0
        self._quit = False

    # -- 主循环 -----------------------------------------------------------

    def serve_forever(self) -> int:
        self._start_watchdog()
        while not self._quit:
            try:
                if not self._accept_client():
                    self._drop_client()
                    continue
            except OSError as exc:
                self._log(f"管道监听失败：{exc}")
                return 2
            try:
                self._serve_client()
            except ConnectionClosed:
                self._log("客户端断开")
            except ProtocolError as exc:
                self._log(f"协议错误：{exc}")
            except Exception as exc:  # pragma: no cover - 兜底，不能让 helper 静默死
                self._log(f"服务循环异常：{exc}\n{traceback.format_exc()}")
            finally:
                self._drop_client()
        self._req_pipe.close()
        self._evt_pipe.close()
        return 0

    def _accept_client(self) -> bool:
        """连上两条管道 + PID 校验 + 握手。任何一步不对就断开，绝不降级放行。"""
        self._req = self._req_pipe.listen()
        # 请求管道一接通就建事件管道：客户端此刻正在重试创建它，建好即连上。
        # 客户端也可能连上请求管道就死了 —— 那就没人来建第二条，这里会一直阻塞，
        # 所以给看门狗一个期限（见 _start_watchdog），到点直接退出进程。
        self._evt_deadline = time.monotonic() + EVT_WAIT_S
        self._evt = self._evt_pipe.listen()
        self._evt_deadline = 0.0
        self._last_activity = time.monotonic()
        self._log_labels_once()

        if self._parent_pid:
            pid = self._req.client_pid()
            if pid != self._parent_pid:
                self._log(f"拒绝连接：客户端 PID {pid} 不是父进程 {self._parent_pid}")
                # 认领不了就别继续挂着：一个管理员权限的管道不该给陌生人
                # 反复试错的机会。直接退出比"继续等下一个"更安全。
                self._quit = True
                return False

        reader = MessageReader(self._req)
        try:
            first = reader.read()
        except (ConnectionClosed, ProtocolError):
            return False
        if first.get("op") != "hello":
            self._reply(first, ok=False, error="首帧必须是 hello", code="handshake")
            return False
        if self._token and str(first.get("token") or "") != self._token:
            self._reply(first, ok=False, error="令牌不匹配", code="handshake")
            self._quit = True
            return False
        self._token = ""  # 一次性
        self._reader = reader
        self._reply(
            first,
            ok=True,
            data={
                "version": __version__,
                "elevated": self._session.elevated,
                "pid": os.getpid(),
                "pid_check": bool(self._parent_pid),
            },
        )
        self._log(f"客户端已连接（PID {self._req.client_pid()}）")
        self._ever_connected = True
        return True

    def _serve_client(self) -> None:
        assert self._reader is not None
        while not self._quit:
            message = self._reader.read()
            self._last_activity = time.monotonic()
            self._dispatch(message)

    def _log_labels_once(self) -> None:
        """标签有没有贴上去，只记一次（每轮重连都刷会淹没日志）。"""
        if self._label_logged:
            return
        self._label_logged = True
        for role, pipe in (("请求", self._req_pipe), ("事件", self._evt_pipe)):
            if not pipe.label_error:
                continue
            # 标签设不上只可能是策略或实现层面拦了（Low 已经是最低一档，通常能设）。
            # 这时对象标签随创建者，不会高于调用方，退回只带 DACL 也不会被 MIC 拦。
            self._log(
                f"{role}管道没能设置完整性标签（WinError {pipe.label_error}）："
                "退回只带 DACL 的安全属性"
            )

    def _drop_client(self) -> None:
        for pipe, transport in ((self._req_pipe, self._req), (self._evt_pipe, self._evt)):
            if transport is None:
                continue
            try:
                pipe.recycle(transport)
            except Exception:  # pragma: no cover - 断开失败不影响下次连接
                pass
        self._req = None
        self._evt = None
        self._reader = None

    # -- 分发 -------------------------------------------------------------

    def _dispatch(self, message: dict[str, Any]) -> None:
        op = str(message.get("op") or "")
        if op == "quit":
            self._reply(message, ok=True, data={"bye": True})
            self._quit = True
            return
        if op == "cancel":
            # 立刻回，不等工作线程 —— 用户点「停止」要马上有反馈。
            try:
                data = self._session.call("cancel", {}, lambda event: None)
            except RequestError as exc:
                self._reply(message, ok=False, error=exc.message, code=exc.code)
                return
            self._reply(message, ok=True, data=data)
            return
        if self._job_thread is not None and self._job_thread.is_alive():
            self._reply(message, ok=False, error="已有任务在执行", code="busy")
            return
        if op in _LONG_OPS:
            thread = threading.Thread(
                target=self._run_and_reply, args=(message, op), name=f"job-{op}", daemon=True
            )
            self._job_thread = thread
            thread.start()
            return
        self._run_and_reply(message, op)

    def _run_and_reply(self, message: dict[str, Any], op: str) -> None:
        payload = {k: v for k, v in message.items() if k not in ("id", "op", "token")}

        def emit(event: dict[str, Any]) -> None:
            self._send({"id": message.get("id"), **event})

        try:
            data = self._session.call(op, payload, emit)
        except RequestError as exc:
            self._reply(
                message,
                ok=False,
                error=exc.message,
                code=exc.code,
                extra={"needs_admin": exc.needs_admin},
            )
        except ConnectionClosed:
            pass
        except Exception as exc:  # pragma: no cover
            self._log(f"{op} 失败：{exc}\n{traceback.format_exc()}")
            self._reply(message, ok=False, error=f"{op} 失败：{exc}", code="internal")
        else:
            self._reply(message, ok=True, data=data)

    # -- 收发 -------------------------------------------------------------

    def _send(self, message: dict[str, Any]) -> bool:
        transport = self._evt
        if transport is None:
            return False
        with self._send_lock:
            try:
                send_message(transport, message)
                return True
            except ConnectionClosed:
                return False

    def _reply(
        self,
        request: dict[str, Any],
        *,
        ok: bool,
        data: dict[str, Any] | None = None,
        error: str = "",
        code: str = "",
        extra: dict[str, Any] | None = None,
    ) -> None:
        message = {"id": request.get("id"), "ok": ok}
        if data is not None:
            message["data"] = data
        if error:
            message["error"] = error
        if code:
            message["code"] = code
        if extra:
            message.update(extra)
        self._send(message)

    # -- 看门狗 -----------------------------------------------------------

    def _start_watchdog(self) -> None:
        if self._idle_exit_s <= 0:
            return

        def watch() -> None:
            while not self._quit:
                time.sleep(5)
                # 客户端连了请求管道却没建事件管道：这个进程已经没用了，
                # 而且正卡在 ConnectNamedPipe 里等一个永远不会来的连接。
                if self._evt_deadline and time.monotonic() > self._evt_deadline:
                    self._log(f"客户端 {EVT_WAIT_S:.0f} 秒内没建事件管道，退出")
                    os._exit(0)
                if self._req is not None:
                    continue
                idle = time.monotonic() - self._last_activity
                if not self._ever_connected:
                    if idle > self._connect_exit_s:
                        self._log(
                            f"{self._connect_exit_s:.0f} 秒内没有任何客户端连上来，退出"
                        )
                        # 没有连接时阻塞在 listen() 里，只能直接退出进程。
                        os._exit(0)
                elif idle > self._idle_exit_s:
                    self._log("空闲超时，退出")
                    os._exit(0)

        threading.Thread(target=watch, name="watchdog", daemon=True).start()


def serve(
    pipe_name: str,
    *,
    token: str = "",
    parent_pid: int = 0,
    session: JobSession | None = None,
    client_sid: str = "",
    connect_exit_s: float = CONNECT_EXIT_S,
    log=None,
) -> int:
    return HelperServer(
        pipe_name,
        token=token,
        parent_pid=parent_pid,
        session=session,
        client_sid=client_sid,
        connect_exit_s=connect_exit_s,
        log=log,
    ).serve_forever()
