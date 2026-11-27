"""GUI 打包入口。

同一个入口兼顾两件事：

* 正常启动 —— 开界面；
* 带 ``--helper`` 启动 —— 这一份 exe 当执行层用（提权后的无界面进程）。

有独立的 ``EndingDisk-helper.exe`` 时走那个；没有时靠 ``--helper`` 兜底，
所以包里少一个文件也不会变成"点了没反应"。
"""

from __future__ import annotations

import sys

if __name__ == "__main__":
    argv = sys.argv[1:]
    if argv and argv[0] == "--helper":
        from endingdisk.daemon.__main__ import main as helper_main

        raise SystemExit(helper_main(argv[1:]))
    from endingdisk.cli import main

    raise SystemExit(main(["gui"]))
