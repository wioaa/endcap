"""用**打包后的** helper exe 验证协议链路（不提权，所以只验到"读位图被拒"）。

这一步是为了确认 PyInstaller 产物里 daemon 是完整的：漏一个模块时，
源码能跑、exe 起不来是最常见的事故。
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from endingdisk.daemon.client import HelperClient, HelperError, new_pipe_name  # noqa: E402

DIST = Path(os.environ.get("ENDINGDISK_DIST") or ROOT / "dist")
_GUI = DIST / "EndingDisk"
# 只有一个 exe：执行层由它自己以 --helper 模式启动。
HELPER = _GUI / "EndingDisk.exe"


def main() -> int:
    if not HELPER.exists():
        print(f"[FAIL] 找不到 {HELPER}")
        return 1
    pipe = new_pipe_name()
    token = "b" * 32
    proc = subprocess.Popen(
        [str(HELPER), "--helper", "--pipe", pipe, "--token", token,
         "--parent", str(os.getpid()), "--idle-exit", "0",
         "--log", str(DIST / "helper-selftest.log")],
    )
    client = HelperClient(pipe, token)
    try:
        print("[..] 连接打包后的 helper…")
        info = client.connect()
        print(f"[PASS] 握手：v{info['version']} elevated={info['elevated']} pid={info['pid']}")
        volumes = client.request("volumes")["volumes"]
        print(f"[PASS] volumes：{len(volumes)} 块（{', '.join(v['mount_point'] for v in volumes[:6])}…）")
        target = volumes[0]["mount_point"] if volumes else "C:\\"
        try:
            client.request("scan", mount=target)
        except HelperError as exc:
            if exc.needs_admin or exc.code == "bitmap_failed":
                print(f"[PASS] 未提权时读位图被拒（符合预期）：{exc.message[:60]}…")
            else:
                print(f"[FAIL] 意外错误：{exc.code} {exc.message}")
                return 1
        else:
            print("[FAIL] 未提权居然读到了位图？")
            return 1
        client.request("quit")
        proc.wait(timeout=10)
        print("[PASS] quit 后 helper 已退出")
        return 0
    finally:
        client.close(say_bye=False)
        if proc.poll() is None:
            proc.kill()
        time.sleep(0.2)


if __name__ == "__main__":
    raise SystemExit(main())
