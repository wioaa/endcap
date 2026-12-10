#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 wioaa. 完整条款见 LICENSE。

"""封包：图标 → 版本资源 → **一个** exe → zip → 校验和。

产物：

    dist/Endcap/Endcap.exe          双击 = 图形界面；``--helper`` = 执行层；子命令 = 命令行
    dist/Endcap/LICENSE             整体许可证（GPL-3.0-or-later）
    dist/Endcap/THIRD_PARTY_NOTICES.md   Qt/PySide6 等第三方声明
    dist/Endcap-<ver>-win64.zip     解包即用
    dist/SHA256SUMS.txt

只出一个 exe 是硬约束：PyInstaller onedir 的 exe 必须和 ``_internal`` 同级，
挪进子目录就报 "Failed to start embedded python interpreter!"；多放几个 exe
则会让用户点错（按名称排序 ``-cli``/``-helper`` 都排在前面，双击表现为没反应）。

脚本**自己验证产物**：版本号对不对、CLI 能不能起来、合成卷自检过不过。
源码树里测试全绿不代表 exe 能起来（PyInstaller 漏模块是常见事故）。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from endcap import APP_NAME, VERSION_TUPLE, __version__  # noqa: E402

DIST = Path(os.environ.get("ENDCAP_DIST") or ROOT / "dist")
BUILD = Path(os.environ.get("ENDCAP_BUILD") or ROOT / "build")
ICON = ROOT / "packaging" / "endcap.ico"
VERSION_FILE = BUILD / "version_info.txt"
NOTICES = (ROOT / "LICENSE", ROOT / "THIRD_PARTY_NOTICES.md")


def running_images() -> list[str]:
    """当前在跑的、属于本程序的进程名。

    用 ``tasklist`` 而不是 psutil：零依赖，输出里的映像名是 ASCII，不受
    控制台代码页影响（中文表头是 GBK，但我们只匹配 exe 名）。
    """
    names = (f"{APP_NAME}.exe", f"{APP_NAME}-helper.exe", f"{APP_NAME}-cli.exe")
    try:
        out = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            timeout=30,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    lowered = out.lower()
    return [name for name in names if name.lower().encode() in lowered]


def ensure_not_running() -> None:
    """构建前确认没有残余进程。

    这不是洁癖：Windows 会锁住运行中 exe 的映像和 ``_internal`` 里的 DLL，
    覆盖时 ``rmtree`` 删到一半失败，留下一个**残缺的产物目录**。用户双击
    那个 exe 会看到 "Failed to start embedded python interpreter!" ——
    看起来像程序坏了，其实是打包留下的半成品。

    helper 尤其容易残留：提权进程如果一直没人连，旧版本会挂满 30 分钟。
    现在执行层就是同一个 exe 的 ``--helper`` 模式，所以这里也认这个通用名字。
    """
    busy = running_images()
    if not busy:
        return
    raise SystemExit(
        "检测到程序还在运行："
        + "、".join(busy)
        + "\n它们锁住了 exe 与 _internal 里的 DLL，继续打包只会留下残缺目录。\n"
        "请先关掉程序；如果界面已经不在，用管理员 PowerShell 清理残余执行层：\n"
        "  Get-Process Endcap -ErrorAction SilentlyContinue |\n"
        "    Where-Object { $_.CommandLine -like '*--helper*' } | Stop-Process -Force"
    )


def ensure_icon() -> None:
    if ICON.exists():
        return
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        print("缺少 Pillow，无法生成图标：pip install pillow")
        raise SystemExit(1)
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((8, 8, size - 8, size - 8), radius=56, fill=(76, 141, 255, 255))
    font = None
    for name in ("segoeuib.ttf", "arialbd.ttf", "msyhbd.ttc"):
        candidate = Path("C:/Windows/Fonts") / name
        if candidate.exists():
            font = ImageFont.truetype(str(candidate), 128)
            break
    text = "ED"
    if font is None:
        draw.text((48, 70), text, fill=(7, 16, 31, 255))
    else:
        box = draw.textbbox((0, 0), text, font=font)
        draw.text(
            ((size - (box[2] - box[0])) / 2 - box[0], (size - (box[3] - box[1])) / 2 - box[1] - 8),
            text,
            font=font,
            fill=(7, 16, 31, 255),
        )
    ICON.parent.mkdir(parents=True, exist_ok=True)
    img.save(ICON, sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])


def write_version_file() -> None:
    major, minor, patch = VERSION_TUPLE
    BUILD.mkdir(exist_ok=True)
    VERSION_FILE.write_text(
        f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers=({major}, {minor}, {patch}, 0),
                    prodvers=({major}, {minor}, {patch}, 0),
                    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0,
                    date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('080404B0', [
        StringStruct('FileDescription', 'Endcap - 把大文件钉到卷尾'),
        StringStruct('FileVersion', '{__version__}'),
        StringStruct('InternalName', 'Endcap'),
        StringStruct('OriginalFilename', 'Endcap.exe'),
        StringStruct('ProductName', 'Endcap'),
        StringStruct('ProductVersion', '{__version__}')])]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
""",
        encoding="utf-8",
    )


def copy_notices(gui_dir: Path) -> None:
    """把许可证与第三方声明放进发行包根目录。

    GPL-3.0 的分发义务、Qt/PySide6 的 LGPL-3.0 通知义务都落在这两个文件上，
    缺了就不算一个可再分发的包。放在 exe 同级，解包第一眼就能看到。
    """
    for src in NOTICES:
        if not src.is_file():
            raise SystemExit(f"缺少 {src.name}：发行包必须附带许可证与第三方声明")
        dst = gui_dir / src.name
        shutil.copyfile(src, dst)
        if dst.stat().st_size != src.stat().st_size:
            raise SystemExit(f"{src.name} 复制不完整")
    print(f"· 许可证与第三方声明：{'、'.join(src.name for src in NOTICES)}")


def run(cmd: list[str]) -> None:
    print("·", " ".join(cmd))
    result = subprocess.run(cmd, cwd=str(ROOT))
    if result.returncode != 0:
        raise SystemExit(f"命令失败：{cmd[0]}")


def build() -> Path:
    # 第一件事：确认没在跑。晚一步就可能删到一半被锁文件挡住。
    ensure_not_running()
    if shutil.which("pyinstaller") is None and subprocess.run(
        [sys.executable, "-m", "PyInstaller", "--version"], capture_output=True
    ).returncode != 0:
        print("缺少 PyInstaller：pip install pyinstaller")
        raise SystemExit(1)

    ensure_icon()
    write_version_file()
    DIST.mkdir(exist_ok=True)
    common = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
        "--paths", str(ROOT / "src"),
        "--distpath", str(DIST), "--workpath", str(BUILD),
    ]
    # 只打一个 exe：界面、执行层（--helper）、命令行都走它。
    # 平铺三个 exe 时用户会点到 cli/helper（按名排序都在前面，"双击没反应"）；
    # 而把 helper 挪进子目录又会找不到同级的 _internal。一个 exe 两头都躲开。
    run(common + [
        "--windowed", "--name", APP_NAME, "--icon", str(ICON),
        "--version-file", str(VERSION_FILE), str(ROOT / "packaging" / "gui_entry.py"),
    ])

    gui_dir = DIST / APP_NAME
    verify(gui_dir)
    copy_notices(gui_dir)

    zip_path = DIST / f"{APP_NAME}-{__version__}-win64.zip"
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(gui_dir.rglob("*")):
            if not path.is_file():
                continue
            # 运行期日志会落在 exe 同目录（%LOCALAPPDATA% 不可写时的回退位置），
            # 别把开发机的日志打进发行包。
            if path.suffix == ".log":
                continue
            zf.write(path, path.relative_to(DIST))

    sums = DIST / "SHA256SUMS.txt"
    lines = []
    for path in (gui_dir / f"{APP_NAME}.exe", zip_path):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        lines.append(f"{digest}  {path.relative_to(DIST).as_posix()}")
    sums.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n完成：{zip_path}")
    return zip_path


def verify(gui_dir: Path) -> None:
    exe = gui_dir / f"{APP_NAME}.exe"
    if not exe.exists():
        raise SystemExit(f"产物里没有 exe：{exe}")
    # 根目录只该有一个 exe。多出来的会排在它前面，用户很容易点错。
    strays = [p.name for p in gui_dir.glob("*.exe") if p.name != exe.name]
    if strays:
        raise SystemExit(f"根目录不该有其它 exe（会让人点错）：{', '.join(strays)}")

    # 三种模式都要自检：界面 / 执行层 / 命令行共用同一个 exe。
    for args, expect in (
        (["--version"], __version__),
        (["selftest"], "[PASS]"),
        (["--helper", "--version"], "helper"),
    ):
        proc = subprocess.run([str(exe), *args], capture_output=True, text=True, timeout=120)
        blob = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode != 0 or expect not in blob:
            raise SystemExit(
                f"产物自检失败：{args} → 退出码 {proc.returncode}\n{blob[-800:]}"
            )
        print(f"✓ {' '.join(args)}")

    # 单文件 exe 3~20MB 是正常的；明显偏小说明打包内容不对
    if exe.stat().st_size < 1024 * 1024:
        raise SystemExit(f"GUI exe 太小（{exe.stat().st_size} 字节），打包不完整")

    # 目录被上一次失败的 rmtree 删残过：exe 还在、_internal 少一半，双击报
    # "Failed to start embedded python interpreter!"，看着像程序坏了。
    # 这种情况 exe 大小和 CLI 自检都查不出来，只能查目录本身。
    internal = gui_dir / "_internal"
    if not (internal / "base_library.zip").exists():
        raise SystemExit(f"产物残缺：{internal} 里没有 base_library.zip")
    entries = len(list(internal.iterdir()))
    if entries < 40:
        raise SystemExit(f"产物残缺：{internal} 只有 {entries} 个条目")
    print(f"✓ _internal：{entries} 个条目")


if __name__ == "__main__":
    build()
