"""PyQt6 桌面应用：视觉自动化 Bot 的控制台。

为什么不把 auto_loop 的逻辑搬进 GUI：循环里的每一步都依赖真实窗口与鼠标，
在 GUI 线程跑会冻结界面。这里只做「观察 + 控制」——循环在 QThread 里跑，
通过信号把页面、日志、调装进度推回界面，界面从不直接碰 Win32 API。

停止按钮不杀线程：中途打断会留下没发完的输入序列。改成置位 controller，
让循环在轮次边界自行退出，最迟等一个轮询周期（0.4s）。
"""

from __future__ import annotations

import sys
import time

from PyQt6.QtCore import QObject, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QFont, QImage, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

import mlgg.bot.floor_plan
import mlgg.bot.loop
import mlgg.vision.detect
import mlgg.core.window
import mlgg.vision.states
from mlgg.vision.states import Page
import mlgg.core.steam
from mlgg.gui import theme


PAGE_LABEL = {
    Page.BATTLE: "战斗",
    Page.RELIC: "遗物选择",
    Page.ROUTE: "路线选择",
    Page.VICTORY: "结算",
    Page.HOME: "游戏首页",
    Page.STAGE_MENU: "关卡菜单",
    Page.MAZE_HOME: "迷宫探索",
    Page.STAGE_PREP: "关卡准备",
    Page.SHOP: "调装",
    Page.SUPPORT: "召唤外援",
    Page.EVENT: "随机事件",
    Page.MID_SHOP: "中途商店",
    Page.POPUP: "弹窗",
    Page.LOADING: "加载中",
    Page.UNKNOWN: "未知页面",
}


class LoopWorker(QObject):
    """在子线程里跑 mlgg.bot.loop.run，把事件转成信号发回主线程。

    信号是跨线程安全的：Qt 会把 emit 排队到接收方所在线程的事件循环，
    所以界面控件只会在主线程被碰。
    """

    log_line = pyqtSignal(str)
    page_changed = pyqtSignal(object, object)   # Page, Features
    shop_progress = pyqtSignal(object)
    finished = pyqtSignal(int, dict)

    def __init__(self) -> None:
        super().__init__()
        self.controller = mlgg.bot.loop.LoopController()
        self.stats = mlgg.bot.loop.LoopStats()
        self._params: dict = {}

    def configure(self, **params) -> None:
        self._params = params

    def run(self) -> None:
        def on_event(kind: str, payload: object) -> None:
            if kind == "log":
                self.log_line.emit(str(payload))
            elif kind == "page":
                page, feat = payload  # type: ignore[misc]
                self.page_changed.emit(page, feat)
            elif kind == "shop":
                self.shop_progress.emit(payload)

        try:
            code = mlgg.bot.loop.run(
                stats=self.stats,
                on_event=on_event,
                controller=self.controller,
                **self._params,
            )
        except Exception as exc:  # noqa: BLE001 - 线程内异常必须兜住，否则静默死掉
            self.log_line.emit(f"循环异常退出：{exc}")
            code = 5
        self.finished.emit(
            code,
            {
                "cycles": self.stats.cycles,
                "errors": self.stats.errors,
                "restarts": self.stats.restarts,
            },
        )


class StateWorker(QObject):
    """在子线程里采集调装页各项状态。

    采集要遍历四个模块加各子 tab，每次切 tab 都得等渲染再 OCR，
    实测 1~2 分钟。放主线程会冻结界面，所以单独起线程。

    只在循环停止时允许跑：两边都在点同一个窗口，同时点会互相干扰。
    """

    done = pyqtSignal(object)
    failed = pyqtSignal(str)

    def run(self) -> None:
        try:
            import mlgg.bot.shop_state as shop_state
            from mlgg.bot.loop import Session

            sess = Session(autostart=False)
            state = shop_state.collect(sess)
            shop_state.save_cache(state)
            self.done.emit(state)
        except Exception as exc:  # noqa: BLE001 - 线程内异常必须回传，否则静默死掉
            self.failed.emit(str(exc))


class PreviewWidget(QLabel):
    """显示游戏客户区画面。

    auto_loop 每轮已经截过图了，这里再单独截一次是为了让画面保持刷新——
    循环卡在「等待」类页面上时不会触发 page 事件，预览就会停住。

    用 setScaledContents 让 QLabel 自己撑满，不预先缩放到固定尺寸：
    缩放目标得等到 paint 阶段才知道控件真实大小，提前算会得到旧尺寸。
    """

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("PreviewFrame")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumHeight(180)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setScaledContents(False)
        self._pix: QPixmap | None = None
        self.setText("等待连接游戏窗口")

    def show_frame(self, frame: mlgg.vision.detect.Frame) -> None:
        rgb = getattr(frame, "_rgb", None)
        if rgb is None:
            return
        img = QImage(rgb, frame.width, frame.height, frame.width * 3, QImage.Format.Format_RGB888)
        self._pix = QPixmap.fromImage(img.copy())
        self.setText("")
        self._rescale()

    def show_hint(self, text: str) -> None:
        self._pix = None
        self.setText(text)

    def _rescale(self) -> None:
        if self._pix is None:
            return
        super().setPixmap(
            self._pix.scaled(
                self.size(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 固定签名
        super().resizeEvent(event)
        self._rescale()


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("少女庭园 自动化")
        self.resize(1180, 720)
        self.setMinimumSize(880, 560)

        self._palette = theme.DARK
        self._thread: QThread | None = None
        self._worker: LoopWorker | None = None
        self._collect_thread: QThread | None = None
        self._collect_worker: StateWorker | None = None
        self._preview_hwnd = 0
        self._preview_rect = None
        self._preview_offset = (0, 0)
        self._started_at = 0.0
        self._log_lines: list[str] = []

        self._build_ui()
        self._apply_theme()

        # 预览与状态轮询：循环没在跑时也要能看画面
        self._tick = QTimer(self)
        self._tick.timeout.connect(self._refresh_preview)
        self._tick.start(700)

        self._clock = QTimer(self)
        self._clock.timeout.connect(self._refresh_clock)
        self._clock.start(1000)

        self._refresh_game_status()

    # ---------- 构建 ----------

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        outer.addWidget(self._build_titlebar())

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self._build_left(), 0)
        body.addWidget(self._build_center(), 1)
        body.addWidget(self._build_right(), 0)
        outer.addLayout(body, 1)

        outer.addWidget(self._build_log())

        self.statusBar().showMessage("就绪")

    def _build_titlebar(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName("TitleBar")
        bar.setFixedHeight(52)
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(14, 0, 14, 0)
        lay.setSpacing(10)

        logo = QLabel("ML")
        logo.setObjectName("Logo")
        logo.setFixedSize(28, 28)
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(logo)

        names = QVBoxLayout()
        names.setSpacing(0)
        app_name = QLabel("少女庭园 自动化")
        app_name.setObjectName("AppName")
        app_sub = QLabel("视觉自动化控制台")
        app_sub.setObjectName("AppSub")
        names.addWidget(app_name)
        names.addWidget(app_sub)
        lay.addLayout(names)

        lay.addStretch(1)

        self.conn_dot = QLabel("●")
        self.conn_dot.setObjectName("ConnText")
        lay.addWidget(self.conn_dot)

        self.conn_text = QLabel("未连接")
        self.conn_text.setObjectName("ConnText")
        lay.addWidget(self.conn_text)

        lay.addWidget(self._vsep())

        self.geo_label = QLabel("—")
        self.geo_label.setObjectName("ConnMono")
        lay.addWidget(self.geo_label)

        lay.addWidget(self._vsep())

        self.clock_label = QLabel("00:00:00")
        self.clock_label.setObjectName("ConnMono")
        lay.addWidget(self.clock_label)

        return bar

    def _build_left(self) -> QWidget:
        panel = QWidget()
        panel.setObjectName("LeftPanel")
        panel.setFixedWidth(232)
        panel_lay = QVBoxLayout(panel)
        panel_lay.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        scroll.setWidget(inner)
        panel_lay.addWidget(scroll)
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(14)

        # 游戏
        lay.addWidget(self._group_title("游戏"))
        self.kv_process = self._kv("进程", "未检测")
        self.kv_pid = self._kv("PID", "—")
        lay.addWidget(self.kv_process)
        lay.addWidget(self.kv_pid)
        self.btn_locate = QPushButton("重新定位窗口")
        self.btn_locate.clicked.connect(self._refresh_game_status)
        lay.addWidget(self.btn_locate)

        # 循环
        lay.addWidget(self._group_title("自动循环"))
        self.btn_run = QPushButton("开始自动循环")
        self.btn_run.setObjectName("PrimaryButton")
        self.btn_run.clicked.connect(self._toggle_run)
        lay.addWidget(self.btn_run)

        lay.addWidget(self._field_label("轮次上限"))
        self.spin_cycles = QSpinBox()
        self.spin_cycles.setRange(1, 100000)
        self.spin_cycles.setValue(60)
        self.spin_cycles.setSuffix(" 轮")
        lay.addWidget(self.spin_cycles)

        lay.addWidget(self._field_label("运行时长"))
        self.spin_hours = QDoubleSpinBox()
        self.spin_hours.setRange(0.0, 24.0)
        self.spin_hours.setSingleStep(0.5)
        self.spin_hours.setDecimals(1)
        self.spin_hours.setValue(0.0)
        self.spin_hours.setSuffix(" 小时（0 表示不限）")
        lay.addWidget(self.spin_hours)

        lay.addWidget(self._field_label("卡死阈值"))
        self.spin_stall = QSpinBox()
        self.spin_stall.setRange(3, 200)
        self.spin_stall.setValue(15)
        self.spin_stall.setSuffix(" 次轮询")
        lay.addWidget(self.spin_stall)

        self.chk_restart = QCheckBox("崩溃自动重启")
        self.chk_restart.setChecked(True)
        lay.addWidget(self.chk_restart)

        # 层数
        lay.addWidget(self._group_title("层数"))
        self.chk_floor = QCheckBox("指定层数")
        self.chk_floor.toggled.connect(self._on_floor_toggle)
        lay.addWidget(self.chk_floor)

        self.floor_row = QWidget()
        floor_lay = QHBoxLayout(self.floor_row)
        floor_lay.setContentsMargins(0, 0, 0, 0)
        floor_lay.setSpacing(6)
        self.spin_floor_start = QSpinBox()
        self.spin_floor_start.setRange(1, 999)
        self.spin_floor_start.setValue(1)
        self.lbl_floor_to = QLabel("→")
        self.spin_floor_end = QSpinBox()
        self.spin_floor_end.setRange(1, 999)
        self.spin_floor_end.setValue(1)
        floor_lay.addWidget(self.spin_floor_start)
        floor_lay.addWidget(self.lbl_floor_to)
        floor_lay.addWidget(self.spin_floor_end)
        lay.addWidget(self.floor_row)
        self.lbl_floor_hint = self._field_label("起止相同即只打该层；不同则逐层推进，到顶回到起点")
        self.lbl_floor_hint.setWordWrap(True)
        lay.addWidget(self.lbl_floor_hint)
        self._on_floor_toggle(False)

        # 安全
        lay.addWidget(self._group_title("安全"))
        for text in ("不抢鼠标 · 光标还原", "用户活动避让 · 最长 8s", "后台截图 · PrintWindow"):
            row = QLabel("✓  " + text)
            row.setObjectName("KeyText")
            lay.addWidget(row)

        lay.addStretch(1)
        return panel

    def _build_center(self) -> QWidget:
        panel = QWidget()
        panel.setObjectName("CenterPanel")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        self.preview = PreviewWidget()
        lay.addWidget(self.preview, 1)

        meta = QHBoxLayout()
        meta.setSpacing(12)
        self.page_chip = QLabel("未识别")
        self.page_chip.setObjectName("PageChip")
        meta.addWidget(self.page_chip)

        self.meta_cycle = self._meta("轮次", "0")
        self.meta_error = self._meta("异常", "0")
        self.meta_restart = self._meta("重启", "0")
        self.meta_latency = self._meta("识别", "—")
        for w in (self.meta_cycle, self.meta_error, self.meta_restart, self.meta_latency):
            meta.addWidget(w)
        meta.addStretch(1)
        lay.addLayout(meta)

        return panel

    def _build_right(self) -> QWidget:
        panel = QWidget()
        panel.setObjectName("RightPanel")
        panel.setFixedWidth(272)
        panel_lay = QVBoxLayout(panel)
        panel_lay.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        scroll.setWidget(inner)
        panel_lay.addWidget(scroll)
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(12)

        # 龙宫矿
        ore_card = QWidget()
        ore_card.setObjectName("OreCard")
        ore_lay = QHBoxLayout(ore_card)
        ore_lay.setContentsMargins(11, 9, 11, 9)
        ore_lay.setSpacing(8)
        self.ore_num = QLabel("—")
        self.ore_num.setObjectName("OreNumber")
        self.ore_num.setProperty("zero", False)
        ore_lay.addWidget(self.ore_num)
        ore_text = QVBoxLayout()
        ore_text.setSpacing(0)
        ore_label = QLabel("龙宫矿")
        ore_label.setObjectName("OreLabel")
        self.ore_tag = QLabel("未读取")
        self.ore_tag.setObjectName("OreTag")
        self.ore_tag.setProperty("warn", True)
        ore_text.addWidget(ore_label)
        ore_text.addWidget(self.ore_tag)
        ore_lay.addLayout(ore_text)
        ore_lay.addStretch(1)
        lay.addWidget(ore_card)

        # 模块进度
        lay.addWidget(self._group_title("模块进度"))
        self.mod_bars: dict[str, tuple[QLabel, QProgressBar]] = {}
        for key, label in (
            ("daily", "每日"),
            ("dig", "采掘"),
            ("relic", "圣遗物"),
            ("equip", "类型装备"),
        ):
            head = QHBoxLayout()
            head.setSpacing(6)
            name = QLabel(label)
            name.setObjectName("ModName")
            count = QLabel("—")
            count.setObjectName("ModCount")
            head.addWidget(name)
            head.addStretch(1)
            head.addWidget(count)
            lay.addLayout(head)

            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(0)
            bar.setTextVisible(False)
            lay.addWidget(bar)
            self.mod_bars[key] = (count, bar)

        # 当前动作
        lay.addWidget(self._group_title("当前动作"))
        self.stage_label = QLabel("—")
        self.stage_label.setObjectName("ItemName")
        self.stage_label.setWordWrap(True)
        lay.addWidget(self.stage_label)

        self.bought_label = self._kv("本次购买", "0 次")
        lay.addWidget(self.bought_label)

        # 调装状态采集。购买路径已经不再做全页遍历（用户要求「不要一直遍历」），
        # 但「记录每项等级与可购买性」这个功能要留着，改成手动按需触发。
        lay.addWidget(self._group_title("调装状态"))
        self.btn_collect = QPushButton("采集各项等级")
        self.btn_collect.clicked.connect(self._start_collect)
        lay.addWidget(self.btn_collect)
        self.cache_label = QLabel("未采集")
        self.cache_label.setObjectName("KeyText")
        lay.addWidget(self.cache_label)

        self.items_label = QLabel("")
        self.items_label.setObjectName("KeyText")
        self.items_label.setWordWrap(True)
        lay.addWidget(self.items_label)

        # 已标记买不动的购买位数量。这个数涨到接近总位数时，
        # 意味着刷迷宫快没收益了，用户需要知道。
        self.ledger_label = self._kv("已标记买不动", "0 项")
        lay.addWidget(self.ledger_label)
        self.btn_reset_ledger = QPushButton("重置购买标签")
        self.btn_reset_ledger.setObjectName("GhostButton")
        self.btn_reset_ledger.clicked.connect(self._reset_ledger)
        lay.addWidget(self.btn_reset_ledger)

        lay.addStretch(1)
        return panel

    # ---------- 调装状态采集 ----------

    def _start_collect(self) -> None:
        if self._thread is not None and self._thread.isRunning():
            self._append_log("循环运行中，先停止再采集（避免点击互相干扰）", "warn")
            return
        if self._collect_thread is not None and self._collect_thread.isRunning():
            return
        self.btn_collect.setEnabled(False)
        self.btn_collect.setText("采集中…")
        self._append_log("开始采集调装状态（会遍历四个模块，约 1~2 分钟）", "act")

        worker = StateWorker()
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self._on_collect_done)
        worker.failed.connect(self._on_collect_failed)
        worker.done.connect(thread.quit)
        worker.failed.connect(thread.quit)
        self._collect_worker = worker
        self._collect_thread = thread
        thread.start()

    def _on_collect_done(self, state: object) -> None:
        self.btn_collect.setEnabled(True)
        self.btn_collect.setText("采集各项等级")
        self._collect_thread = None
        self._collect_worker = None
        if state is None:
            self.cache_label.setText("采集失败")
            return
        import mlgg.bot.shop_state as shop_state

        age = int(time.time() - state.ts)
        self.cache_label.setText(f"已采集（{age}s 前）")
        lines = []
        for key in shop_state.MODULE_ORDER:
            mod = state.modules.get(key)
            if mod is None:
                continue
            lines.append(f"{mod.label}（{'已满' if mod.filled else '未满'}）")
            for it in mod.items[:4]:
                lv = (
                    f"Lv{it.level}/{it.level_max}"
                    if it.level is not None
                    else ("LvMAX" if it.at_max else "-")
                )
                lines.append(f"  {it.name[:14]:14s} {lv:10s} {'可买' if it.buyable else '不可买'}")
        self.items_label.setText("\n".join(lines))
        self._append_log("调装状态采集完成", "ok")

    def _on_collect_failed(self, msg: str) -> None:
        self.btn_collect.setEnabled(True)
        self.btn_collect.setText("采集各项等级")
        self._collect_thread = None
        self._collect_worker = None
        self.cache_label.setText("采集失败")
        self._append_log(f"采集失败：{msg}", "err")

    def _build_log(self) -> QWidget:
        box = QWidget()
        box.setObjectName("BottomLog")
        box.setFixedHeight(140)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(12, 6, 12, 8)
        lay.setSpacing(4)

        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel("运行日志")
        title.setObjectName("LogHead")
        head.addWidget(title)
        head.addStretch(1)
        self.log_count = QLabel("0 行")
        self.log_count.setObjectName("LogHead")
        head.addWidget(self.log_count)
        self.btn_clear = QPushButton("清空")
        self.btn_clear.setObjectName("GhostButton")
        self.btn_clear.clicked.connect(self._clear_log)
        head.addWidget(self.btn_clear)
        lay.addLayout(head)

        self.log_view = QTextEdit()
        self.log_view.setObjectName("LogView")
        self.log_view.setReadOnly(True)
        self.log_view.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        lay.addWidget(self.log_view, 1)

        return box

    # ---------- 小部件工厂 ----------

    def _vsep(self) -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.Shape.VLine)
        line.setFixedWidth(1)
        line.setStyleSheet(f"background: {self._palette.border};")
        return line

    def _group_title(self, text: str) -> QLabel:
        label = QLabel(text.upper())
        label.setObjectName("GroupTitle")
        return label

    def _field_label(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("KeyText")
        return label

    def _kv(self, key: str, value: str) -> QLabel:
        """拼成一行「键    值」，用单个 QLabel 避免多控件对齐麻烦。"""
        label = QLabel()
        label.setObjectName("KeyText")
        label.setText(f"{key}    {value}")
        label.setProperty("key", key)
        return label

    def _meta(self, key: str, value: str) -> QLabel:
        label = QLabel(f"{key} <span style='font-family:monospace'>{value}</span>")
        label.setObjectName("StageMeta")
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setProperty("key", key)
        return label

    # ---------- 主题 ----------

    def _apply_theme(self) -> None:
        self.setStyleSheet(theme.stylesheet(self._palette))
        self._refresh_game_status()

    # ---------- 运行控制 ----------

    def _toggle_run(self) -> None:
        if self._thread is not None and self._thread.isRunning():
            self._stop_run()
        else:
            self._start_run()

    def _start_run(self) -> None:
        if not mlgg.core.steam.is_running():
            self._append_log("游戏未启动，请先启动游戏", "warn")
            return

        self.btn_run.setEnabled(False)
        self.btn_run.setText("正在启动…")
        QApplication.processEvents()

        worker = LoopWorker()
        worker.configure(
            max_cycles=self.spin_cycles.value(),
            stall_limit=self.spin_stall.value(),
            # quiet=False 才能拿到 _handle_page 里的逐页进度。
            # 这些 print 在 run() 里被重定向成事件，不会真的写到终端。
            quiet=False,
            max_hours=self.spin_hours.value(),
            restart_on_crash=self.chk_restart.isChecked(),
            plan=self._build_floor_plan(),
        )
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.log_line.connect(self._append_log)
        worker.page_changed.connect(self._on_page)
        worker.shop_progress.connect(self._on_shop)
        worker.finished.connect(self._on_finished)
        worker.finished.connect(thread.quit)

        self._worker = worker
        self._thread = thread
        self._started_at = time.time()
        self._clear_log()
        self._append_log("启动自动循环", "act")
        thread.start()

        self.btn_run.setEnabled(True)
        self.btn_run.setText("停止循环")
        self.btn_collect.setEnabled(False)
        self.btn_run.setObjectName("DangerButton")
        self.btn_run.setStyleSheet("")
        self._restyle(self.btn_run)
        self.statusBar().showMessage("循环运行中")

    def _stop_run(self) -> None:
        if self._worker is not None:
            self._worker.controller.stop()
            self._append_log("已请求停止，等待当前轮次结束", "warn")
            self.btn_run.setEnabled(False)
            self.btn_run.setText("正在停止…")

    def _restyle(self, widget: QWidget) -> None:
        """objectName 变了之后要重新走一遍样式表匹配。"""
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()

    def _on_finished(self, code: int, summary: dict) -> None:
        self.btn_run.setEnabled(True)
        self.btn_run.setText("开始自动循环")
        self.btn_collect.setEnabled(True)
        self.btn_run.setObjectName("PrimaryButton")
        self._restyle(self.btn_run)
        self._thread = None
        self._worker = None
        level = "ok" if code == 0 else "err"
        self._append_log(
            f"循环已结束（退出码 {code}）轮次 {summary.get('cycles', 0)} "
            f"异常 {summary.get('errors', 0)} 重启 {summary.get('restarts', 0)}",
            level,
        )
        self.statusBar().showMessage("循环已停止")

    # ---------- 事件处理 ----------

    def _on_page(self, page: mlgg.vision.states.Page, feat: mlgg.vision.states.Features) -> None:
        self.page_chip.setText(PAGE_LABEL.get(page, page.value))
        self._set_meta(self.meta_cycle, "轮次", str(self._worker.stats.cycles if self._worker else 0))
        if self._worker is not None:
            self._set_meta(self.meta_error, "异常", str(self._worker.stats.errors))
            self._set_meta(self.meta_restart, "重启", str(self._worker.stats.restarts))

    def _reset_ledger(self) -> None:
        """手动清空购买标签。

        标签带 TTL 会自动过期重探，但用户刚升级解锁了新购买项时
        不想等过期，需要立刻重新尝试。
        """
        import mlgg.bot.ledger as ledger_mod

        led = ledger_mod.PurchaseLedger.load()
        led.clear()
        led.save()
        self.ledger_label.setText("已标记买不动    0 项")
        self._append_log("已重置购买标签，下次进调装页会重新试探所有位", "act")

    def _on_floor_toggle(self, enabled: bool) -> None:
        """层数控件随勾选启用；未勾选时打游戏当前显示的层。"""
        self.floor_row.setEnabled(enabled)
        self.lbl_floor_hint.setEnabled(enabled)

    def _build_floor_plan(self):
        """按界面上的层数设置构造 FloorPlan，未勾选返回 None。"""
        if not self.chk_floor.isChecked():
            return None
        start = self.spin_floor_start.value()
        end = self.spin_floor_end.value()
        plan = mlgg.bot.floor_plan.FloorPlan.range_(start, end)
        err = plan.validate()
        if err:
            self._append_log(f"层数设置无效：{err}", "warn")
            return None
        return plan

    def _on_shop(self, shop_obj: object) -> None:
        progress = getattr(shop_obj, "progress", None)
        if progress is None:
            return
        data = progress()
        self._update_ore(data.get("ore"))
        self.stage_label.setText(data.get("stage") or "—")
        bought = data.get("bought") or 0
        self.bought_label.setText(f"本次购买    {bought} 次")
        blocked = data.get("blocked")
        if blocked is not None:
            self.ledger_label.setText(f"已标记买不动    {blocked} 项")
        filled = data.get("filled") or {}
        for key, (count, bar) in self.mod_bars.items():
            done = filled.get(key, False)
            bar.setValue(100 if done else 0)
            bar.setProperty("full", done)
            count.setText("已完成" if done else "进行中")
            self._restyle(bar)

    def _update_ore(self, ore: int | None) -> None:
        if ore is None:
            self.ore_num.setText("—")
            self.ore_tag.setText("未读取")
            self.ore_tag.setProperty("warn", True)
            self.ore_num.setProperty("zero", False)
        else:
            self.ore_num.setText(str(ore))
            zero = ore == 0
            self.ore_num.setProperty("zero", zero)
            self.ore_tag.setText("已归零" if zero else "待花光")
            self.ore_tag.setProperty("warn", not zero)
        self._restyle(self.ore_num)
        self._restyle(self.ore_tag)

    def _set_meta(self, label: QLabel, key: str, value: str) -> None:
        label.setText(f"{key} <span style='font-family:monospace'>{value}</span>")

    def _append_log(self, msg: str, level: str | None = None) -> None:
        if not msg.strip():
            return
        lv = level or self._guess_level(msg)
        colors = theme.log_colors(self._palette)
        color = colors.get(lv, colors["info"])
        ts = time.strftime("%H:%M:%S")
        ts_color = colors["ts"]
        escaped = (
            msg.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        )
        self.log_view.append(
            f"<span style='color:{ts_color}'>{ts}</span> "
            f"<span style='color:{color}'>{escaped}</span>"
        )
        self._log_lines.append(msg)
        self.log_count.setText(f"{len(self._log_lines)} 行")
        bar = self.log_view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _guess_level(self, msg: str) -> str:
        if "异常" in msg or "失败" in msg or "错误" in msg:
            return "err"
        if "警告" in msg or "卡死" in msg or "停止" in msg:
            return "warn"
        if "归零" in msg or "完成" in msg:
            return "ok"
        if msg.strip().startswith("->") or "->" in msg:
            return "act"
        return "info"

    def _clear_log(self) -> None:
        self.log_view.clear()
        self._log_lines.clear()
        self.log_count.setText("0 行")

    # ---------- 定时刷新 ----------

    def _refresh_clock(self) -> None:
        if self._thread is not None and self._thread.isRunning():
            elapsed = int(time.time() - self._started_at)
            self.clock_label.setText(
                f"{elapsed // 3600:02d}:{elapsed % 3600 // 60:02d}:{elapsed % 60:02d}"
            )
        else:
            self.clock_label.setText("00:00:00")

    def _refresh_preview(self) -> None:
        """循环没在跑时也要让画面动起来。

        循环运行时每轮会 emit page 事件，但卡在等待类页面时不会触发，
        所以这里独立抓帧，保证预览始终是最近的画面。
        """
        if self._thread is not None and self._thread.isRunning():
            return
        self._grab_preview()

    def _grab_preview(self) -> None:
        try:
            # _refresh_game_status 可能只拿到了 hwnd 没拿到 rect（窗口刚重建时），
            # 这里统一按「两者都有效」判断，缺一个就整段重算。
            if not self._preview_hwnd or self._preview_rect is None:
                if not self._resolve_preview_target():
                    return
            elif not mlgg.core.window.user32.IsWindow(self._preview_hwnd):
                if not self._resolve_preview_target():
                    return

            frame = mlgg.vision.detect.Frame.grab_window(
                self._preview_rect, self._preview_hwnd, self._preview_offset
            )
            self.preview.show_frame(frame)
        except Exception as exc:  # noqa: BLE001 - 预览失败不该打断使用
            self.preview.show_hint(f"画面不可用：{exc}")

    def _resolve_preview_target(self) -> bool:
        """定位游戏窗口并缓存客户区几何，成功返回 True。"""
        import mlgg.core.input

        try:
            pids = mlgg.core.window.find_pids(mlgg.core.window.DEFAULT_EXE)
            if not pids:
                self.preview.show_hint("未检测到游戏窗口")
                return False
            geo = mlgg.core.window.pick_game_window(mlgg.core.window.enum_windows(pids))
            if geo is None:
                self.preview.show_hint("未找到可见的游戏窗口")
                return False
        except Exception as exc:  # noqa: BLE001
            self.preview.show_hint(f"窗口定位失败：{exc}")
            return False

        self._preview_hwnd = geo.hwnd
        self._preview_rect = mlgg.core.input.ClientRect(
            geo.client_origin["x"],
            geo.client_origin["y"],
            geo.client_local["width"],
            geo.client_local["height"],
        )
        self._preview_offset = (
            geo.client_origin["x"] - geo.window["left"],
            geo.client_origin["y"] - geo.window["top"],
        )
        return True

    def _refresh_game_status(self) -> None:
        running = mlgg.core.steam.is_running()
        self.conn_dot.setStyleSheet(
            f"color: {self._palette.green if running else self._palette.red};"
        )
        self.conn_text.setText("已连接" if running else "未连接")
        if running:
            try:
                pids = mlgg.core.window.find_pids(mlgg.core.window.DEFAULT_EXE)
                geo = mlgg.core.window.pick_game_window(mlgg.core.window.enum_windows(pids))
                if geo is not None:
                    self.kv_pid.setText(f"PID    {geo.pid}")
                    self.kv_process.setText("进程    运行中")
                    self.geo_label.setText(
                        f"{geo.client_local['width']} × {geo.client_local['height']}"
                    )
                    # 顺手把预览目标一起缓存，避免下一帧再查一次窗口
                    self._resolve_preview_target()
                    return
            except Exception:  # noqa: BLE001,S110 - 窗口刚重建时枚举可能失败
                # 下面统一落到「未检测」，状态栏看得见，不是无声失败。
                pass
        self.kv_pid.setText("PID    —")
        self.kv_process.setText("进程    未检测")
        self.geo_label.setText("—")
        self._preview_hwnd = 0
        self._preview_rect = None

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 固定签名
        self._tick.stop()
        self._clock.stop()
        if self._worker is not None:
            self._worker.controller.stop()
        if self._thread is not None and self._thread.isRunning():
            # 循环卡在启动/等待里时不会马上看到停止指令，给足时间再强制退出，
            # 否则 QThread 析构时还在跑，Qt 会打警告并可能崩在清理阶段。
            if not self._thread.wait(8000):
                self._thread.terminate()
                self._thread.wait(2000)
        super().closeEvent(event)


def main(argv: list[str] | None = None) -> int:
    mlgg.core.window.set_dpi_awareness()
    app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName("少女庭园 自动化")
    font = QFont("Microsoft YaHei UI", 9)
    app.setFont(font)

    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
