"""执行层打包入口。

提权后由界面用 ``ShellExecuteW("runas")`` 拉起，没有窗口、没有控制台，
所有输出进 ``%LOCALAPPDATA%\EndingDisk\helper.log``。
"""

from __future__ import annotations

import sys

from endingdisk.daemon.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
