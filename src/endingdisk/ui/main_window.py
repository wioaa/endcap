"""主窗口装配与状态机。

一条规矩：**按钮可用性只在 ControlBar 里改**。面板只描述事实（这个档位可
行不可行），不碰 ``setEnabled``。旧项目在同一按钮上被三处设置过状态，最后
没人能解释它为什么是灰的。
"""

from __future__ import annotations

import os

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, __version__
from ..contract.models import TIER_LABELS, FileInfo, Plan, Tier, TierPlan, VolumeInfo
from ..core.analyzer import Analysis, estimate_seconds
from ..core.demo import DemoExecutor, build_demo_scene
from ..core.fileprobe import FileProbeError, probe_file_with_volume
from ..core.planner import PlanError, PlanParams, choose_attempt, make_plan
from ..core.volumes import enumerate_volumes
from ..core.win32 import is_admin, relaunch_as_admin
from .format import fmt_bytes, fmt_count, fmt_duration, fmt_percent
from .settings import load as load_settings, save as save_settings
from .theme import DARK, Palette, mono_font, ui_font
from .widgets.cards import Card, MetricTile, Pill
from .widgets.control_bar import ControlBar, UiState
from .widgets.file_panel import FilePanel
from .widgets.frag_chart import FragChart
from .widgets.log_view import LogView
from .widgets.tier_panel import TierPanel
from .widgets.volume_list import VolumeList
from .workers import AnalyzeWorker, RunWorker

__all__ = ["MainWindow"]


class MainWindow(QMainWindow):
    def __init__(self, *, demo: bool = False, palette: Palette = DARK) -> None:
        super().__init__()
        self._p = palette
        self._demo = demo
        self._settings = load_settings()
        self._volumes: list[VolumeInfo] = []
        self._file: FileInfo | None = None
        self._analysis: Analysis | None = None
        self._attempt: TierPlan | None = None
        self._plan: Plan | None = None
        self._requested_tier = Tier.AUTO
        self._state = UiState.EMPTY
        self._analyze_worker: AnalyzeWorker | None = None
        self._run_worker: RunWorker | None = None
        self._generation = 0
        self._demo_scene = None
        self._needs_admin = False

        self.setWindowTitle(f"{APP_NAME} {__version__} · 把大文件钉到卷尾")
        self.resize(1380, 940)
        self.setMinimumSize(1180, 760)
        self._build_ui()
        self._wire()
        QTimer.singleShot(60, self._load_volumes)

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

        body = QHBoxLayout()
        body.setContentsMargins(24, 12, 24, 8)
        body.setSpacing(16)
        body.addWidget(self._left_column())
        body.addLayout(self._right_column(), 1)
        outer.addLayout(body, 1)

        self.control = ControlBar(self._p)
        bar_wrap = QWidget()
        bar_wrap.setObjectName("BottomBar")
        bar_wrap.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        # 全局 QSS 在 QWidget 子类上的 background 偶尔不生效（取决于 polish 时机），
        # 这里用 ID 选择器再钉一次：只命中这根底栏，不会传染给子控件。
        bar_wrap.setStyleSheet(
            f"#BottomBar {{ background: {self._p.panel};"
            f" border-top: 1px solid {self._p.border}; }}"
        )
        bar_layout = QHBoxLayout(bar_wrap)
        bar_layout.setContentsMargins(24, 6, 24, 10)
        bar_layout.addWidget(self.control)
        outer.addWidget(bar_wrap)

    def _header(self) -> QWidget:
        header = QWidget()
        header.setFixedHeight(66)
        layout = QHBoxLayout(header)
        layout.setContentsMargins(24, 12, 24, 6)
        layout.setSpacing(12)

        logo = QLabel("ED")
        logo.setFixedSize(34, 34)
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo.setFont(mono_font(11.5))
        logo.setStyleSheet(
            f"background: {self._p.accent}; color: #07101F; border-radius: 9px; font-weight: 800;"
        )
        layout.addWidget(logo)

        title_box = QVBoxLayout()
        title_box.setSpacing(0)
        row = QHBoxLayout()
        row.setSpacing(8)
        name = QLabel(APP_NAME)
        name.setFont(ui_font(14.0, 700))
        name.setStyleSheet(f"color: {self._p.text};")
        ver = Pill(__version__, self._p.text_faint)
        row.addWidget(name)
        row.addWidget(ver)
        row.addStretch(1)
        title_box.addLayout(row)
        tagline = QLabel("把一个大文件，钉到卷尾 · 单文件 / 单盘符")
        tagline.setStyleSheet(f"color: {self._p.text_dim}; font-size: 8.5pt;")
        title_box.addWidget(tagline)
        layout.addLayout(title_box)
        layout.addStretch(1)

        if self._demo:
            demo_pill = Pill("演示模式 · 不写磁盘", self._p.warn)
            layout.addWidget(demo_pill)

        self.admin_btn = QPushButton()
        self.admin_btn.setObjectName("Ghost")
        self.admin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.admin_btn.clicked.connect(self._on_admin_clicked)
        layout.addWidget(self.admin_btn)
        self._refresh_admin()

        help_btn = QPushButton("说明")
        help_btn.setObjectName("Ghost")
        help_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        help_btn.clicked.connect(self._show_help)
        layout.addWidget(help_btn)
        return header

    def _left_column(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFixedWidth(374)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)

        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.setSpacing(10)

        vol_card = Card("目标盘符")
        self.volume_list = VolumeList(self._p)
        vol_card.body.addWidget(self.volume_list)
        self.vol_hint = QLabel("只列出本地固定盘与移动盘；网络盘、光驱不参与")
        self.vol_hint.setObjectName("Hint")
        self.vol_hint.setWordWrap(True)
        vol_card.body.addWidget(self.vol_hint)
        layout.addWidget(vol_card)

        file_card = Card("目标文件")
        self.file_panel = FilePanel(self._p)
        self.file_panel.set_demo(self._demo)
        file_card.body.addWidget(self.file_panel)
        layout.addWidget(file_card)

        tier_card = Card("档位")
        self.tier_panel = TierPanel(self._p)
        tier_card.body.addWidget(self.tier_panel)
        layout.addWidget(tier_card)

        layout.addStretch(1)

        scroll.setWidget(inner)
        return scroll

    def _right_column(self) -> QVBoxLayout:
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        chart_card = Card("")
        chart_card.body.setContentsMargins(0, 0, 0, 0)
        chart_card.layout().setContentsMargins(12, 10, 12, 10)
        self.chart = FragChart(self._p)
        chart_card.body.addWidget(self.chart)
        layout.addWidget(chart_card)

        metrics = QHBoxLayout()
        metrics.setSpacing(8)
        self.tiles = [
            MetricTile("碎片段数", "—", "", palette=self._p),
            MetricTile("段间空隙", "—", "", palette=self._p),
            MetricTile("距卷尾", "—", "", palette=self._p),
            MetricTile("搬迁量", "—", "", palette=self._p),
            MetricTile("预计耗时", "—", "", palette=self._p),
        ]
        for tile in self.tiles:
            metrics.addWidget(tile, 1)
        layout.addLayout(metrics)

        summary_card = Card("")
        summary_card.layout().setContentsMargins(16, 12, 16, 12)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.tier_chip = Pill("—", self._p.text_faint)
        self.summary_title = QLabel("还没有方案")
        self.summary_title.setFont(ui_font(10.5, 600))
        head.addWidget(self.tier_chip)
        head.addWidget(self.summary_title)
        head.addStretch(1)
        summary_card.body.addLayout(head)
        self.summary_detail = QLabel("选一个文件，点「分析预演」。四个档位会一起算，并给出建议。")
        self.summary_detail.setObjectName("Dim")
        self.summary_detail.setWordWrap(True)
        summary_card.body.addWidget(self.summary_detail)
        self.summary_risk = QLabel("")
        self.summary_risk.setWordWrap(True)
        self.summary_risk.setStyleSheet(f"color: {self._p.warn}; font-size: 8.5pt;")
        self.summary_risk.hide()
        summary_card.body.addWidget(self.summary_risk)
        layout.addWidget(summary_card)

        log_card = Card("")
        log_card.layout().setContentsMargins(12, 10, 12, 10)
        self.log = LogView(self._p)
        log_card.body.addWidget(self.log)
        layout.addWidget(log_card, 1)
        return layout

    def _wire(self) -> None:
        self.volume_list.volumeChanged.connect(self._on_volume_changed)
        self.file_panel.pathDropped.connect(self._on_path)
        self.file_panel.browseRequested.connect(self._on_browse)
        self.tier_panel.tierPicked.connect(self._on_tier_picked)
        self.tier_panel.autoChanged.connect(self._on_auto_changed)
        self.tier_panel.paramsChanged.connect(self._on_params_changed)
        self.control.analyzeRequested.connect(self._analyze)
        self.control.startRequested.connect(self._start_move)
        self.control.stopRequested.connect(self._stop)

        for keys, slot in (
            (QKeySequence.StandardKey.Open, self._on_browse),
            (QKeySequence("F5"), self._analyze),
            (QKeySequence("Ctrl+Return"), self._start_move),
        ):
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.activated.connect(slot)

        self._param_timer = QTimer(self)
        self._param_timer.setSingleShot(True)
        self._param_timer.setInterval(450)
        self._param_timer.timeout.connect(self._analyze)

    # ------------------------------------------------------------------
    # 启动
    # ------------------------------------------------------------------

    def _load_volumes(self) -> None:
        if self._demo:
            self._demo_scene = build_demo_scene()
            self._volumes = list(self._demo_scene.volumes)
            self.volume_list.set_volumes(self._volumes)
            volume = next(v for v in self._volumes if v.letter.startswith("I"))
            self.volume_list.select_letter("I")
            self._set_file(self._demo_scene.file, volume)
            self.log.append("info", f"{APP_NAME} {__version__} 启动（演示模式）")
            self.log.append("info", "演示卷：2.00 TiB / 64 KiB 簇，示例文件 180.0 GiB / 137 段")
            self._analyze()
            return

        try:
            self._volumes = enumerate_volumes()
        except Exception as exc:
            self._volumes = []
            self.log.append("error", f"枚举卷失败：{exc}")
        self.volume_list.set_volumes(self._volumes)
        self.log.set_meta(self._diagnostics_header())
        self.log.append("info", f"{APP_NAME} {__version__} 启动，发现 {len(self._volumes)} 个可整理卷")
        if not self._volumes:
            self.vol_hint.setText("没找到本地卷。")
            return
        last = str(self._settings.get("volume") or "")
        if last:
            self.volume_list.select_letter(last)
        self.vol_hint.setText("选中后拖入该盘上的大文件；分析需要管理员权限。")
        self._restore_tier()

    def _restore_tier(self) -> None:
        tier_value = str(self._settings.get("tier") or "auto")
        auto = bool(self._settings.get("auto", True))
        try:
            tier = Tier(tier_value)
        except ValueError:
            tier = Tier.AUTO
        self._requested_tier = tier if auto else (tier if tier is not Tier.AUTO else Tier.AUTO)
        self.tier_panel.segments.setValue(int(self._settings.get("max_segments") or 4))
        self.tier_panel.set_selected(
            self._requested_tier if self._requested_tier is not Tier.AUTO else Tier.SAFE, auto
        )

    # ------------------------------------------------------------------
    # 选择
    # ------------------------------------------------------------------

    def _on_browse(self) -> None:
        if self._demo:
            volume = next((v for v in self._volumes if v.letter.startswith("I")), None)
            if volume is None:
                return
            self.volume_list.select_letter("I")
            self._set_file(self._demo_scene.file, volume)
            self._analyze()
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择要归位的大文件", "", "所有文件 (*.*)")
        if path:
            self._on_path(path)

    def _on_volume_changed(self, volume: VolumeInfo) -> None:
        self.log.append("info", f"目标卷：{volume.mount_point} {volume.label}（{volume.filesystem}）")
        if self._demo:
            if not volume.letter.startswith("I"):
                self._clear_file()
                self.control.set_status("演示场景只在 I: 上", "切回 I: 可以继续看示例文件")
                return
            if self._demo_scene is not None:
                self.volume_list.select_letter("I")
                self._set_file(self._demo_scene.file, volume)
                self._analyze()
            return
        if self._file is not None and os.path.normcase(self._file.mount_point) != os.path.normcase(volume.mount_point):
            self._clear_file()
            self.control.set_status("已切换盘符", "请拖入这块盘上的文件")

    def _on_path(self, path: str) -> None:
        if self._demo:
            self.log.append("warning", "演示模式不读取真实磁盘；切到正常模式再选文件")
            return
        try:
            file, volume = probe_file_with_volume(path)
        except FileProbeError as exc:
            self.file_panel.set_error(str(exc))
            self.log.append("error", str(exc))
            return
        self.volume_list.select_letter(volume.letter)
        self._set_file(file, volume)
        self._analyze()

    def _set_file(self, file: FileInfo, volume: VolumeInfo) -> None:
        self._file = file
        self._analysis = None
        self._attempt = None
        self._plan = None
        self.file_panel.set_file(file)
        self.chart.set_analysis(None)
        self._reset_metrics()
        self._update_summary(None, None, None)
        self._set_state(UiState.READY)
        self.control.set_status(
            f"{os.path.basename(file.path)}",
            f"{fmt_bytes(file.size_bytes)} · {fmt_count(file.run_count)} 段 · 分析预演看看能压到几段",
        )
        self.log.append(
            "info",
            f"目标文件：{file.path}（{fmt_bytes(file.size_bytes)}，{file.run_count} 段，"
            f"碎片率 {fmt_percent(file.frag_ratio)}）",
        )

    def _clear_file(self) -> None:
        self._file = None
        self._analysis = None
        self._attempt = None
        self._plan = None
        self.file_panel.set_file(None)
        self.chart.set_analysis(None)
        self.tier_panel.clear()
        self._reset_metrics()
        self._update_summary(None, None, None)
        self._set_state(UiState.EMPTY)

    # ------------------------------------------------------------------
    # 分析
    # ------------------------------------------------------------------

    def _params(self) -> PlanParams:
        return PlanParams(max_segments=int(self.tier_panel.segments.value()))

    def _analyze(self) -> None:
        if self._file is None:
            return
        if self._state in (UiState.ANALYZING, UiState.MOVING):
            return
        self._cancel_workers()
        self._generation += 1
        gen = self._generation

        self._set_state(UiState.ANALYZING)
        self.control.set_status("分析中…", "读取卷位图（只读）")
        self.control.set_progress(-1, "读取卷位图（只读）")
        self.chart.set_analysis(None)
        self.log.append("info", "开始分析：读文件簇映射 + 读卷位图 + 跑四个档位")

        worker = AnalyzeWorker(
            self._file.path,
            self._requested_tier,
            self._params(),
            demo=self._demo,
            parent=self,
        )
        worker.stageChanged.connect(lambda text: self._on_stage(gen, text))
        worker.scanProgress.connect(lambda n, path: self._on_scan(gen, n, path))
        worker.completed.connect(lambda analysis: self._on_analysis(gen, analysis))
        worker.failed.connect(lambda msg, admin: self._on_analysis_failed(gen, msg, admin))
        worker.finished.connect(lambda: self._cleanup_worker(worker))
        self._analyze_worker = worker
        worker.start()

    def _on_stage(self, gen: int, text: str) -> None:
        if gen != self._generation:
            return
        self.control.set_status("分析中…", text)
        self.control.set_progress(-1, text)

    def _on_scan(self, gen: int, count: int, path: str) -> None:
        if gen != self._generation:
            return
        self.control.set_status("扫描卷尾挡路文件…", f"已检查 {fmt_count(count)} 个文件")
        self.control.set_progress(-1, f"已检查 {fmt_count(count)} 个文件 · {os.path.basename(path)}")

    def _on_analysis(self, gen: int, analysis: Analysis) -> None:
        if gen != self._generation:
            return
        self._analysis = analysis
        self._needs_admin = False
        self._requested_tier = analysis.requested_tier
        self.chart.set_analysis(analysis)
        self.tier_panel.set_attempts(
            analysis.attempts,
            analysis.chosen_tier if analysis.requested_tier is Tier.AUTO else None,
            analysis.volume.cluster_size,
        )
        self.tier_panel.set_selected(
            analysis.chosen_tier if analysis.requested_tier is Tier.AUTO else analysis.requested_tier,
            analysis.requested_tier is Tier.AUTO,
        )

        for tier in (Tier.SAFE, Tier.BALANCED, Tier.COMPACT, Tier.CLEAR):
            attempt = analysis.attempts.get(tier)
            if attempt is None:
                continue
            if attempt.feasible:
                self.log.append(
                    "info",
                    f"档位 {TIER_LABELS[tier]}：可行 · {attempt.segments_after} 段"
                    + (f" · 额外搬 {len(attempt.blockers)} 个文件 {fmt_bytes(attempt.blocker_bytes)}" if attempt.blockers else ""),
                )
            else:
                self.log.append("debug", f"档位 {TIER_LABELS[tier]}：不可行 — {attempt.reason}")

        for warning in analysis.warnings:
            self.log.append("warning", warning)
        if analysis.note:
            self.log.append("info", analysis.note)

        attempt = analysis.attempts.get(analysis.chosen_tier) if analysis.chosen_tier is not Tier.AUTO else None
        self._apply_attempt(analysis.chosen_tier, attempt, analysis.plan, log_choice=True)
        self._set_state(UiState.PLANNED if self._plan and self._plan.ops else UiState.NO_PLAN)
        if analysis.plan is not None and not analysis.plan.ops:
            self._set_state(UiState.NO_PLAN)
            self.control.set_status("无需搬迁", analysis.note or "这个文件已经贴尾且连续")

    def _apply_attempt(
        self,
        tier: Tier,
        attempt: TierPlan | None,
        plan: Plan | None,
        *,
        log_choice: bool = False,
    ) -> None:
        self._attempt = attempt
        self._plan = plan
        self.chart.set_attempt(attempt)

        if plan is not None and not plan.ops:
            # 已经单段贴尾：零操作计划，不是"没有方案"。
            self._set_state(UiState.NO_PLAN)
            self.control.set_progress(None)
            self.control.set_status("无需搬迁", plan.notes[0] if plan.notes else "这个文件已经贴尾且连续")
            self._update_summary(self._analysis, attempt, plan)
            self._update_metrics(self._analysis, plan)
            return

        if plan is not None and attempt is not None and attempt.feasible:
            self._set_state(UiState.PLANNED)
            est = estimate_seconds(plan)
            self.control.set_status(
                f"方案就绪 · {TIER_LABELS[attempt.tier]}"
                + (" · 已贴尾" if attempt.distance_after == 0 else ""),
                f"{attempt.segments_after} 段 · 搬 {fmt_bytes(plan.moved_bytes)} · 预计 {fmt_duration(est)}",
            )
            self.control.set_progress(None)
            if log_choice:
                self.log.append("info", f"选定：{TIER_LABELS[attempt.tier]}（{attempt.tier.value}）")
        elif attempt is not None:
            self._set_state(UiState.NO_PLAN)
            self.control.set_status(f"{TIER_LABELS[attempt.tier]} 不可行", attempt.reason)
            self.control.set_progress(None)
            self.log.append("warning", f"{TIER_LABELS[attempt.tier]} 不可行：{attempt.reason}")
        else:
            self._set_state(UiState.NO_PLAN if self._analysis else UiState.READY)
            self.control.set_status("没有可行方案", "四个档位都不成立，换个小一点的文件或另一块盘")
            self.control.set_progress(None)

        self._update_summary(self._analysis, attempt, plan)
        self._update_metrics(self._analysis, plan)

    def _on_analysis_failed(self, gen: int, message: str, needs_admin: bool) -> None:
        if gen != self._generation:
            return
        self._set_state(UiState.READY)
        self.control.set_progress(None)
        self.control.set_status("分析没做成", message)
        self.log.append("error", message)
        if needs_admin:
            self._needs_admin = True
            self._offer_elevation(message)

    def _cleanup_worker(self, worker) -> None:
        if self._analyze_worker is worker:
            self._analyze_worker = None

    # ------------------------------------------------------------------
    # 档位切换
    # ------------------------------------------------------------------

    def _on_tier_picked(self, tier) -> None:
        self._requested_tier = tier if isinstance(tier, Tier) else Tier.AUTO
        self._select_tier(self._requested_tier)

    def _on_auto_changed(self, checked: bool) -> None:
        if checked:
            self._requested_tier = Tier.AUTO
            self._select_tier(Tier.AUTO)
        else:
            tier = self._analysis.chosen_tier if self._analysis else Tier.SAFE
            if tier is Tier.AUTO:
                tier = Tier.SAFE
            self._requested_tier = tier
            self._select_tier(tier)

    def _on_params_changed(self) -> None:
        if self._file is None:
            return
        self._param_timer.start()

    def _select_tier(self, tier: Tier) -> None:
        analysis = self._analysis
        if analysis is None:
            self._analyze()
            return
        if tier is Tier.CLEAR and analysis.blockers is None:
            # 清场档需要扫描挡路文件，这个结果不能从缓存里编。
            self._analyze()
            return

        if tier is Tier.AUTO:
            chosen, attempt = choose_attempt(analysis.attempts, Tier.AUTO, self._params())
            if attempt is None and analysis.blockers is None:
                self._analyze()
                return
        else:
            chosen, attempt = tier, analysis.attempts.get(tier)

        plan: Plan | None = None
        if attempt is not None and attempt.feasible:
            try:
                plan = make_plan(analysis.volume, analysis.file, attempt, analysis.free)
            except PlanError as exc:
                self.log.append("error", f"计划自检失败：{exc}")
                attempt = None

        self.tier_panel.set_selected(chosen if chosen is not Tier.AUTO else Tier.SAFE, tier is Tier.AUTO)
        self.tier_panel.set_attempts(
            analysis.attempts,
            chosen if tier is Tier.AUTO else None,
            analysis.volume.cluster_size,
        )
        self._apply_attempt(chosen, attempt, plan, log_choice=True)

    # ------------------------------------------------------------------
    # 执行
    # ------------------------------------------------------------------

    def _start_move(self) -> None:
        if self._plan is None or self._state is not UiState.PLANNED:
            return
        plan = self._plan
        volume = plan.volume

        if volume.is_system:
            text, ok = QInputDialog.getText(
                self,
                "确认系统卷操作",
                f"目标卷是系统盘 {volume.letter}。搬簇会改动文件在盘上的位置。\n"
                f"先备份。确认请输入盘符字母 {volume.letter.rstrip(':')}：",
            )
            if not ok or text.strip().upper() != volume.letter.rstrip(":").upper():
                self.log.append("warning", "系统卷确认未通过，已取消")
                return

        if plan.blockers:
            ok = self._confirm(
                "清场会动别的文件",
                f"为了在卷尾腾出整段空间，需要先把 {len(plan.blockers)} 个文件的 "
                f"{fmt_bytes(plan.blocker_bytes)} 挪到卷的前半段。\n"
                f"这些文件会被搬簇（内容不变，位置变化）。确定继续？",
            )
            if not ok:
                self.log.append("warning", "用户取消了清场方案")
                return
        else:
            ok = self._confirm(
                "开始归位",
                f"{os.path.basename(plan.file.path)}\n"
                f"{fmt_bytes(plan.moved_bytes)}，{len(plan.ops)} 段，预计 {fmt_duration(estimate_seconds(plan))}。\n"
                "过程中请勿对这块盘做大量写入。",
            )
            if not ok:
                return

        self._cancel_workers()
        self._generation += 1
        self._set_state(UiState.MOVING)
        self.control.set_status("搬运中…", "正在搬第 1 段")
        self.control.set_progress(0.0)
        self.chart.set_final(None)
        self.log.append(
            "info",
            f"开始搬运：{len(plan.ops)} 段，共 {fmt_bytes(plan.moved_bytes)}，计划指纹 {plan.plan_hash}",
        )

        worker = RunWorker(
            self._analysis,
            plan,
            demo=self._demo,
            delay_s=0.08 if self._demo else 0.0,
            parent=self,
        )
        worker.progressed.connect(self._on_progress)
        worker.completed.connect(self._on_run_done)
        worker.failed.connect(self._on_run_failed)
        worker.finished.connect(lambda: self._cleanup_run(worker))
        self._run_worker = worker
        worker.start()

    def _on_progress(self, progress) -> None:
        if self._state is not UiState.MOVING:
            return
        sub = (
            f"{fmt_bytes(progress.done_clusters * (self._plan.volume.cluster_size if self._plan else 0))}"
            f" / {fmt_bytes(progress.total_clusters * (self._plan.volume.cluster_size if self._plan else 0))}"
            f" · {progress.rate_mib_s:.0f} MiB/s"
            + (f" · 剩余 {fmt_duration(progress.eta_s)}" if progress.eta_s else "")
        )
        self.control.set_status("搬运中…", sub)
        self.control.set_progress(progress.fraction, sub)

    def _on_run_done(self, report) -> None:
        self._set_state(UiState.FINISHED)
        self.control.set_progress(None)
        if report.final_runs:
            self.chart.set_final(report.final_runs)
        state = report.state
        if state.value == "done":
            self.control.set_status("已完成", report.message)
            self.log.append("info", f"搬运完成：{report.ops_done}/{report.ops_total} 段 · {report.message}")
        elif state.value == "cancelled":
            self.control.set_status("已取消", report.message)
            self.log.append("warning", f"搬运取消：{report.message}")
        else:
            self.control.set_status(state.label, report.message)
            self.log.append("error", f"搬运{state.label}：{report.message}")
            for line in report.failed_ops:
                self.log.append("error", line)
            QMessageBox.warning(self, "搬运没有全部完成", f"{report.message}\n\n细节已写入日志，可点「复制诊断」。")
        self._update_after_run(report)

    def _on_run_failed(self, message: str) -> None:
        self._set_state(UiState.PLANNED)
        self.control.set_progress(None)
        self.control.set_status("执行失败", message)
        self.log.append("error", message)

    def _cleanup_run(self, worker) -> None:
        if self._run_worker is worker:
            self._run_worker = None

    def _stop(self) -> None:
        if self._analyze_worker is not None and self._analyze_worker.isRunning():
            self._analyze_worker.cancel()
            self.log.append("warning", "已请求停止分析")
        if self._run_worker is not None and self._run_worker.isRunning():
            self._run_worker.cancel()
            self.control.set_status("正在停止…", "当前这一段搬完就停，已完成的部分保持有效")
            self.log.append("warning", "已请求停止搬运（当前段搬完生效）")

    def _update_after_run(self, report) -> None:
        if not report.final_runs or self._analysis is None:
            return
        runs = report.final_runs
        self.tiles[0].set_values(
            value=f"{len(runs)} 段",
            sub=f"搬运前 {self._analysis.file.run_count} 段",
            accent=self._p.ok if len(runs) == 1 else self._p.warn,
        )
        self.tiles[2].set_values(
            value=fmt_bytes(max(0, self._analysis.volume.total_clusters - max(r.lcn + r.count for r in runs)) * self._analysis.volume.cluster_size),
            sub="搬运后距卷尾",
        )
        if not self._demo:
            # 卷的空闲量不会因为搬簇变化，但别的程序可能在跑；刷新一下更诚实。
            try:
                from ..core.volumes import probe_volume

                volume = probe_volume(self._analysis.volume.mount_point)
                if volume is not None:
                    self.volume_list.update_volume(volume)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # 展示
    # ------------------------------------------------------------------

    def _reset_metrics(self) -> None:
        for tile in self.tiles:
            tile.set_values(value="—", sub="", accent=None)

    def _update_metrics(self, analysis: Analysis | None, plan: Plan | None) -> None:
        if analysis is None:
            self._reset_metrics()
            return
        f = analysis.file
        cluster = analysis.volume.cluster_size
        before_seg = f.run_count
        after_seg = plan.segments_after if plan else 0
        self.tiles[0].set_values(
            value=f"{before_seg}",
            sub=f"→ {after_seg} 段" if plan else "→ 无方案",
            accent=self._p.accent if plan else self._p.text,
            tooltip=f"当前 {before_seg} 段" + (f"，搬完 {after_seg} 段" if plan else ""),
        )
        self.tiles[1].set_values(
            value=fmt_bytes(f.gap_clusters * cluster),
            sub=f"碎片率 {fmt_percent(f.frag_ratio)}",
            tooltip="段与段之间的空隙总量（文件自身跨度内）",
        )
        after_gap = plan.distance_after * cluster if plan else 0
        self.tiles[2].set_values(
            value=fmt_bytes(f.tail_gap_bytes),
            sub=f"→ {fmt_bytes(after_gap)}" if plan else "→ 无方案",
            accent=self._p.ok if plan and after_gap == 0 else None,
            tooltip="文件末尾到卷尾的距离；0 表示贴尾",
        )
        self.tiles[3].set_values(
            value=fmt_bytes(plan.moved_bytes) if plan else "—",
            sub=f"{fmt_count(plan.moved_clusters)} 簇" if plan else "含清场额外搬运",
        )
        self.tiles[4].set_values(
            value=fmt_duration(estimate_seconds(plan)) if plan else "—",
            sub="按 400 MiB/s 估算",
        )

    def _update_summary(self, analysis: Analysis | None, attempt: TierPlan | None, plan: Plan | None) -> None:
        if analysis is not None and plan is not None and not plan.ops:
            self.tier_chip.setText("—")
            self.tier_chip.set_color(self._p.ok)
            self.summary_title.setText("无需搬迁")
            self.summary_detail.setText(plan.notes[0] if plan.notes else "文件已经单段贴尾。")
            self.summary_risk.hide()
            return
        if analysis is None or attempt is None:
            self.tier_chip.setText("—")
            self.tier_chip.set_color(self._p.text_faint)
            self.summary_title.setText("还没有方案")
            self.summary_detail.setText("选一个文件，点「分析预演」。四个档位会一起算，并给出建议。")
            self.summary_risk.hide()
            return

        self.tier_chip.setText(TIER_LABELS[attempt.tier])
        self.tier_chip.set_color(self._p.ok if attempt.feasible else self._p.warn)
        if plan is not None:
            self.summary_title.setText(
                f"{plan.segments_after} 段 · 落点 LCN {fmt_count(plan.target_lcn)}"
                + (" · 贴尾" if attempt.distance_after == 0 else f" · 距卷尾 {fmt_bytes(attempt.distance_after * analysis.volume.cluster_size)}")
            )
        else:
            self.summary_title.setText(f"{TIER_LABELS[attempt.tier]} 不可行")

        lines = list(attempt.notes) if attempt.feasible else [attempt.reason]
        if attempt.feasible and plan is not None:
            lines.append(
                f"按 400 MiB/s 估算约 {fmt_duration(estimate_seconds(plan))}；实际取决于盘的类型与占用。"
            )
        self.summary_detail.setText(" ".join(x for x in lines if x))

        risks = []
        if plan is not None and plan.blockers:
            risks.append(f"会额外搬动 {len(plan.blockers)} 个文件，共 {fmt_bytes(plan.blocker_bytes)}。")
        if analysis.volume.is_system:
            risks.append("目标在系统卷上，开始前需要手输盘符确认。")
        if analysis.blockers is None and analysis.chosen_tier is Tier.AUTO and plan is None:
            risks.append("没有档位可行：卷尾附近缺少足够空间。")
        if risks:
            self.summary_risk.setText(" ".join(risks))
            self.summary_risk.show()
        else:
            self.summary_risk.hide()

    def _set_state(self, state: UiState) -> None:
        self._state = state
        self.control.sync_state(state)

    def _refresh_admin(self) -> None:
        admin = is_admin()
        if self._demo:
            self.admin_btn.setText("演示身份")
            self.admin_btn.setToolTip("演示模式不写磁盘，不需要管理员")
            self.admin_btn.setEnabled(False)
            return
        self.admin_btn.setText("管理员" if admin else "普通用户 · 点此提权")
        self.admin_btn.setStyleSheet(
            f"color: {self._p.ok if admin else self._p.warn};"
            "border: 1px solid transparent; padding: 4px 8px;"
        )
        self.admin_btn.setToolTip(
            "当前具备管理员权限，可以打开卷句柄" if admin else "读取卷位图与搬簇都需要管理员；点击以管理员身份重启"
        )

    def _on_admin_clicked(self) -> None:
        if is_admin():
            return
        ok = self._confirm("以管理员身份重启", "重启后当前选择会丢失。确定继续？")
        if not ok:
            return
        if relaunch_as_admin():
            QApplication.quit()
        else:
            QMessageBox.warning(self, "提权失败", "没能发起提权。请右键 exe → 以管理员身份运行。")

    def _offer_elevation(self, message: str) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("需要管理员权限")
        box.setText("分析需要读取卷位图，而打开卷句柄需要管理员权限。")
        box.setInformativeText(message)
        yes = box.addButton("以管理员身份重启", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("稍后", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() == yes:
            if relaunch_as_admin():
                QApplication.quit()

    def _show_help(self) -> None:
        QMessageBox.information(
            self,
            "EndingDisk 怎么用",
            "1. 选盘符（只支持 NTFS）\n"
            "2. 拖入一个大文件\n"
            "3. 看四个档位：保守 → 均衡 → 紧凑 → 清场\n"
            "   自动档先试不动别人的方案；清场代价 ≤2 GiB 时优先精确贴尾\n"
            "4. 分析只读；点「开始归位」才会搬簇\n\n"
            "只走 FSCTL_MOVE_FILE：文件系统自己搬簇，不裸写磁盘。\n"
            "搬之前请备份；系统卷需要手输盘符确认。",
        )

    def _confirm(self, title: str, text: str) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setText(text)
        box.setIcon(QMessageBox.Icon.Question)
        yes = box.addButton("继续", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return box.clickedButton() == yes

    def _diagnostics_header(self) -> str:
        volume = self.volume_list.current if hasattr(self, "volume_list") else None
        return (
            f"{APP_NAME} {__version__} · 管理员={is_admin()} · 演示={self._demo} · "
            f"卷={getattr(volume, 'mount_point', '-')} · 文件={self._file.path if self._file else '-'}"
        )

    # ------------------------------------------------------------------
    # 收尾
    # ------------------------------------------------------------------

    def _cancel_workers(self) -> None:
        for worker in (self._analyze_worker, self._run_worker):
            if worker is not None and worker.isRunning():
                worker.cancel()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._cancel_workers()
        for worker in (self._analyze_worker, self._run_worker):
            if worker is not None and worker.isRunning():
                # 位图读/单段搬簇都可能超过 1.5 秒；QThread 在运行中被销毁会直接崩。
                if not worker.wait(5000):
                    worker.terminate()
                    worker.wait(1000)
        volume = self.volume_list.current
        self._settings.update(
            {
                "volume": volume.letter if volume else "",
                "tier": self._requested_tier.value,
                "auto": self._requested_tier is Tier.AUTO,
                "max_segments": int(self.tier_panel.segments.value()),
                "geometry": [self.width(), self.height()],
            }
        )
        try:
            save_settings(self._settings)
        except Exception:
            pass
        super().closeEvent(event)
