# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""命名管道端到端：握手、请求、事件、拒绝、退出。

用的是**真的**命名管道（不是内存替身），因为最容易出错的恰恰是系统调用那层：
同步句柄上的阻塞读会不会卡住写、连接建立的先后顺序、断开后能不能重连。
这些只有真跑一遍才知道。
"""

from __future__ import annotations

import os
import sys
import threading
import time

import pytest

from endcap.daemon.client import HelperClient, HelperError, new_pipe_name
from endcap.daemon.server import HelperServer, events_name

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="命名管道只在 Windows 上")

TOKEN = "0123456789abcdef0123456789abcdef"


class Boom(Exception):
    pass


class StubSession:
    """执行层替身：不动磁盘，专测协议。"""

    elevated = False

    def __init__(self) -> None:
        self.cancelled = False

    def call(self, op, payload, emit):
        if op == "ping":
            return {"elevated": False, "has_volume": False, "has_file": False, "busy": False}
        if op == "volumes":
            return {"volumes": []}
        if op == "slow":
            for i in range(3):
                emit({"event": "progress", "done_clusters": i + 1, "total_clusters": 3})
                time.sleep(0.01)
            return {"ok": True}
        if op == "cancel":
            self.cancelled = True
            return {"cancelled": True}
        if op == "boom":
            raise RuntimeError("执行层炸了")
        if op == "reject":
            from endcap.daemon.session import RequestError

            raise RequestError("这个盘不行", code="no_volume")
        raise AssertionError(f"未知 op {op}")


def start_server(name: str, *, token: str = TOKEN, parent: int | None = None, session=None):
    server = HelperServer(
        name,
        token=token,
        parent_pid=os.getpid() if parent is None else parent,
        session=session or StubSession(),
        idle_exit_s=0,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def test_handshake_request_and_quit():
    name = new_pipe_name()
    server, thread = start_server(name)
    client = HelperClient(name, TOKEN)
    try:
        info = client.connect()
        assert info["pid"] == os.getpid()
        assert client.info["pid_check"] is True
        assert client.request("ping")["elevated"] is False
        assert client.request("volumes")["volumes"] == []
        client.request("quit")
        thread.join(timeout=5)
        assert not thread.is_alive(), "quit 之后服务端应当退出"
    finally:
        client.close(say_bye=False)


def test_events_arrive_on_the_event_pipe_in_order():
    name = new_pipe_name()
    server, thread = start_server(name)
    client = HelperClient(name, TOKEN)
    seen: list[int] = []
    try:
        client.connect()
        data = client.request("slow", on_event=lambda e: seen.append(e.get("done_clusters") or 0))
        assert data["ok"] is True
        assert seen == [1, 2, 3], "进度事件应当按顺序、在响应之前全部到达"
    finally:
        client.close()
        thread.join(timeout=5)


def test_wrong_token_is_rejected():
    name = new_pipe_name()
    server, thread = start_server(name)
    client = HelperClient(name, "ffffffffffffffffffffffffffffffff")
    with pytest.raises(HelperError) as info:
        client.connect()
    assert info.value.code in ("handshake", "disconnected", "timeout")
    client.close(say_bye=False)
    thread.join(timeout=5)
    assert not thread.is_alive(), "令牌不对时服务端应当直接退出，而不是继续挂着"


def test_foreign_parent_is_rejected():
    """不是发起者的进程连上来，服务端必须直接断开。"""
    name = new_pipe_name()
    server, thread = start_server(name, parent=1)
    client = HelperClient(name, TOKEN)
    with pytest.raises((HelperError, OSError)):
        client.connect()
    client.close(say_bye=False)
    thread.join(timeout=5)
    assert not thread.is_alive(), "陌生 PID 连上来时服务端应当退出"


def test_error_response_keeps_code_and_message():
    name = new_pipe_name()
    server, thread = start_server(name)
    client = HelperClient(name, TOKEN)
    try:
        client.connect()
        with pytest.raises(HelperError) as info:
            client.request("reject")
        assert info.value.code == "no_volume"
        assert "这个盘不行" in info.value.message
    finally:
        client.close()
        thread.join(timeout=5)


def test_internal_failure_does_not_kill_the_server():
    name = new_pipe_name()
    server, thread = start_server(name)
    client = HelperClient(name, TOKEN)
    try:
        client.connect()
        with pytest.raises(HelperError) as info:
            client.request("boom")
        assert info.value.code == "internal"
        # 服务端还活着：下一个请求照常
        assert client.request("ping")["busy"] is False
    finally:
        client.close()
        thread.join(timeout=5)


def test_events_pipe_name_is_derived():
    assert events_name("X") == "X-evt"


def test_current_user_sid_looks_like_a_sid():
    from endcap.daemon.ipc import current_user_sid

    sid = current_user_sid()
    assert sid.startswith("S-1-5-"), f"取到的不是 SID：{sid!r}"


def test_security_attributes_cache_and_fallback():
    from endcap.daemon.ipc import current_user_sid, security_attributes

    sid = current_user_sid()
    first = security_attributes((sid,))
    assert first is not None, "提权进程必须能建出带用户 SID 的 DACL"
    assert security_attributes((sid,)) is first, "同一组 SID 应当走缓存"
    assert security_attributes(()) is None, "没有 SID 时退回默认 DACL"


def test_pipe_dacl_actually_grants_the_calling_user():
    """核心回归：提权进程建管道时，ACL 里必须有当前用户的 ACE。

    这就是那个 ``WinError 5`` 的成因 —— 默认 DACL 只有 SYSTEM 和
    Administrators，提权令牌的 owner 是 Administrators 组，用户 SID 根本不
    在里面，界面（标准令牌）连过去就被拒。这里把描述符转回 SDDL 读一遍，
    确认用户 SID 真的进去了，而不是"调用没报错"。
    """
    from endcap.daemon.ipc import current_user_sid

    sid = current_user_sid()
    sddl = sddl_of_security_attributes(sid)
    assert sid in sddl, f"DACL 里没有当前用户：{sddl}"
    assert ";;;SY)" in sddl and ";;;BA)" in sddl, f"系统/管理员权限不该被丢掉：{sddl}"


def test_pipe_integrity_label_is_low_and_no_write_up():
    """第二个 ``WinError 5`` 的成因：管道对象的强制完整性标签（MIC）。

    提权进程建的管道默认继承 High 标签；界面通常是 Medium，被低完整性启动器
    拉起时还会是 Low。低等级对高等级的对象**写**属于 write-up，内核在检查 ACL
    之前就拒了，DACL 写得再对也没用。

    实测对照（同机、同 SID、同 DACL，只差标签）：不给标签时 Low 客户端拿到
    ``WinError 5``；标成 ``ME`` 时 Medium 能连、**Low 仍然拿到 5**；标成 ``LW``
    两种都能连。所以这里断言标签是 ``LW``：``NW`` = no-write-up，``LW`` = Low。
    """
    from endcap.daemon.ipc import current_user_sid

    sddl = sddl_of_security_attributes(current_user_sid())
    assert "S:(ML;;NW;;;LW)" in sddl, f"缺少 Low + no-write-up 的完整性标签：{sddl}"


def test_created_pipe_object_really_carries_the_label_and_user_ace():
    """读回**内核对象**上的描述符。

    前面两条测的是"我们生成了什么 SD"，这条测"内核真的把它贴到管道上了"。
    区分这两件事很要紧：本次事故里 DACL 一直是写对的，问题是另一层（标签）
    在 ACL 之前就把连接拒了，光看自己生成的字符串永远发现不了。
    """
    from endcap.daemon.ipc import PipeClient, PipeServer, current_user_sid

    sid = current_user_sid()
    name = new_pipe_name()
    server = PipeServer(name, allow_sids=(sid,))
    accepted: dict[str, object] = {}

    def listen() -> None:
        try:
            accepted["transport"] = server.listen()
        except OSError as exc:  # pragma: no cover - 建不出管道就没法测
            accepted["error"] = exc

    thread = threading.Thread(target=listen, daemon=True)
    thread.start()
    transport = None
    try:
        # 能拿到 GENERIC_READ|GENERIC_WRITE 本身就是第一层证据（标签不挡 Medium）。
        transport = PipeClient(name).connect(10.0)
        sddl = object_sddl(transport.handle)
    finally:
        if transport is not None:
            transport.close()
        thread.join(timeout=5)
        server_side = accepted.get("transport")
        if server_side is not None:
            server_side.close()  # type: ignore[union-attr]
        else:
            server.close()

    assert sid in sddl, f"对象上的 DACL 没有当前用户：{sddl}"
    assert "ML;;NW;;;LW" in sddl, f"对象上的完整性标签不对：{sddl}"


def object_sddl(handle: int) -> str:
    """读回一个内核对象（此处是管道）上的 DACL + 完整性标签，转成 SDDL。"""
    import ctypes
    from ctypes import wintypes

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi.GetSecurityInfo.restype = wintypes.DWORD
    advapi.GetSecurityInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.LPVOID),
        ctypes.POINTER(wintypes.LPVOID),
    ]
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wintypes.BOOL
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.ULONG),
    ]

    # DACL|LABEL。不带 SACL：读 SACL 要 SE_SECURITY 特权，而标签用 LABEL 位就能取到。
    info = 0x4 | 0x10
    handles = [wintypes.LPVOID() for _ in range(4)]
    sd = wintypes.LPVOID()
    rc = advapi.GetSecurityInfo(
        wintypes.HANDLE(handle),
        6,  # SE_KERNEL_OBJECT
        info,
        ctypes.byref(handles[0]),
        ctypes.byref(handles[1]),
        ctypes.byref(handles[2]),
        ctypes.byref(handles[3]),
        ctypes.byref(sd),
    )
    assert rc == 0, f"读不回管道对象的描述符（WinError {rc}）"
    text = ctypes.c_void_p()
    length = wintypes.ULONG(0)
    ok = advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(
        sd, 1, info, ctypes.byref(text), ctypes.byref(length)
    )
    assert ok, "对象描述符转 SDDL 失败"
    from endcap.daemon.ipc import _kernel32

    kernel32 = _kernel32()
    try:
        return ctypes.wstring_at(text.value) if text.value else ""
    finally:
        if text.value:
            kernel32.LocalFree(text)
        kernel32.LocalFree(sd)


def test_pipe_falls_back_to_dacl_only_when_label_is_refused(monkeypatch):
    """低完整性进程设标签等于"抬高"，内核给 WinError 1314。

    这时必须退回**只带 DACL**（不能退成默认 DACL，也不能把执行层打死）：
    对象标签随创建者也是 Low，Medium 调用方写下来是 write-down，本来就不拦。
    """
    import ctypes

    from endcap.daemon.ipc import PipeServer, current_user_sid

    server = PipeServer(new_pipe_name(), allow_sids=(current_user_sid(),))
    attempts: list[bool] = []

    def fake_create(attributes):
        # 用对象身份区分"带标签的那份"和"退回的那份"：两者都不是 None。
        attempts.append(attributes is server._sa)
        if attributes is server._sa:
            ctypes.set_last_error(1314)
            return None
        return 4242  # 假句柄：只要不走 ConnectNamedPipe 就够了

    monkeypatch.setattr(server, "_create", fake_create)
    assert server._open() == 4242
    assert attempts == [True, False], "应当先试带标签、失败后退回只带 DACL"
    assert server.label_error == 1314
    assert server.labelled is False


def test_security_sddl_is_a_pure_function():
    """SDDL 构造是纯函数：没 SID 就返回空串（调用方退回默认 DACL，不该崩）。"""
    from endcap.daemon.ipc import current_user_sid, security_sddl

    sid = current_user_sid()
    text = security_sddl((sid, ""))
    assert text.startswith("D:(A;;GA;;;SY)(A;;GA;;;BA)"), text
    assert text.count(sid) == 1, "重复 SID 应当被去重"
    assert security_sddl(()) == ""


def sddl_of_security_attributes(sid: str) -> str:
    """把 ``security_attributes`` 造出的描述符转回 SDDL（含 SACL，才看得到标签）。"""
    import ctypes
    from ctypes import wintypes

    from endcap.daemon.ipc import _kernel32, security_attributes

    attributes = security_attributes((sid,))
    assert attributes is not None

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = wintypes.BOOL
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.ULONG),
    ]
    kernel32 = _kernel32()

    # 0x1F = OWNER|GROUP|DACL|SACL|LABEL。不带 LABEL 就看不到 MIC 标签。
    raw = ctypes.c_void_p()
    ok = advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(
        ctypes.c_void_p(attributes.lpSecurityDescriptor), 1, 0x1F, ctypes.byref(raw), None
    )
    assert ok, "描述符应当能转回 SDDL"
    try:
        return ctypes.wstring_at(raw.value) if raw.value else ""
    finally:
        if raw.value:
            kernel32.LocalFree(raw)


def test_helper_command_carries_client_sid():
    """UAC 换账号提权时，helper 的令牌属于另一个账户，得靠这个参数放行。"""
    from endcap.daemon.client import helper_command

    _, args = helper_command("Pipe", "tok", 1234, "S-1-5-21-1-2-3-1001")
    assert "--client-sid" in args and "S-1-5-21-1-2-3-1001" in args
    _, bare = helper_command("Pipe", "tok", 1234)
    assert "--client-sid" not in bare

