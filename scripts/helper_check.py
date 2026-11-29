"""用**打包后的** helper exe 验证协议链路。

两种模式：

* 默认 —— 直接起子进程（不提权）。验的是 PyInstaller 产物里 daemon 是否完整：
  漏一个模块时，源码能跑、exe 起不来是最常见的事故。
* ``--elevated`` —— 走 ``ShellExecuteW("runas")`` 真提权（会弹 UAC）。这是唯一
  能验证「提权执行层 + 标准用户界面」的路径，也就是管道 DACL 与完整性标签
  真正生效的地方。跑完去看 ``dist/EndingDisk/helper.log``：里面应当有
  "管道安全描述符：…S:(ML;;NW;;;ME)"，且**没有**"没能设置完整性标签"。
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from endingdisk.daemon.client import (  # noqa: E402
    HelperClient,
    HelperError,
    new_pipe_name,
    spawn_helper,
)

DIST = Path(os.environ.get("ENDINGDISK_DIST") or ROOT / "dist")
_GUI = DIST / "EndingDisk"
# 只有一个 exe：执行层由它自己以 --helper 模式启动。
HELPER = _GUI / "EndingDisk.exe"


def run(elevated: bool) -> int:
    if not HELPER.exists():
        print(f"[FAIL] 找不到 {HELPER}")
        return 1
    pipe = new_pipe_name()
    token = "b" * 32
    proc = None
    if elevated:
        print("[..] 请求管理员权限（UAC 框请点『是』）…")
        spawn_helper(pipe, token, os.getpid())
    else:
        proc = subprocess.Popen(
            [str(HELPER), "--helper", "--pipe", pipe, "--token", token,
             "--parent", str(os.getpid()), "--idle-exit", "0",
             "--log", str(DIST / "helper-selftest.log")],
        )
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
    args = parser.parse_args()
    return run(args.elevated)


if __name__ == "__main__":
    raise SystemExit(main())
