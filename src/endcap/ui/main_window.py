"""主窗口：一块盘、一个文件、一张地图、一个按钮。

布局是照着碎片整理软件来的，因为那套布局解决的问题和这里一样：用户要
**先看见现状**，才愿意相信"整理"这件事有意义。所以从上到下是：

1. 盘符条 —— 这台机器有几块盘、哪块快满了；
2. 簇地图 —— 整盘占用 + 目标文件在哪；可切到"文件区"放大看碎片；
3. 前后对比 —— 现在 137 段 vs 之后 1 段；
4. 策略 —— 五个档位，每个直接写结果；
5. 底栏 —— 进度 + 唯一的主按钮。

线程模型：所有需要执行层的调用都走 :class:`CallWorker`；界面线程只负责
渲染与状态机。按钮可用性只在 :meth:`_refresh_primary` 里改。
"""

from __future__ import annotations

import os
import secrets
import threading

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QDialog,
    QButtonGroup,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, __version__
from ..contract.models import Extent, FileInfo, FileRun, FindRules, Tier, VolumeInfo
from ..contract.wire import (
    AnalysisView,
    unpack_analysis,
    unpack_candidate,
    unpack_file,
    unpack_volume,
)
from ..core.finder import PRESETS
from ..core.volumes import enumerate_volumes
from ..core.win32 import is_admin
from ..daemon.client import HelperClient, HelperError, new_pipe_name, spawn_helper
from .format import fmt_bytes, fmt_duration, fmt_percent
from .settings import load as load_settings, save as save_settings
from .theme import DARK, Palette, mono_font, ui_font
from .widgets.action_bar import ActionBar
from .widgets.cards import Pill
from .widgets.disk_map import DiskMap
from .widgets.drive_strip import DriveStrip
from .widgets.file_slot import FileSlot
from .widgets.finder_dialog import FinderDialog
from .widgets.plan_preview import PlanPreview
from .widgets.tier_choice import TierChoice
from .session import DemoSession, LocalSession, RemoteSession
from .workers import CallWorker

__all__ = ["MainWindow"]

#: 文件跨度小于整盘的这么多比例时，地图自动切到"文件区"。
#: 不切的话，7 TiB 盘上一个 180 GiB 文件的 137 段会被压成几个格子。
ZOOM_BELOW = 0.5


class MainWindow(QMainWindow):
    def __init__(
        self, *, demo: bool = False, palette: Palette = DARK, demo_delay: float = 0.12
    ) -> None:
        super().__init__()
        self._p = palette
        self._demo = demo
        self._demo_delay = demo_delay
        self._settings = load_settings()

        # 演示模式不需要任何权限，直接建会话：开机就是"已就绪"。
        self._session = DemoSession(delay_s=demo_delay) if demo else None
        self._session_lock = threading.Lock()
        self._worker: CallWorker | None = None
        self._queued: tuple[str, dict, object] | None = None
        self._busy = False
        self._running = False
        #: 演示脚本会把它设为 True：截图/无头验收没人点确认框。
        self._auto_confirm = False

        self._volumes: list[VolumeInfo] = []
        self._volume: VolumeInfo | None = None
        self._whole: tuple[VolumeInfo, tuple[int, ...]] | None = None
        self._file: FileInfo | None = None
        self._view: AnalysisView | None = None
        self._requested = Tier.AUTO
        self._mode = "whole"

        #: 自动找选完候选之后，探测完立刻开分析（省掉一次点击）。
        self._auto_analyze = False
        self._file_extents: tuple[Extent, ...] = ()
        self._plan_extents: tuple[Extent, ...] = ()
        self._freed_extents: tuple[Extent, ...] = ()

        self.setWindowTitle(f"{APP_NAME} {__version__} · 单文件卷尾归位")
        size = self._settings.get("geometry") or [1380, 900]
        self.resize(int(size[0]), int(size[1]))
        self.setMinimumSize(1120, 760)
        self._build_ui()
        self._refresh_exec_state()
        self._wire_shortcuts()
        QTimer.singleShot(30, self._load_volumes)

    # ------------------------------------------------------------------
    # 装配
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._header())

        body = QVBoxLayout()
        body.setContentsMargins(22, 14, 22, 0)
        body.setSpacing(12)
        body.addWidget(self._drive_row())
        body.addWidget(self._map_card(), 1)
        body.addWidget(self._bottom_block())
        outer.addLayout(body, 1)

        bar_wrap = QWidget()
        bar_wrap.setObjectName("BottomBar")
        bar_wrap.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        bar_wrap.setStyleSheet(
            f"#BottomBar {{ background: {self._p.panel};"
            f" border-top: 1px solid {self._p.border}; }}"
        )
        bar_layout = QHBoxLayout(bar_wrap)
        bar_layout.setContentsMargins(22, 0, 22, 10)
        self.action_bar = ActionBar(self._p)
        bar_layout.addWidget(self.action_bar)
        outer.addWidget(bar_wrap)

    def _header(self) -> QWidget:
        header = QWidget()
        header.setFixedHeight(58)
        layout = QHBoxLayout(header)
        layout.setContentsMargins(22, 10, 22, 4)
        layout.setSpacing(10)

        logo = QLabel("ED")
        logo.setFixedSize(32, 32)
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo.setFont(mono_font(11.0))
        logo.setStyleSheet(
            f"background: {self._p.accent}; color: #07101F; border-radius: 8px; font-weight: 800;"
        )
        layout.addWidget(logo)

        name = QLabel(APP_NAME)
        name.setFont(ui_font(13.5, 700))
        layout.addWidget(name)
        layout.addWidget(Pill(__version__, self._p.text_faint))
        if self._demo:
            layout.addWidget(Pill("演示 · 不写磁盘", self._p.warn))
        layout.addStretch(1)


        self.exec_pill = Pill("执行层：未连接", self._p.text_faint)
        layout.addWidget(self.exec_pill)

        help_btn = QPushButton("说明")
        help_btn.setObjectName("Ghost")
        help_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        help_btn.clicked.connect(self._show_help)
        layout.addWidget(help_btn)
        return header

    def _drive_row(self) -> QWidget:
        wrap = QWidget()
        layout = QHBoxLayout(wrap)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.drives = DriveStrip(self._p)
        layout.addWidget(self.drives, 1)
        return wrap

    def _map_card(self) -> QWidget:
        card = QWidget()
        card.setObjectName("MapCard")
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        card.setStyleSheet(
            f"#MapCard {{ background: {self._p.panel};"
            f" border: 1px solid {self._p.border}; border-radius: 12px; }}"
        )
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 10)
        layout.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(10)
        self.map_title = QLabel("还没有扫描磁盘")
        self.map_title.setFont(ui_font(10.5, 600))
        head.addWidget(self.map_title)
        self.map_stats = QLabel("")
        self.map_stats.setObjectName("Hint")
        head.addWidget(self.map_stats)
        head.addStretch(1)

        self.mode_group = QButtonGroup(card)
        self.mode_group.setExclusive(True)
        self.whole_btn = QPushButton("整盘")
        self.region_btn = QPushButton("文件区")
        for index, button in enumerate((self.whole_btn, self.region_btn)):
            button.setCheckable(True)
            button.setObjectName("Seg")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFixedHeight(24)
            button.setMinimumWidth(62)
            self.mode_group.addButton(button, index)
            head.addWidget(button)
        self.whole_btn.setChecked(True)
        layout.addLayout(head)

        self.map = DiskMap(self._p)
        layout.addWidget(self.map, 1)
        self.preview = PlanPreview(self._p)
        layout.addWidget(self.preview)
        return card

    def _bottom_block(self) -> QWidget:
        wrap = QWidget()
        layout = QVBoxLayout(wrap)
        layout.setContentsMargins(0, 0, 0, 6)
        layout.setSpacing(8)

        self.file_slot = FileSlot(self._p)
        self.file_slot.set_demo(self._demo)
        layout.addWidget(self.file_slot)

        tier_row = QHBoxLayout()
        tier_row.setSpacing(10)
        label = QLabel("策略")
        label.setObjectName("Hint")
        label.setFixedWidth(30)
        tier_row.addWidget(label)
        self.tiers = TierChoice(self._p)
        tier_row.addWidget(self.tiers, 1)
        layout.addLayout(tier_row)
        return wrap

    def _wire_shortcuts(self) -> None:
        self.drives.picked.connect(self._on_drive_picked)
        self.file_slot.dropped.connect(self._on_file_dropped)
        self.file_slot.findRequested.connect(self._open_finder)
        self.file_slot.cleared.connect(self._on_file_cleared)
        self.tiers.picked.connect(self._on_tier_picked)
        self.action_bar.primaryClicked.connect(self._on_primary)
        self.action_bar.stopClicked.connect(self._on_stop)
        self.whole_btn.clicked.connect(lambda: self._set_mode("whole"))
        self.region_btn.clicked.connect(lambda: self._set_mode("region"))

        for keys, slot in (
            (QKeySequence.StandardKey.Open, self._pick_file),
            (QKeySequence("F5"), self._on_primary),
            (QKeySequence("Ctrl+Return"), self._on_primary),
        ):
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.activated.connect(slot)

    # ------------------------------------------------------------------
    # 会话
    # ------------------------------------------------------------------

    def _ensure_session(self, notify=None):
        """拿到会话。必要的话在这里提权拉起执行层 —— 只在这个线程做。"""
        if self._session is not None:
            return self._session
        with self._session_lock:
            if self._session is not None:
                return self._session
            if self._demo:
                session = DemoSession()
            elif is_admin():
                session = LocalSession()
            else:
                if notify:
                    notify("正在请求管理员授权…")
                pipe = new_pipe_name()
                token = secrets.token_hex(16)
                spawn_helper(pipe, token, os.getpid())
                if notify:
                    notify("等待执行层就绪…")
                client = HelperClient(pipe, token)
                client.connect()
                session = RemoteSession(client)
            self._session = session
        return session

    def _start_call(self, op: str, payload: dict, *, on_done) -> None:
        if self._busy:
            # 排队而不是丢弃：分析完成会立刻请求"文件区"地图，那时候上一个
            # 线程还没走到 finished，直接丢就会永远停在整盘视图。
            self._queued = (op, payload, on_done)
            return
        self._busy = True
        self._refresh_primary()
        worker = CallWorker(self._ensure_session, op, payload, self)
        worker.event.connect(self._on_event)
        worker.notice.connect(lambda text: self.action_bar.set_status(text, tone="dim"))
        worker.done.connect(on_done)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(self._on_worker_finished)
        self._worker = worker
        worker.start()

    def _on_worker_finished(self) -> None:
        self._busy = False
        self._worker = None
        self._refresh_exec_state()
        self._refresh_primary()
        queued, self._queued = self._queued, None
        if queued is not None:
            self._start_call(queued[0], queued[1], on_done=queued[2])

    def _on_failed(self, message: str, code: str, needs_admin: bool) -> None:
        self._busy = False
        self._auto_analyze = False
        self._running = False
        #: 演示脚本会把它设为 True：截图/无头验收没人点确认框。
        self._auto_confirm = False
        self.action_bar.set_running(False)
        hint = ""
        if code == "elevation_denied":
            hint = "没有管理员权限就读不到卷位图，也就给不出落点。"
        elif code == "helper":
            hint = (
                "执行层已经起来了但界面连不上它。最常见的原因是 UAC 里用了"
                "另一个管理员账户；换成用当前账户授权再试一次。执行层日志"
                "（helper.log）里有它实际应用的管道权限。"
            )
        self.action_bar.set_status(message, tone="danger", detail=hint)
        if needs_admin or code in ("internal", "bitmap_failed", "helper"):
            QMessageBox.warning(self, "执行层没能完成", message)

    # ------------------------------------------------------------------
    # 盘与文件
    # ------------------------------------------------------------------

    def _load_volumes(self) -> None:
        volumes: list[VolumeInfo] = []
        if self._demo and self._session is not None:
            try:
                data = self._session.call("volumes", {}, lambda event: None)
                volumes = [unpack_volume(v) for v in data.get("volumes", ())]
            except Exception:  # pragma: no cover - 演示会话不该失败
                volumes = []
        else:
            try:
                volumes = enumerate_volumes()
            except Exception:  # pragma: no cover - 极端环境
                volumes = []
        self._volumes = volumes
        self.drives.set_volumes(volumes)
        default = self._settings.get("volume") or ""
        mounts = {v.mount_point for v in volumes}
        if self._demo:
            # 演示模式下"哪块盘有那个示例文件"是确定的，别让默认值乱选。
            default = self._demo_mount()
        if default not in mounts:
            # 没记住过的盘：优先挑一块**非系统盘**。把系统盘的文件钉到卷尾
            # 既有风险也没意义，用户拖进来的通常也不在系统盘上。
            default = next(
                (v.mount_point for v in volumes if not v.is_system),
                volumes[0].mount_point if volumes else "",
            )
        if default and default in mounts:
            self.drives.pick(default)
            self._on_drive_picked(default, announce=False)
        self._refresh_primary()

    def _on_drive_picked(self, mount_point: str, *, announce: bool = True) -> None:
        self._volume = None
        self._whole = None
        self._view = None
        self._file_extents = ()
        self._plan_extents = ()
        self._freed_extents = ()
        self.map.clear_overlays()
        self.map.set_whole(
            total_clusters=0,
            cluster_size=0,
            occupancy=(),
            hint="点「扫描磁盘」读取这块盘的簇占用",
        )
        self.preview.set_view(None)
        self.tiers.set_attempts({}, None, 0)
        if announce:
            self._scan_disk(mount_point)
        self._refresh_primary()

    # ------------------------------------------------------------------
    # 自动找候选
    # ------------------------------------------------------------------

    def _finder_rules(self) -> FindRules:
        """上次用的规则。存的是两个数，不存档位名 —— 微调过的值要能复原。"""
        base = PRESETS["normal"]
        try:
            min_gib = float(self._settings.get("find_min_gib") or base.min_size_bytes / 1024**3)
            tail = float(self._settings.get("find_tail_percent") or base.tail_percent)
            return FindRules(min_size_bytes=int(min_gib * 1024**3), tail_percent=tail)
        except (TypeError, ValueError):
            return base

    def _save_finder_rules(self, rules: FindRules) -> None:
        self._settings["find_min_gib"] = round(rules.min_size_bytes / 1024**3, 3)
        self._settings["find_tail_percent"] = rules.tail_percent
        save_settings(self._settings)

    def _open_finder(self) -> None:
        if self._demo:
            self._on_file_dropped(self._demo_path())
            return
        mount = self.drives.current()
        if not mount:
            self.action_bar.set_status("先在上面选一块盘", tone="warn")
            return
        volume = self._volume
        if volume is not None and volume.mount_point != mount:
            volume = None
        dialog = FinderDialog(self._p, volume, self._finder_rules(), self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        rules = dialog.rules()
        self._save_finder_rules(rules)
        self.action_bar.set_status(
            "正在整盘找候选文件…",
            tone="dim",
            detail="先按大小筛，再对通过的文件查簇映射",
        )
        self._start_call(
            "find",
            {
                "mount": mount,
                "min_size_bytes": rules.min_size_bytes,
                "tail_percent": rules.tail_percent,
            },
            on_done=self._on_found,
        )

    def _on_found(self, op: str, data: dict) -> None:
        candidates = [unpack_candidate(raw) for raw in data.get("candidates", ())]
        if not candidates:
            note = str(data.get("note") or "")
            self.action_bar.set_status(
                "按当前规则没找到候选",
                tone="warn",
                detail=note or "试试调小「最小文件大小」，或调大「距卷尾比例」",
            )
            if not self._auto_confirm:
                QMessageBox.information(
                    self,
                    "没有候选文件",
                    "按当前规则没找到合适的文件。\n\n"
                    "· 调小「最小文件大小」，或调大「距卷尾比例」再试\n"
                    "· 也可以直接点「浏览…」手动选一个文件",
                )
            return

        best = candidates[0]
        volume = unpack_volume(data["volume"])
        detail = (
            f"{fmt_bytes(best.size_bytes)} · {best.runs} 段 · "
            f"距卷尾 {fmt_bytes(best.distance_bytes(volume.cluster_size))} · "
            f"共 {len(candidates)} 个候选 / 扫了 {int(data.get('files_seen') or 0):,} 个文件"
        )
        if not data.get("complete", True):
            detail += f"（{data.get('note') or '扫描不完整'}）"
        self.action_bar.set_status(
            f"自动选中：{os.path.basename(best.path)}", tone="text", detail=detail
        )
        if self._file is not None and self._file.path == best.path:
            self._analyze()
            return
        self._auto_analyze = True
        self._on_file_dropped(best.path)

    def _pick_file(self) -> None:
        if self._demo:
            self._on_file_dropped(self._demo_path())
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择要搬到卷尾的文件", "")
        if path:
            self._on_file_dropped(path)

    def _demo_scene(self):
        if isinstance(self._session, DemoSession):
            return self._session.scene
        from ..core.demo import build_demo_scene

        return build_demo_scene()

    def _demo_path(self) -> str:
        return self._demo_scene().file.path

    def _demo_mount(self) -> str:
        return self._demo_scene().volume.mount_point

    def _on_scanned_volume(self, mount_point: str) -> bool:
        return self._volume is not None and self._volume.mount_point == mount_point

    def _on_file_dropped(self, path: str) -> None:
        if self._file is not None and self._file.path == path:
            return
        self.file_slot.set_file(None)
        self._view = None
        self._plan_extents = ()
        self.preview.set_view(None)
        self.map.set_plan(())
        self._start_call("probe", {"path": path}, on_done=self._on_probed)

    def _on_probed(self, op: str, data: dict) -> None:
        file = unpack_file(data["file"])
        volume = unpack_volume(data["volume"])
        self._file = file
        self.file_slot.set_file(file)
        self._file_extents = tuple(r.extent for r in file.runs)
        if self._on_scanned_volume(volume.mount_point):
            self.map.set_file(self._file_extents)
        else:
            # LCN 是卷内编号：换一块盘就是另一套坐标，叠上去只会画错位置。
            self.map.set_file(())
        if self._volume is None:
            # 还没扫盘：至少把容量信息补上，地图保持空态。
            self.map_title.setText(
                f"{volume.letter} {volume.label or ''} · 待扫描".strip()
            )
        self.action_bar.set_status(
            f"已读取布局：{file.run_count} 段，碎片率 {fmt_percent(file.frag_ratio, digits=0)}",
            tone="text",
            detail="点「分析」计算落点（需要管理员权限读取卷位图）",
        )
        self._refresh_primary()
        if self._auto_analyze:
            self._auto_analyze = False
            self._analyze()

    def _on_file_cleared(self) -> None:
        self._file = None
        self._view = None
        self._file_extents = ()
        self._plan_extents = ()
        self.map.clear_overlays()
        self.preview.set_view(None)
        self.tiers.set_attempts({}, None, 0)
        self.action_bar.set_status("已清除目标文件", tone="dim")
        self.action_bar.set_progress(None)
        self._refresh_primary()

    # ------------------------------------------------------------------
    # 扫描与分析
    # ------------------------------------------------------------------

    def _scan_disk(self, mount_point: str | None = None) -> None:
        mount = mount_point or self.drives.current()
        if not mount:
            return
        self.action_bar.set_status(f"正在扫描 {mount}…", tone="dim", detail="读取卷位图")
        self._start_call("scan", {"mount": mount}, on_done=self._on_scanned)

    def _on_scanned(self, op: str, data: dict) -> None:
        volume = unpack_volume(data["volume"])
        occupancy = tuple(int(v) for v in data.get("occupancy", ()))
        self._volume = volume
        self._whole = (volume, occupancy)
        self._mode = "whole"
        self.whole_btn.setChecked(True)
        self.map.set_whole(
            total_clusters=volume.total_clusters,
            cluster_size=volume.cluster_size,
            occupancy=occupancy,
            hint="",
        )
        if self._file is not None:
            self.map.set_file(self._file_extents)
        used = 1.0 - (volume.free_clusters / volume.total_clusters if volume.total_clusters else 0)
        self.map_title.setText(f"{volume.letter} {volume.label}".strip())
        self.map_stats.setText(
            f"{fmt_bytes(volume.total_bytes)} · {volume.filesystem} · "
            f"{fmt_bytes(volume.cluster_size)}/簇 · 已用 {fmt_percent(used, digits=0)} · "
            f"扫描 {data.get('elapsed_s', 0):.1f}s"
        )
        self.action_bar.set_status(
            f"{volume.letter} 扫描完成", tone="text",
            detail=f"空闲 {fmt_bytes(volume.free_bytes)}；从盘上选一个文件开始",
        )
        self._settings["volume"] = volume.mount_point
        save_settings(self._settings)
        self._refresh_primary()

    def _analyze(self) -> None:
        if self._file is None:
            self._pick_file()
            return
        if self._volume is None:
            self._scan_disk()
            return
        if self._volume.mount_point != self._file.mount_point:
            # 用户把文件拖进来时没有先选盘：切到文件所在的盘再分析。
            self.drives.pick(self._file.mount_point)
            self._scan_disk(self._file.mount_point)
            return
        payload = {
            "path": self._file.path,
            "tier": self._requested.value,
            "max_segments": int(self._settings.get("max_segments") or 4),
        }
        self.action_bar.set_status("正在分析…", tone="dim", detail="读位图 → 规划四个档位")
        self._start_call("analyze", payload, on_done=self._on_analyzed)

    def _on_analyzed(self, op: str, data: dict) -> None:
        view = unpack_analysis(data["analysis"])
        self._apply_view(view)
        self._auto_zoom(view)

    def _apply_view(self, view: AnalysisView) -> None:
        self._view = view
        self._file = view.file
        self._file_extents = tuple(r.extent for r in view.file.runs)
        self._plan_extents = view.plan.after_runs if view.plan else ()
        self.map.set_file(self._file_extents)
        self.map.set_plan(self._plan_extents if view.plan else ())
        self.map.set_blockers(view.blocker_extents)
        self.file_slot.set_file(view.file)
        self.tiers.set_attempts(
            view.attempts,
            view.requested_tier,
            view.volume.cluster_size,
            auto_choice=view.chosen_tier if view.requested_tier is Tier.AUTO else None,
        )
        self.preview.set_view(view)
        text, tone, detail = self._summary(view)
        self.action_bar.set_status(text, tone=tone, detail=detail)
        self._refresh_primary()

    def _summary(self, view: AnalysisView) -> tuple[str, str, str]:
        plan = view.plan
        if plan is None:
            attempt = view.attempts.get(view.chosen_tier)
            note = view.note or (attempt.reason if attempt is not None else "")
            return "没有可行方案", "danger", note
        if not plan.ops:
            return "已经单段贴尾，不需要搬", "ok", "文件本来就连续并在卷尾"
        where = "贴卷尾" if plan.distance_after == 0 else f"距尾 {fmt_bytes(plan.distance_after * view.volume.cluster_size)}"
        extra = ""
        if plan.blockers:
            extra = f"；先挪走 {len(plan.blockers)} 个挡路文件 {fmt_bytes(plan.blocker_bytes)}"
        tone = "text" if view.chosen_tier is not Tier.CLEAR else "warn"
        return (
            f"方案：{plan.segments_after} 段 · {where} · 搬 {fmt_bytes(plan.moved_bytes)}{extra}",
            tone,
            view.note,
        )

    def _auto_zoom(self, view: AnalysisView) -> None:
        volume = view.volume
        ratio = view.file.span_clusters / max(1, volume.total_clusters)
        if ratio < ZOOM_BELOW:
            self._set_mode("region")
        elif self._mode == "region":
            self._set_mode("whole")

    def _set_mode(self, mode: str) -> None:
        if mode == self._mode and (self.map.mode == mode):
            return
        if mode == "whole":
            self._mode = "whole"
            self.whole_btn.setChecked(True)
            if self._whole is not None:
                volume, occupancy = self._whole
                self.map.set_whole(
                    total_clusters=volume.total_clusters,
                    cluster_size=volume.cluster_size,
                    occupancy=occupancy,
                )
            return
        if self._file is None or self._volume is None:
            self._mode = "whole"
            self.whole_btn.setChecked(True)
            return
        span = self._file.span_clusters
        margin = max(1, int(span * 0.04))
        start = max(0, self._file.first_lcn - margin)
        length = min(self._volume.total_clusters - start, span + margin * 2)
        self._mode = "region"
        self.region_btn.setChecked(True)
        payload = {"start": start, "length": length, "buckets": 1024}
        self._start_call("map", payload, on_done=self._on_region)

    def _on_region(self, op: str, data: dict) -> None:
        self.map.set_region(
            start=int(data["start"]),
            length=int(data["length"]),
            occupancy=tuple(int(v) for v in data.get("occupancy", ())),
        )
        self.map.set_file(self._file_extents)
        if self._view is not None and self._view.plan is not None:
            self.map.set_plan(self._plan_extents)
        self._refresh_primary()

    def _on_tier_picked(self, tier: Tier) -> None:
        if self._busy or self._running:
            self.tiers.set_chosen(self._requested if self._requested is not Tier.AUTO else Tier.AUTO)
            return
        self._requested = tier
        self._settings["tier"] = tier.value
        if self._view is None:
            self.tiers.set_chosen(tier)
            return
        self._start_call("tier", {"tier": tier.value}, on_done=self._on_tier_result)

    def _on_tier_result(self, op: str, data: dict) -> None:
        view = unpack_analysis(data["analysis"])
        self._apply_view(view)

    # ------------------------------------------------------------------
    # 执行
    # ------------------------------------------------------------------

    def _on_primary(self) -> None:
        if self._busy or self._running:
            return
        if self._volume is None:
            self._scan_disk()
        elif self._file is None:
            self._pick_file()
        elif self._view is None:
            self._analyze()
        else:
            self._start_move()

    def _start_move(self) -> None:
        view = self._view
        if view is None or view.plan is None or not view.plan.ops:
            return
        plan = view.plan
        if plan.blockers and not self._auto_confirm:
            names = "\n".join(f"· {name}" for name in plan.blockers[:6])
            more = f"\n…还有 {len(plan.blockers) - 6} 个" if len(plan.blockers) > 6 else ""
            box = QMessageBox(self)
            box.setWindowTitle("清场档会搬动其它文件")
            box.setText(
                f"为了在卷尾腾出 {fmt_bytes(plan.target_span * view.volume.cluster_size)} 连续空间，"
                f"需要先把 {len(plan.blockers)} 个文件（共 {fmt_bytes(plan.blocker_bytes)}）挪到别处。"
            )
            box.setInformativeText(names + more)
            box.setIcon(QMessageBox.Icon.Warning)
            yes = box.addButton("继续整理", QMessageBox.ButtonRole.AcceptRole)
            box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() != yes:
                self.action_bar.set_status("已取消", tone="dim")
                return

        self._running = True
        self._freed_extents = ()
        self._plan_extents = plan.after_runs
        # 搬的时候看"整体"：绿块在卷尾，蓝色从原位置消失、在卷尾一格格长出来。
        # 文件区视图在这是反的 —— 落点通常不在视野里，只能看到蓝色变青色。
        self._set_mode("whole")
        self.map.set_file(self._file_extents)
        self.map.set_freed(())
        self.map.set_plan(plan.after_runs)
        self.action_bar.set_running(True)
        self.action_bar.set_progress(0.0)
        self.action_bar.set_accent(self._p.accent)
        self.action_bar.set_status("正在整理…", tone="text", detail="每搬完一段会更新地图")
        self._refresh_primary()
        self._start_call("apply", {}, on_done=self._on_applied)

    def _on_stop(self) -> None:
        if not self._running:
            return
        session = self._session
        if session is None:
            return
        try:
            session.call("cancel", {}, lambda event: None)
        except Exception as exc:  # pragma: no cover - 取消失败不阻塞界面
            self.action_bar.set_status(f"取消失败：{exc}", tone="warn")
            return
        self.action_bar.set_status("正在停止…", tone="warn", detail="当前这一段搬完就停")

    def _on_applied(self, op: str, data: dict) -> None:
        self._running = False
        self.action_bar.set_running(False)
        report = data.get("report") or {}
        ok = bool(report.get("ok"))
        view_volume = self._volume or (self._view.volume if self._view else None)
        runs = report.get("final_runs") or []
        self._plan_extents = ()
        self.map.set_plan(())
        self.map.set_freed(self._freed_extents)
        if runs:
            self._file_extents = tuple(Extent(int(lcn), int(count)) for _vcn, lcn, count in runs)
            self.map.set_file(self._file_extents)
            self._refresh_file_card()
        if ok:
            self._set_mode("whole")
            self.map.set_file(self._file_extents)
            self.action_bar.set_accent(self._p.ok)
            self.action_bar.set_progress(1.0)
            detail = f"{len(runs)} 段 · 用时 {fmt_duration(float(report.get('duration_s', 0)))}"
            self.action_bar.set_status("整理完成", tone="ok", detail=detail)
            self._view = None
            self.tiers.set_placeholder("已完成")
            # 对比条别清空：搬完的"现在"就是刚才的"之后"，这是最有力的验证。
            if self._file is not None and view_volume is not None:
                self.preview.set_view(
                    AnalysisView(
                        volume=view_volume,
                        file=self._file,
                        attempts={},
                        requested_tier=Tier.AUTO,
                        chosen_tier=Tier.AUTO,
                        plan=None,
                        occupancy=(),
                    )
                )
        else:
            self.action_bar.set_accent(self._p.danger)
            self.action_bar.set_status(
                report.get("label", "未完成"),
                tone="danger",
                detail=str(report.get("message", "")),
            )
            self.action_bar.set_progress(0.0)
            self._view = None
            QMessageBox.warning(
                self,
                "整理没有全部完成",
                f"{report.get('message', '')}\n\n已完成 {report.get('ops_done', 0)}/"
                f"{report.get('ops_total', 0)} 段。已完成的段保持有效。",
            )
        self._refresh_primary()

    # ------------------------------------------------------------------
    # 事件
    # ------------------------------------------------------------------

    def _on_event(self, event: dict) -> None:
        kind = event.get("event")
        if kind == "stage":
            self.action_bar.set_status(str(event.get("text", "")), tone="dim")
        elif kind == "scan":
            self.action_bar.set_status(
                "正在扫描卷上的文件…",
                tone="dim",
                detail=f"已看 {int(event.get('seen', 0)):,} 个文件",
            )
        elif kind == "progress":
            fraction = 0.0
            total = float(event.get("total_clusters") or 0)
            if total > 0:
                fraction = float(event.get("done_clusters") or 0) / total
            self.action_bar.set_progress(fraction)
            eta = float(event.get("eta_s") or 0)
            self.action_bar.set_status(
                f"正在搬簇 {fraction * 100:.0f}%",
                tone="text",
                detail=(
                    f"{float(event.get('rate_mib_s') or 0):.0f} MiB/s · "
                    f"剩余 {fmt_duration(eta)}"
                ),
            )
        elif kind == "op_start":
            index = int(event.get("index") or 0)
            total = int(event.get("total") or 0)
            role = "目标文件" if event.get("role") == "target" else "挡路文件"
            self.action_bar.set_status(f"第 {index}/{total} 段 · {role}", tone="text")
        elif kind == "op_done":
            self._on_op_done(event)

    def _on_op_done(self, event: dict) -> None:
        count = int(event.get("count") or 0)
        src = int(event.get("src_lcn") or 0)
        dst = int(event.get("dst_lcn") or 0)
        if count <= 0:
            return
        if event.get("role") == "target":
            self._file_extents = _replace(self._file_extents, src, count, dst)
            self._plan_extents = _subtract(self._plan_extents, dst, count)
            self.map.set_file(self._file_extents)
            self.map.set_plan(self._plan_extents)
        if src:
            self._freed_extents = tuple(sorted([*self._freed_extents, Extent(src, count)], key=lambda e: e.start))
            self.map.set_freed(self._freed_extents)

    def _refresh_file_card(self) -> None:
        """用最终布局刷新文件卡：搬完之后段数应当变成计划值。"""
        old = self._file
        if old is None:
            return
        runs = tuple(
            FileRun(vcn=index, lcn=extent.start, count=extent.length)
            for index, extent in enumerate(self._file_extents)
        )
        size = sum(r.count for r in runs) * max(1, old.cluster_size)
        rebuilt = FileInfo.build(
            path=old.path,
            mount_point=old.mount_point,
            device_path=old.device_path,
            size_bytes=max(size, old.size_bytes),
            cluster_size=old.cluster_size,
            runs=runs,
            attributes=old.attributes,
            mtime_ns=old.mtime_ns,
            has_sparse=old.has_sparse,
            volume_clusters=old.volume_clusters,
        )
        self._file = rebuilt
        self.file_slot.set_file(rebuilt)

    # ------------------------------------------------------------------
    # 状态
    # ------------------------------------------------------------------

    def _refresh_primary(self) -> None:
        bar = self.action_bar
        # 没有文件和盘就没有"文件区"可看：点了只会退回整盘，不如直接禁用。
        self.region_btn.setEnabled(self._file is not None and self._volume is not None)
        if self._running:
            bar.set_primary("正在整理…", enabled=False)
            bar.set_running(True)
            return
        if self._busy:
            bar.set_primary("处理中…", enabled=False)
            return
        bar.set_running(False)
        if self._volume is None:
            bar.set_primary("扫描磁盘", enabled=bool(self._volumes))
        elif self._file is None:
            bar.set_primary("选择文件…", enabled=True)
        elif self._view is None:
            bar.set_primary("分析", enabled=True)
        elif self._view.plan is None:
            bar.set_primary("没有可行方案", enabled=False)
        elif not self._view.plan.ops:
            bar.set_primary("无需搬迁", enabled=False)
        else:
            label = "开始整理" if self._view.chosen_tier is not Tier.CLEAR else "清场并整理"
            bar.set_primary(label, enabled=True)

    def _refresh_exec_state(self) -> None:
        session = self._session
        if session is None:
            text, color = "执行层：未连接", self._p.text_faint
        elif isinstance(session, DemoSession):
            text, color = "演示模式", self._p.warn
        elif isinstance(session, LocalSession):
            text, color = "本进程已提权", self._p.ok
        else:
            info = getattr(session, "info", {}) or {}
            if info.get("elevated"):
                text, color = "执行层：已连接 · 管理员", self._p.ok
            else:
                text, color = "执行层：已连接 · 未提权", self._p.warn
        self.exec_pill.setText(text)
        self.exec_pill.set_color(color)

    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # 演示脚本：截图与无头验收用，普通使用不会走到这里
    # ------------------------------------------------------------------

    def run_demo_script(self, *, move: bool = False, delay_ms: int = 200) -> None:
        self._auto_confirm = True
        steps = ["scan", "file", "analyze"] + (["move"] if move else [])
        cursor = {"index": 0}

        def tick() -> None:
            if self._busy:
                QTimer.singleShot(delay_ms, tick)
                return
            if cursor["index"] >= len(steps):
                return
            step = steps[cursor["index"]]
            cursor["index"] += 1
            if step == "scan":
                self._scan_disk()
            elif step == "file":
                self._on_file_dropped(self._demo_path())
            elif step == "analyze":
                self._analyze()
            elif step == "move":
                self._start_move()
            QTimer.singleShot(delay_ms, tick)

        QTimer.singleShot(delay_ms, tick)

    def _show_help(self) -> None:
        QMessageBox.information(
            self,
            f"{APP_NAME} {__version__}",
            "把一个大文件搬到卷尾，并尽量压成一段连续空间。\n\n"
            "· 界面进程不需要管理员；读取卷位图与搬簇由独立的执行层完成，"
            "第一次操作时会请求一次授权。\n"
            "· 只走 NTFS 的 FSCTL_MOVE_FILE：让文件系统自己搬簇并更新元数据，"
            "不裸写磁盘。\n"
            "· 分析阶段全程只读；清场档会搬动挡路文件，执行前会二次确认。\n"
            "· 稀疏文件、非 NTFS 卷直接拒绝。",
        )

    def closeEvent(self, event) -> None:  # noqa: N802
        try:
            geometry = [self.width(), self.height()]
            self._settings["geometry"] = geometry
            save_settings(self._settings)
        except Exception:  # pragma: no cover
            pass
        worker = self._worker
        if worker is not None and worker.isRunning():
            # 位图读取可能几十秒；直接销毁 QThread 会崩。
            if not worker.wait(4000):
                worker.terminate()
                worker.wait(1000)
        session = self._session
        if session is not None:
            try:
                session.close()
            except Exception:  # pragma: no cover
                pass
        super().closeEvent(event)


# ----------------------------------------------------------------------
# 区间运算：搬运过程中把"文件在哪"从源区搬到目标区
# ----------------------------------------------------------------------


def _subtract(extents: tuple[Extent, ...], start: int, length: int) -> tuple[Extent, ...]:
    """从区间集合里挖掉 ``[start, start+length)``。"""
    out: list[Extent] = []
    end = start + length
    for extent in extents:
        if extent.end <= start or extent.start >= end:
            out.append(extent)
            continue
        if extent.start < start:
            out.append(Extent(extent.start, start - extent.start))
        if extent.end > end:
            out.append(Extent(end, extent.end - end))
    return tuple(sorted(out, key=lambda e: e.start))


def _replace(extents: tuple[Extent, ...], src: int, length: int, dst: int) -> tuple[Extent, ...]:
    """把源区间从集合里去掉，并把目标区间加进去（合并相邻段）。"""
    remaining = _subtract(extents, src, length)
    items = sorted([*remaining, Extent(dst, length)], key=lambda e: e.start)
    merged: list[Extent] = []
    for extent in items:
        if merged and extent.start <= merged[-1].end:
            last = merged[-1]
            merged[-1] = Extent(last.start, max(last.end, extent.end) - last.start)
        else:
            merged.append(extent)
    return tuple(merged)
