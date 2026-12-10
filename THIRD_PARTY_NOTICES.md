# 第三方组件与许可证

Endcap 本身以 **GPL-3.0-or-later** 发布，全文见 [LICENSE](LICENSE)。
发行包（`Endcap.exe` + `_internal/`）里还带着下列第三方组件，它们各自的许可证继续适用。

| 组件 | 版本 | 许可证 | 在发行包里的位置 |
| --- | --- | --- | --- |
| PySide6（Qt for Python） | 6.8.x | LGPL-3.0（另可选 GPL-3.0 / 商业授权） | `_internal/PySide6/` |
| Qt 6（Core / Gui / Widgets / Svg 等） | 6.8.x | LGPL-3.0（另可选 GPL-3.0 / 商业授权） | `_internal/PySide6/Qt6*.dll` |
| shiboken6 | 6.8.x | LGPL-3.0 | `_internal/shiboken6/` |
| CPython | 3.12 / 3.13 | PSF-2.0 | `_internal/python3*.dll` |
| PyInstaller（bootloader） | 6.x | GPL-2.0-or-later，附「可打包任意程序」例外 | `Endcap.exe` |
| Pillow | 13.x | MIT-CMU | 只在构建时用于生成图标，**不随发行包分发** |

## Qt / PySide6 的 LGPLv3 义务

发行包里的 Qt 是**未修改的、动态链接的 DLL**，位于 `_internal/PySide6/`。
LGPL-3.0 允许闭源或其它许可证的程序动态链接它，前提是用户仍能替换这份库：

- **替换方式**：关掉 Endcap，用你自己编译的、ABI 兼容的 Qt 6 / PySide6 动态库
  覆盖 `_internal/PySide6/` 下的同名文件（必要时连同 `_internal/shiboken6/`），
  再启动 Endcap 即可。Endcap 没有做完整性校验，不会阻止替换。
- **Qt 源码**：<https://code.qt.io/cgit/qt/>（各模块）；PySide6 源码：
  <https://code.qt.io/cgit/pyside/pyside-setup.git/>；发行版源码包：
  <https://download.qt.io/official_releases/QtForPython/>。
  与 6.8.3 对应的 tag 在以上仓库中均可取得。
- **许可证全文**：LGPL-3.0 <https://www.gnu.org/licenses/lgpl-3.0.txt>；
  GPL-3.0 <https://www.gnu.org/licenses/gpl-3.0.txt>。
- Qt 自身及其内嵌第三方代码的版权声明，见 Qt 源码树中的 `LICENSES/` 目录。

## 本项目的对应源码

GPL-3.0 要求在分发二进制时提供对应源码。Endcap 的完整源码在
<https://github.com/wioaa/endcap>；每个发行版对应的 commit 见 Releases 页面。

## 许可证变更说明

1.1.0C 及更早的发行版以 MIT 发布，**那些副本仍然只受 MIT 约束**；
GPL-3.0-or-later 从 1.1.0D 起适用。

本文件不是法律意见；有疑问请咨询律师。
