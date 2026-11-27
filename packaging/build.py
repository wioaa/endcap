#!/usr/bin/env python3
"""封包：图标 → 版本资源 → 两个 exe → zip → 校验和。

产物：

    dist/EndingDisk/EndingDisk.exe        图形界面（普通权限）
    dist/EndingDisk/EndingDisk-helper.exe 执行层（提权后无界面）
    dist/EndingDisk/EndingDisk-cli.exe    命令行
    dist/EndingDisk-<ver>-win64.zip       解包即用
    dist/SHA256SUMS.txt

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

from endingdisk import APP_NAME, VERSION_TUPLE, __version__  # noqa: E402

DIST = Path(os.environ.get("ENDINGDISK_DIST") or ROOT / "dist")
BUILD = Path(os.environ.get("ENDINGDISK_BUILD") or ROOT / "build")
ICON = ROOT / "packaging" / "endingdisk.ico"
VERSION_FILE = BUILD / "version_info.txt"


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
        StringStruct('FileDescription', 'EndingDisk - 把大文件钉到卷尾'),
        StringStruct('FileVersion', '{__version__}'),
        StringStruct('InternalName', 'EndingDisk'),
        StringStruct('OriginalFilename', 'EndingDisk.exe'),
        StringStruct('ProductName', 'EndingDisk'),
        StringStruct('ProductVersion', '{__version__}')])]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
""",
        encoding="utf-8",
    )


def run(cmd: list[str]) -> None:
    print("·", " ".join(cmd))
    result = subprocess.run(cmd, cwd=str(ROOT))
    if result.returncode != 0:
        raise SystemExit(f"命令失败：{cmd[0]}")


def build() -> Path:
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
    run(common + [
        "--windowed", "--name", APP_NAME, "--icon", str(ICON),
        "--version-file", str(VERSION_FILE), str(ROOT / "packaging" / "gui_entry.py"),
    ])
    run(common + [
        # 执行层不能带控制台：提权启动时弹一个黑框会盖住界面。
        "--windowed", "--name", f"{APP_NAME}-helper", "--icon", str(ICON),
        "--version-file", str(VERSION_FILE), str(ROOT / "packaging" / "helper_entry.py"),
    ])
    run(common + [
        "--console", "--name", f"{APP_NAME}-cli", "--icon", str(ICON),
        "--version-file", str(VERSION_FILE), str(ROOT / "packaging" / "cli_entry.py"),
    ])

    gui_dir = DIST / APP_NAME
    for name in (f"{APP_NAME}-cli", f"{APP_NAME}-helper"):
        src = DIST / name / f"{name}.exe"
        if src.exists():
            shutil.copy2(src, gui_dir / src.name)
            shutil.rmtree(DIST / name, ignore_errors=True)

    verify(gui_dir)

    zip_path = DIST / f"{APP_NAME}-{__version__}-win64.zip"
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(gui_dir.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(DIST))

    sums = DIST / "SHA256SUMS.txt"
    lines = []
    for path in (
        gui_dir / f"{APP_NAME}.exe",
        gui_dir / f"{APP_NAME}-helper.exe",
        gui_dir / f"{APP_NAME}-cli.exe",
        zip_path,
    ):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        lines.append(f"{digest}  {path.relative_to(DIST).as_posix()}")
    sums.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\n完成：{zip_path}")
    return zip_path


def verify(gui_dir: Path) -> None:
    cli = gui_dir / f"{APP_NAME}-cli.exe"
    if not cli.exists():
        raise SystemExit("产物里没有 CLI exe")
    helper = gui_dir / f"{APP_NAME}-helper.exe"
    if not helper.exists():
        raise SystemExit("产物里没有执行层 exe")
    probe = subprocess.run([str(helper), "--version"], capture_output=True, text=True, timeout=120)
    if probe.returncode != 0 or "helper" not in (probe.stdout or ""):
        raise SystemExit(f"执行层 exe 自检失败：{probe.returncode} {(probe.stdout or '')[-300:]}")
    print("✓ helper --version")
    for args, expect in ((["--version"], __version__), (["selftest"], "[PASS]")):
        proc = subprocess.run([str(cli), *args], capture_output=True, text=True, timeout=180)
        blob = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode != 0 or expect not in blob:
            raise SystemExit(
                f"产物自检失败：{args} → 退出码 {proc.returncode}\n{blob[-800:]}"
            )
        print(f"✓ {args[0]}：{expect}")
    # 单文件 exe 3~20MB 是正常的；明显偏小说明打包内容不对
    exe = gui_dir / f"{APP_NAME}.exe"
    if exe.stat().st_size < 1024 * 1024:
        raise SystemExit(f"GUI exe 太小（{exe.stat().st_size} 字节），打包不完整")


if __name__ == "__main__":
    build()
