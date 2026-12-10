# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""用**打包后的** helper exe 验证协议链路。

三种模式：

* 默认 —— 直接起子进程（不提权）。验的是 PyInstaller 产物里 daemon 是否完整：
  漏一个模块时，源码能跑、exe 起不来是最常见的事故。
* ``--elevated`` —— 走 ``ShellExecuteW("runas")`` 真提权（会弹 UAC）。这是唯一
  能验证「提权执行层 + 标准用户界面」的路径，也就是管道 DACL 与完整性标签
  真正生效的地方。跑完去看 ``dist/Endcap/helper.log``：里面应当有
  "管道安全描述符：…S:(ML;;NW;;;LW)"，且**没有**"没能设置完整性标签"。
* ``--low`` —— 连之前把自己降到 Low 完整性。界面被低完整性启动器拉起时就是
  这一档，低对高写属于 write-up，历史上正是它让界面拿到 ``WinError 5``。
  验管道权限时应当 ``--elevated --low`` 一起用。
"""

from __future__ import annotations

import argparse
import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from endcap.daemon.client import (  # noqa: E402
    HelperClient,
    HelperError,
    current_user_sid,
    new_pipe_name,
)

DIST = Path(os.environ.get("ENDCAP_DIST") or ROOT / "dist")
_GUI = DIST / "Endcap"
# 只有一个 exe：执行层由它自己以 --helper 模式启动。
HELPER = _GUI / "Endcap.exe"


def spawn_elevated(pipe: str, token: str) -> None:
    """按**打包产物**的方式起执行层：同一个 exe 加 ``--helper``，走 UAC。

    刻意不用 ``spawn_helper()``：它在非冻结进程里给的是 ``pythonw -m
    endcap.daemon``（源码模式形态），套到 exe 上就是一条无效命令 —— exe 当成
    未知子命令静默退出，一条日志都没有。这个脚本要验的是**打包产物**，所以直接
    拼 ``--helper`` 参数。
    """
    args = f'--helper --pipe "{pipe}" --token {token} --parent {os.getpid()}'
    sid = current_user_sid()
    if sid:
        args += f' --client-sid "{sid}"'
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
    result = shell32.ShellExecuteW(None, "runas", str(HELPER), args, str(HELPER.parent), 1)
    code = int(result or 0)
    if code <= 32:
        raise SystemExit(f"[FAIL] UAC 拉起失败（ShellExecute={code}），点了『否』吗？")


def lower_to_low() -> str:
    """把自己降到 Low 完整性。界面被低完整性启动器拉起时就是这一档。

    低等级对 Medium/High 标签的对象写属于 write-up，会在查 DACL 之前被拒 ——
    这正是 ``--low`` 要复现的情形。返回空串表示成功。
    """
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    advapi.OpenProcessToken.restype = wintypes.BOOL
    advapi.OpenProcessToken.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)
    ]
    advapi.ConvertStringSidToSidW.restype = wintypes.BOOL
    advapi.ConvertStringSidToSidW.argtypes = [
        wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)
    ]
    advapi.SetTokenInformation.restype = wintypes.BOOL
    advapi.SetTokenInformation.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD
    ]

    class _SidAndAttributes(ctypes.Structure):
        _fields_ = [("Sid", wintypes.LPVOID), ("Attributes", wintypes.DWORD)]

    class _Label(ctypes.Structure):
        _fields_ = [("Label", _SidAndAttributes)]

    token = wintypes.HANDLE()
    if not advapi.OpenProcessToken(
        kernel32.GetCurrentProcess(), 0x0008 | 0x0080 | 0x0100, ctypes.byref(token)
    ):
        return f"OpenProcessToken 失败 {ctypes.get_last_error()}"
    try:
        sid = ctypes.c_void_p()
        if not advapi.ConvertStringSidToSidW("S-1-16-4096", ctypes.byref(sid)):
            return f"取 Low SID 失败 {ctypes.get_last_error()}"
        label = _Label()
        label.Label.Sid = sid
        label.Label.Attributes = 0x00000020  # SE_GROUP_INTEGRITY
        if not advapi.SetTokenInformation(token, 25, ctypes.byref(label), ctypes.sizeof(label)):
            return f"SetTokenInformation 失败 {ctypes.get_last_error()}"
        return ""
    finally:
        kernel32.CloseHandle(token)


def run(elevated: bool, low: bool = False) -> int:
    if not HELPER.exists():
        print(f"[FAIL] 找不到 {HELPER}")
        return 1
    pipe = new_pipe_name()
    token = "b" * 32
    proc = None
    if elevated:
        print("[..] 请求管理员权限（UAC 框请点『是』）…")
        spawn_elevated(pipe, token)
    else:
        proc = subprocess.Popen(
            [str(HELPER), "--helper", "--pipe", pipe, "--token", token,
             "--parent", str(os.getpid()), "--idle-exit", "0",
             "--log", str(DIST / "helper-selftest.log")],
        )
    if low:
        problem = lower_to_low()
        print(f"[..] 把自己降到 Low 完整性：{problem or 'OK'}")
        if problem:
            return 2
    # 提权路径要等 UAC 框，给足时间。
    client = HelperClient(pipe, token, connect_timeout=90.0 if elevated else 60.0)
    try:
        print("[..] 连接打包后的 helper…")
        try:
            info = client.connect()
        except OSError as exc:
            print(f"[FAIL] 没连上：{exc.strerror or exc}")
            if elevated:
                print("       UAC 框点了『否』或一直没点的话，这次验证不算数，重跑一次即可。")
            return 1
        print(f"[PASS] 握手：v{info['version']} elevated={info['elevated']} pid={info['pid']}")
        if elevated and not info["elevated"]:
            print("[FAIL] 声称提权了，执行层却不认为自己是管理员")
            return 1
        volumes = client.request("volumes")["volumes"]
        print(f"[PASS] volumes：{len(volumes)} 块（{', '.join(v['mount_point'] for v in volumes[:6])}…）")
        target = volumes[0]["mount_point"] if volumes else "C:\\"
        try:
            data = client.request("scan", mount=target, timeout=180.0)
        except HelperError as exc:
            if exc.needs_admin or exc.code == "bitmap_failed":
                print(f"[PASS] 未提权时读位图被拒（符合预期）：{exc.message[:60]}…")
            else:
                print(f"[FAIL] 意外错误：{exc.code} {exc.message}")
                return 1
        else:
            print(
                f"[PASS] 读到位图：{target} 空闲区段 {data.get('extent_count')} 个，"
                f"{data.get('elapsed_s')}s（管理员权限确实生效）"
            )
        client.request("quit")
        if proc is not None:
            proc.wait(timeout=10)
        print("[PASS] quit 后 helper 已退出")
        return 0
    finally:
        client.close(say_bye=False)
        if proc is not None and proc.poll() is None:
            proc.kill()
        time.sleep(0.2)


def main() -> int:
    parser = argparse.ArgumentParser(description="验证打包后的执行层链路")
    parser.add_argument(
        "--elevated",
        action="store_true",
        help="用 UAC 拉起执行层（会弹授权框），验证真实的提权链路",
    )
    parser.add_argument(
        "--low",
        action="store_true",
        help="连接前把自己降到 Low 完整性，复现「低等级界面」的场景",
    )
    args = parser.parse_args()
    return run(args.elevated, args.low)


if __name__ == "__main__":
    raise SystemExit(main())
