"""自动探索循环：识别页面 → 执行对应动作 → 循环。

核心策略（用户指定）：
- 遗物选择：始终选第一张
- 路线选择：直接确认（保持默认选中项）
- VICTORY：点下一步
- 战斗：不做任何操作，等待自动结束
- 调装结算：按优先级购买，倍率保持 MAX
- 弹窗：点右上关闭；「需要重新登录」则回标题重新登录

安全设计：
- 卡死检测：连续 N 次识别到同一页面且无变化，判定卡住并退出
- 动作冷却：点击后必须等页面变化，避免重复点击同一按钮
- 全局上限：防止无限循环
"""

from __future__ import annotations

import argparse
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable

import mlgg.bot.boot
import mlgg.bot.floor_plan
import mlgg.bot.maze
import mlgg.vision.detect
from mlgg.vision.detect import Frame
import mlgg.core.window
import mlgg.bot.popup
import mlgg.core.input
import mlgg.bot.shop
import mlgg.vision.states
import mlgg.core.steam

# 各页面动作坐标（归一化，相对客户区）
RELIC_FIRST_CARD = (0.230, 0.492)
ROUTE_CONFIRM = (0.9094, 0.9139)
NEXT_STEP = (0.9025, 0.929)
EXPLORE_PREPARE = (0.8955, 0.8224)
EXPLORE_START = (0.9094, 0.9426)

# 底部导航「关卡」tab（游戏首页 → 关卡菜单）。坐标用 OCR 读出的标签中心实测校准，
# 原来配的 0.5876 偏了 0.018，点在图标边缘外。
TAB_STAGE = (0.6052, 0.9501)
# 关卡菜单页右上「迷宫探索」入口卡片（关卡菜单 → 迷宫探索页）
STAGE_MAZE_ENTRY = (0.891, 0.310)
# 「确定要结束吗」类确认弹窗的 OK 按钮
CONFIRM_OK = (0.576, 0.765)
# 同类弹窗的「取消」按钮（左半边），资源未花完时点它回到调装页
CONFIRM_CANCEL = (0.408, 0.765)
# 战斗页右上角 SKIP 按钮。战斗全自动十余秒结束，点了能立刻跳到结算，
# 所以一检测到战斗就要点，不能等。
BATTLE_SKIP = (0.934, 0.0915)

# 迷宫途中分支页面（召唤外援 / 中途商店）的「离开」按钮。
# 用实测值：OCR 在本项目客户区 1303x733 上读到「离开」文字中心 (1170, 683)，
# 换算归一化 (0.8986, 0.9331)。
# 参考实现 MuvLuvAssist 的 SUPPORT_LEAVE_PT=(1760, 930) 按其 1920x1013 换算得
# (0.9167, 0.9181)，落到本项目是 (1194, 672)——偏右 24px、偏上 11px。
# 比例换算看着合理但实测就是偏，按钮边界内不一定点得中，以实测为准。
LEAVE_BTN = (0.8986, 0.9331)

# 随机事件页的两个选项框中心。来源同上，EVENT_CHOICE_BOXES 换算：
#   (911,595)-(1821,677) -> (0.7115, 0.6278)
#   (911,726)-(1821,808) -> (0.7115, 0.7572)
EVENT_CHOICES = ((0.7115, 0.6278), (0.7115, 0.7572))

# 退出码：3 = 资源花不完但可能还能买（异常，需人工）；
# 7 = 所有购买位确认买满/额度尽，刷迷宫已无收益，可以收工。
EXIT_EXHAUSTED = 7

# 等待页面切换的超时与轮询间隔
POLL_INTERVAL = 0.4
ACTION_TIMEOUT = 6.0

# 游戏不在前台时，点击前最多等多久。
# Unity New Input System 走 Raw Input 只认前台窗口，而点击非前台窗口
# 会让 Windows 自动激活它——所以「既在后台又能被点」做不到。
# 用户选定策略：不在前台就暂停，绝不主动抢焦点。代价是不能边用电脑边挂机，
# 要跑就得把游戏留在前台。
# 默认几乎无限等（由停止指令退出）：用户切走多久都不该自作主张停循环，
# 也不该每隔两分钟刷一行日志。
FOREGROUND_WAIT = 24 * 3600.0

# 多久没有完成新一轮探索就判定卡住。
# 不能只靠 same_count：结算页会在 victory <-> loading 之间反复抖动，
# 每次抖动都把 same_count 归零，实测重试 16 次都没触发恢复。
# 用「有没有推进轮次」这个不受抖动影响的指标兜底。
STALL_PROGRESS_TIME = 150.0

# 卡死时最多重启几次游戏进程。再多说明不是偶发卡顿而是稳定复现的问题，
# 继续重启只会无限空转，该停下来交人工。
MAX_GAME_RESTARTS = 3


# 恢复之后还要正常推进多少轮，才认为真恢复了（可以重新从第一级开始升）。
# 实测点首页脱困必然让页面变化，若一见变化就归零，永远升不到「重启游戏」那一级。
RECOVERY_COOLDOWN = 8

# 「从未恢复过」的哨兵值：取足够老的轮次号，让第一次判定即为已冷却
NO_RECOVERY_YET = -RECOVERY_COOLDOWN - 1


def recoveries_cleared(cycles: int, last_recovery_cycle: int) -> bool:
    """恢复计数是否该归零。

    不能一见页面变化就归零：点首页脱困必然让页面变化，那样每次都是
    从第一级重来，永远升不到「重启游戏」。实测卡在遗物页时只触发了
    一次「点首页脱困」，之后再没升级。要求恢复后真正推进够
    RECOVERY_COOLDOWN 轮才算恢复正常。
    """
    return cycles - last_recovery_cycle > RECOVERY_COOLDOWN


def next_recovery_action(recoveries: int) -> str:
    """同一处卡死第 N 次尝试恢复时该做什么，返回 "home" / "restart" / "stop"。

    抽成纯函数是为了能单测：卡死恢复曾经静默失效（引用未导入的名字抛
    NameError，被空 except 吞掉），而它只在游戏真卡住时才走到，
    实机无法按需复现，只能靠单测锁住。

    第一次只点首页 tab——多数「卡住」是浮层遮挡或导航错位，代价小。
    之后重启游戏进程——游戏卡在 LOADING 转圈时任何点击都没有响应。
    """
    if recoveries <= 1:
        return "home"
    if recoveries <= MAX_GAME_RESTARTS + 1:
        return "restart"
    return "stop"


@dataclass
class LoopStats:
    """一轮循环的可观测状态。

    GUI 要显示实时进度，CLI 只要退出码。用一个可变对象贯穿整个 run()，
    每轮更新，读取方各自决定怎么呈现，避免为了 GUI 把打印语句改得到处都是。
    """

    cycles: int = 0
    errors: int = 0
    restarts: int = 0
    page: mlgg.vision.states.Page | None = None
    features: mlgg.vision.states.Features | None = None
    started: float = 0.0
    finished: float | None = None
    message: str = ""
    running: bool = True


# 事件回调签名：kind 取值 log / page / shop / done，payload 为对应内容
EventFn = Callable[[str, object], None]


def _make_emitter(on_event: EventFn | None) -> EventFn:
    """包一层事件回调，保证回调异常不会打断主循环。

    不能静默吞掉：GUI 侧的 bug 会永远看不见。也不能用 log() 报错——
    log 本身就走 emit，回调再失败就递归了。所以直接写 stderr。
    """

    def emit(kind: str, payload: object) -> None:
        if on_event is None:
            return
        try:
            on_event(kind, payload)
        except Exception as exc:  # noqa: BLE001 - 回调出错不能影响主循环
            print(f"[event-callback] {kind}: {exc}", file=sys.stderr, flush=True)

    return emit


class LoopController:
    """外部控制循环的句柄。

    GUI 的停止按钮不能直接杀线程——中途杀会留下没点完的输入序列。
    这里用事件让循环在轮次边界自行退出，最多等一个轮询周期。
    """

    def __init__(self) -> None:
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def should_stop(self) -> bool:
        return self._stop.is_set()


class _EventStream:
    """把 print 的行转成事件回调，同时透传给原 stdout。

    _handle_page、shop、boot 里二十多处 print 是给人看的进度信息，
    逐个改成 emit 既脏又容易漏（以后新加的 print 又会断掉 GUI 日志）。
    这里在 run 的作用域内接管 stdout，写一行就发一条事件。
    """

    def __init__(self, sink: Callable[[str], None], passthrough) -> None:
        self._sink = sink
        self._passthrough = passthrough
        self._buf = ""

    def write(self, text: str) -> int:
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            if line.strip():
                self._sink(line)
        if self._passthrough is not None:
            self._passthrough.write(text)
        return len(text)

    def flush(self) -> None:
        if self._buf.strip():
            self._sink(self._buf)
            self._buf = ""
        if self._passthrough is not None:
            self._passthrough.flush()

    def isatty(self) -> bool:
        return False


class _null_ctx:
    def __enter__(self):
        return self

    def __exit__(self, *exc) -> bool:
        return False


def _event_stream(emit: EventFn):
    """返回一个把 stdout 转成事件的上下文管理器。

    行仍然透传给原 stdout：GUI 模式下 stdout 一般没人看，但调试时
    从终端启动能看到完整输出，不至于为了图形界面丢掉日志。
    """
    import contextlib
    import sys

    passthrough = sys.stdout
    return contextlib.redirect_stdout(
        _EventStream(lambda line: emit("log", line), passthrough)
    )


class Session:
    def __init__(self, activate: bool = True, yield_to_user: bool = True, autostart: bool = True):
        mlgg.core.window.set_dpi_awareness()
        self.activate = activate
        # 用户在用鼠标时暂停自动点击，避免互相打架
        self.yield_to_user = yield_to_user
        self.guard = mlgg.core.input.UserActivityGuard() if yield_to_user else None
        self.should_stop = None
        self.hwnd = 0
        # 因游戏不在前台而暂停：主循环据此区分「用户切走了」和「真的卡死」
        self.waiting_foreground = False
        # 当前这一局实际要打的层数。None 表示不干预，打游戏显示的层。
        # 每局结束按 FloorPlan 推进到下一层。
        self.floor_target: int | None = None
        self.rect: mlgg.core.input.ClientRect | None = None
        # 客户区相对窗口左上角的偏移，PrintWindow 裁切时用
        self.offset = (0, 0)
        if autostart:
            # 交给 boot 负责拉起进程、过标题页/免责声明/弹窗，直到主页
            self.hwnd, self.rect, self.offset = mlgg.bot.boot.boot_until_home()
        else:
            self.refresh_window()

    def refresh_window(self) -> None:
        pids = mlgg.core.window.find_pids(mlgg.core.window.DEFAULT_EXE)
        if not pids:
            raise SystemExit("未找到游戏进程")
        windows = mlgg.core.window.enum_windows(pids)
        geo = mlgg.core.window.pick_game_window(windows)
        if geo is None:
            # 进程在但没有可用窗口，最常见的原因是窗口被最小化：
            # 最小化后客户区尺寸为 0，会被 pick_game_window 过滤掉。
            # 不在这里说清楚，调用方只会拿到一个 None 然后崩在属性访问上。
            minimized = any(w.minimized for w in windows if w.visible)
            if minimized:
                raise SystemExit("游戏窗口已最小化，请还原后再运行")
            raise SystemExit("未找到游戏窗口")
        self.hwnd = geo.hwnd
        self.rect = mlgg.core.input.ClientRect(
            geo.client_origin["x"],
            geo.client_origin["y"],
            geo.client_local["width"],
            geo.client_local["height"],
        )
        self.offset = (
            geo.client_origin["x"] - geo.window["left"],
            geo.client_origin["y"] - geo.window["top"],
        )

    def ensure_alive(self) -> bool:
        """确认进程与窗口都还在；句柄失效时重新获取。

        长跑中游戏可能崩溃重启、窗口可能被重建，hwnd 会失效。
        每轮调用一次，失效则刷新；进程没了返回 False 由调用方决定是否重启。
        """
        if not mlgg.core.window.user32.IsWindow(self.hwnd) or not mlgg.core.steam.is_running():
            try:
                self.refresh_window()
                return True
            except SystemExit:
                return False
        # 窗口尺寸变了（用户拖拽）也要重新算客户区
        geo = mlgg.core.window.get_geometry(self.hwnd, 0)
        if (
            geo.client_local["width"] != self.rect.width
            or geo.client_local["height"] != self.rect.height
        ):
            self.rect = mlgg.core.input.ClientRect(
                geo.client_origin["x"],
                geo.client_origin["y"],
                geo.client_local["width"],
                geo.client_local["height"],
            )
            self.offset = (
                geo.client_origin["x"] - geo.window["left"],
                geo.client_origin["y"] - geo.window["top"],
            )
        return True

    def ensure_foreground(self) -> None:
        """把游戏窗口提到前台。

        截图不需要前台（走 PrintWindow），但点击需要：Unity New Input System
        走 Raw Input，只认前台窗口的输入，后台窗口收到的 SendInput 会被丢弃。
        这条曾经被写成「已废弃」的空实现，导致游戏在后台时点击静默无效——
        实测外援页坐标完全正确、点击发出去了、页面却不动，看起来像游戏卡死。
        """
        mlgg.core.window.activate(self.hwnd)

    def grab(self) -> Frame:
        # PrintWindow 截图：窗口被遮挡、不在前台都能拿到内容，不打断用户
        return Frame.grab_window(self.rect, self.hwnd, self.offset)

    def snapshot(self) -> tuple[mlgg.vision.states.Page, mlgg.vision.states.Features]:
        return mlgg.vision.states.classify(self.grab())

    def is_foreground(self) -> bool:
        """游戏是否在前台。截图不需要前台，点击需要。"""
        return mlgg.core.window.foreground_hwnd() == self.hwnd

    def wait_foreground(self, timeout: float | None = None) -> bool:
        """等游戏回到前台，期间绝不主动切换窗口。

        这是「不抢鼠标」的落点：Unity 只认前台窗口的输入，
        而把游戏拉到前台这个动作本身就是抢焦点。
        所以不在前台时选择等，而不是抢——用户切走了就停着，
        切回来自动继续。

        只在真正要点击时等，识别与截图照常跑（PrintWindow 不需要前台）。
        """
        # 默认值在调用时取，不在定义时绑定——否则改模块常量不生效
        if timeout is None:
            timeout = FOREGROUND_WAIT

        if self.is_foreground():
            # 从等待中恢复时才打这行，避免用户切回来时看到一堆重复日志
            if self.waiting_foreground:
                print("  game back to foreground, continuing", flush=True)
            self.waiting_foreground = False
            return True
        if not self.waiting_foreground:
            print("  game not foreground, pause clicking, no focus steal", flush=True)
        self.waiting_foreground = True
        deadline = time.time() + timeout
        while time.time() < deadline:
            # 收到停止指令就立刻结束等待，否则最长要干等 120 秒
            if self.should_stop is not None and self.should_stop():
                print("  stop requested while waiting foreground", flush=True)
                self.waiting_foreground = True
                return False
            if self.ensure_alive() and self.is_foreground():
                print("  game back to foreground, continuing", flush=True)
                return True
            time.sleep(0.5)
        print(f"  foreground wait timeout ({timeout:.0f}s), skip round", flush=True)
        self.waiting_foreground = True
        return False

    def click_norm(self, nx: float, ny: float) -> bool:
        """点击。返回是否真的点到了。

        两道让行：用户在动鼠标时先等，游戏不在前台时也等。
        后者超时则放弃本次点击并返回 False，让调用方知道
        「这轮没做成」而不是误判成页面卡死。
        """
        # 用户在用鼠标时先让行，避免抢用户的输入
        if self.guard is not None and not self.guard.wait_until_idle(timeout=8.0):
            print("  user active on mouse, skip this click", flush=True)
            return False
        if not self.wait_foreground():
            return False
        # 光标还原：点完立刻把光标放回原位，不打断用户操作鼠标
        mlgg.core.input.click_norm_preserving_cursor(self.rect, nx, ny)
        return True

    def click_and_wait(
        self,
        pos: tuple[float, float],
        page: mlgg.vision.states.Page,
        timeout: float = ACTION_TIMEOUT,
    ) -> mlgg.vision.states.Page | None:
        """点击并等页面变化；没反应就借前台补一次，点完立刻归还焦点。

        游戏在后台时点击会被 Raw Input 丢弃，必须让它拿一次前台。
        但不能长期占着——那正是「抢鼠标」。所以用 borrow_foreground：
        记下用户当前在用的窗口，置前游戏，点一下，马上还回去。
        游戏本来就在前台时整段跳过，零干扰。

        返回变化后的页面，仍没变化返回 None。
        """
        self.click_norm(*pos)
        changed = self.wait_page_change(page, timeout)
        if changed is not None:
            return changed
        if not self.activate:
            return None
        # 第一次没反应通常是窗口刚被别的东西抢走，再补一次。
        # 借与还由 click_norm 负责，这里不再碰焦点。
        print("  click ineffective, retry once", flush=True)
        time.sleep(0.3)
        self.click_norm(*pos)
        return self.wait_page_change(page, timeout)

    def click_norm_plain(self, nx: float, ny: float) -> None:
        """会移动真实光标的版本，仅用于需要人工确认的场景。"""
        mlgg.core.input.click_norm(self.rect, nx, ny)

    def click_norm_preserve(self, nx: float, ny: float) -> None:
        mlgg.core.input.click_norm_preserving_cursor(
            self.rect, nx, ny, hwnd=self.hwnd
        )

    def wait_page_change(self, current: mlgg.vision.states.Page, timeout: float = ACTION_TIMEOUT) -> mlgg.vision.states.Page | None:
        """轮询直到页面不再等于 current，超时返回 None。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(POLL_INTERVAL)
            page, _ = self.snapshot()
            if page != current:
                return page
        return None

    def try_points(self, points: list[tuple[float, float]], current: mlgg.vision.states.Page, label: str = "") -> bool:
        """依次尝试多个候选点，直到页面发生变化。

        maze_home 这一类实际混了游戏首页、关卡页、迷宫探索页三个界面，
        坐标各不相同。与其把它们拆成三个状态（首页广告轮播导致特征不稳），
        不如按顺序试几个候选点，谁生效算谁。点空处不会造成副作用。
        """
        for i, (nx, ny) in enumerate(points):
            self.click_norm(nx, ny)
            time.sleep(1.5)
            page, _ = self.snapshot()
            if page != current:
                if label:
                    print(f"    [{label}] candidate {i + 1}/{len(points)} worked", flush=True)
                return True
        return False


def describe(page: mlgg.vision.states.Page) -> str:
    return {
        mlgg.vision.states.Page.BATTLE: "战斗中",
        mlgg.vision.states.Page.RELIC: "遗物选择",
        mlgg.vision.states.Page.ROUTE: "路线选择",
        mlgg.vision.states.Page.VICTORY: "战斗结算",
        mlgg.vision.states.Page.HOME: "游戏首页",
        mlgg.vision.states.Page.STAGE_MENU: "关卡菜单",
        mlgg.vision.states.Page.MAZE_HOME: "迷宫探索",
        mlgg.vision.states.Page.STAGE_PREP: "关卡准备",
        mlgg.vision.states.Page.SHOP: "调装（探索结算）",
        mlgg.vision.states.Page.SUPPORT: "召唤外援",
        mlgg.vision.states.Page.EVENT: "随机事件",
        mlgg.vision.states.Page.MID_SHOP: "中途商店",
        mlgg.vision.states.Page.POPUP: "弹窗",
        mlgg.vision.states.Page.LOADING: "加载中/被遮挡",
        mlgg.vision.states.Page.UNKNOWN: "未知页面",
    }[page]


def run(
    max_cycles: int,
    stall_limit: int,
    quiet: bool,
    max_hours: float = 0.0,
    restart_on_crash: bool = True,
    stats: LoopStats | None = None,
    on_event: EventFn | None = None,
    controller: LoopController | None = None,
    plan: mlgg.bot.floor_plan.FloorPlan | None = None,
) -> int:
    """自动探索主循环。

    max_hours > 0 时按时间跑（到点才退出），max_cycles 仍作为安全上限。
    单轮内的任何异常都被捕获并记录，不会终止整个循环——
    长跑一小时，偶发的截图失败、OCR 抖动、窗口重建都不该让进程退出。

    stats / on_event / controller 供 GUI 使用，CLI 不传即保持原有行为：
    统计对象就地更新，事件回调每轮触发一次，controller 让外部在轮次边界叫停。

    stdout 在这里统一接管：_handle_page、shop、boot 里二十多处 print 是
    给人看的进度信息，逐个改成事件既脏又容易漏。传了 on_event 就整段转成
    事件并透传原 stdout；CLI 不传则完全不变。
    """
    st = stats if stats is not None else LoopStats()
    st.started = time.time()
    st.running = True

    emit = _make_emitter(on_event)

    def log(msg: str) -> None:
        st.message = msg
        emit("log", msg)
        if not quiet:
            print(msg, flush=True)

    ctx = _event_stream(emit) if on_event is not None else _null_ctx()
    with ctx:
        return _run_impl(
            max_cycles=max_cycles,
            stall_limit=stall_limit,
            quiet=quiet,
            max_hours=max_hours,
            restart_on_crash=restart_on_crash,
            st=st,
            emit=emit,
            log=log,
            controller=controller,
            plan=plan,
        )


def _run_impl(
    *,
    max_cycles: int,
    stall_limit: int,
    quiet: bool,
    max_hours: float,
    restart_on_crash: bool,
    st: LoopStats,
    emit: EventFn,
    log: Callable[[str], None],
    controller: LoopController | None,
    plan: mlgg.bot.floor_plan.FloorPlan | None = None,
) -> int:
    sess = Session()
    # 层数计划：第一局从区间起点开始
    if plan is not None and plan.active:
        sess.floor_target = plan.start
    # 让等待前台能被停止指令打断
    if controller is not None:
        sess.should_stop = controller.should_stop
    last_page: mlgg.vision.states.Page | None = None
    same_count = 0
    # 同一处卡死已尝试的恢复次数：1 次点首页，之后重启游戏
    recoveries = 0
    # 上次触发恢复时的轮次
    last_recovery_cycle = NO_RECOVERY_YET
    # 上次真正推进轮次的时刻，用于不受页面抖动影响的卡死判定
    last_progress = time.time()
    cycles = 0
    errors = 0
    restarts = 0
    started = st.started
    deadline = started + max_hours * 3600 if max_hours > 0 else None

    # 进游戏后可能挂着公告、签到、活动提示等各种弹窗，先把它们全关掉，
    # 否则后续识别和点击都会被遮挡层干扰。
    if not quiet:
        print("cleaning startup popups...")
    try:
        closed = mlgg.bot.popup.dismiss_all(sess, verbose=not quiet)
        if not quiet:
            print(f"  closed {closed} popups")
    except Exception as exc:  # noqa: BLE001 - 启动清理失败不应阻断主循环
        print(f"  popup cleanup error (ignoring): {exc}", flush=True)

    if not quiet:
        print(f"window client {sess.rect.width}x{sess.rect.height} @ ({sess.rect.x},{sess.rect.y})")
        if deadline:
            print(f"plan {max_hours}h, cycle cap {max_cycles}")

    while cycles < max_cycles:
        if controller is not None and controller.should_stop():
            log("收到停止指令，正常退出")
            break
        if deadline is not None and time.time() >= deadline:
            log(f"达到运行时长 {max_hours} 小时，正常退出")
            break

        try:
            page, feat = sess.snapshot()
        except Exception as exc:  # noqa: BLE001
            errors += 1
            st.errors = errors
            log(f"  截图/识别失败（第 {errors} 次）：{exc}")
            time.sleep(1.5)
            # 连续失败说明窗口没了，尝试恢复
            if errors % 5 == 0:
                if not sess.ensure_alive():
                    if restart_on_crash:
                        restarts += 1
                        st.restarts = restarts
                        log(f"  游戏进程丢失，第 {restarts} 次尝试重启")
                        try:
                            sess.hwnd, sess.rect, sess.offset = mlgg.bot.boot.boot_until_home()
                            last_page = None
                            same_count = 0
                        except Exception as boot_exc:  # noqa: BLE001
                            log(f"  重启失败：{boot_exc}")
                            time.sleep(10)
                    else:
                        log("  游戏进程丢失，已停止")
                        st.running = False
                        st.finished = time.time()
                        return 4
            continue

        # 每轮确认窗口还活着；句柄失效时刷新
        try:
            if not sess.ensure_alive():
                if restart_on_crash:
                    restarts += 1
                    st.restarts = restarts
                    log(f"  窗口失效，第 {restarts} 次尝试恢复")
                    sess.hwnd, sess.rect, sess.offset = mlgg.bot.boot.boot_until_home()
                    last_page = None
                    same_count = 0
                    continue
                log("  窗口失效且不允许重启，退出")
                st.running = False
                st.finished = time.time()
                return 4
        except Exception as exc:  # noqa: BLE001
            errors += 1
            st.errors = errors
            log(f"  窗口检查异常（忽略）：{exc}")

        # 状态与画面一起推给外部，GUI 靠这两个字段刷新预览和页面徽标
        st.page = page
        st.features = feat
        st.cycles = cycles
        emit("page", (page, feat))

        if page != last_page:
            if not quiet:
                print(
                    f"[{cycles:02d}] {describe(page)}  "
                    f"(ui_blue={feat.top_ui_blue:.2f} dark={feat.top_dark_blue:.2f} "
                    f"white={feat.top_white:.2f} pink={feat.bottom_pink:.2f})"
                )
            same_count = 0
            last_page = page
            # 恢复计数不能一见页面变了就归零：点首页脱困必然让页面变化，
            # 归零等于每次都是从第一级重来，永远升不到「重启游戏」。
            # 实测卡在遗物页时只触发了 1 次「点首页脱困」，之后再没升级。
            # 改成恢复之后还要正常推进够 RECOVERY_COOLDOWN 轮才算真恢复。
            if recoveries_cleared(cycles, last_recovery_cycle):
                recoveries = 0
        else:
            same_count += 1

        try:
            action_result = _handle_page(sess, page, quiet, on_event=emit, plan=plan)
        except Exception as exc:  # noqa: BLE001
            errors += 1
            st.errors = errors
            log(f"  页面动作异常（第 {errors} 次，页面 {page.value}）：{exc}")
            time.sleep(1.5)
            continue

        if action_result == "stop":
            st.running = False
            st.finished = time.time()
            return 3
        if action_result == "exhausted":
            # 所有购买位都买不动、龙宫矿花不完。本局已正常结束，
            # 但再开新局就是白打——资源退出时照样被回收。
            # 这是「刷迷宫收益已榨干」的信号，不是错误，所以退出码单独给一个，
            # 让调用方（和 GUI）能区分「出问题了」和「可以收工了」。
            log(
                "本局已结束。所有购买位均已买满或今日额度用尽，"
                "龙宫矿无法再消耗，继续刷迷宫没有收益——停止。"
            )
            st.running = False
            st.finished = time.time()
            return EXIT_EXHAUSTED
        if action_result == "reset":
            last_page = None
            same_count = 0
            continue
        if action_result == "acted":
            # 因为游戏在后台而根本没点出去时，不算推进了一轮——
            # 否则等待期间轮次会一直涨，轮次上限形同虚设。
            if not sess.waiting_foreground:
                cycles += 1
                st.cycles = cycles
                last_progress = time.time()
            # 这里不能重置 same_count。它衡量的是「页面有没有变」，
            # 而「点了但页面没变」恰恰是卡住的表现。之前在这里清零，
            # 导致游戏卡在 LOADING 时卡死检测永远到不了阈值，
            # 实测连点二十多次「探索准备」空转。

        # 因为游戏不在前台而暂停时，不计入卡死——那是用户在忙，不是程序卡住。
        # 同时把进度时刻推后，避免用户回来后立刻被判定卡住。
        if sess.waiting_foreground:
            same_count = 0
            last_progress = time.time()
            continue

        # 页面长时间不变：先点首页脱困，再不行就重启游戏进程。
        # 游戏卡在 LOADING 转圈时任何点击都没有响应，程序层面无解，
        # 只有杀进程重开才能恢复。升级策略见 next_recovery_action。
        stalled_by_count = same_count > stall_limit
        stalled_by_time = time.time() - last_progress > STALL_PROGRESS_TIME
        if stalled_by_count or stalled_by_time:
            recoveries += 1
            last_recovery_cycle = cycles
            # 重置进度时钟，否则恢复期间会连续触发
            last_progress = time.time()
            recovery = next_recovery_action(recoveries)
            reason = (
                f"停留在 {describe(page)} 超过 {stall_limit} 次轮询"
                if stalled_by_count
                else f"{STALL_PROGRESS_TIME:.0f}s 没有推进新一轮探索"
            )

            if recovery == "stop":
                log(
                    f"卡死无法恢复：停留在 {describe(page)}，"
                    f"已重启游戏 {restarts} 次仍无效，停止并交人工",
                )
                st.running = False
                st.finished = time.time()
                return 5

            if recovery == "home":
                log(f"卡死：{reason}，点首页脱困")
                try:
                    sess.click_norm(*mlgg.bot.boot.TAB_HOME)
                    time.sleep(2.0)
                except Exception as exc:  # noqa: BLE001 - 脱困动作失败不影响后续
                    # 必须记录。这里原本写的是裸 TAB_HOME（未导入），抛 NameError
                    # 后被空 except 静默吞掉，脱困从来没生效过也没人发现。
                    log(f"  脱困动作失败：{exc}")
            else:
                restarts += 1
                st.restarts = restarts
                log(f"卡死：点首页无效，第 {restarts} 次重启游戏（{reason}）")
                try:
                    sess.hwnd, sess.rect, sess.offset = mlgg.bot.boot.restart(
                        verbose=not quiet
                    )
                except Exception as exc:  # noqa: BLE001 - 重启失败下一轮再试
                    log(f"  重启失败：{exc}")
                    time.sleep(15.0)
            same_count = 0
            last_page = None
            cycles += 1
            st.cycles = cycles

    elapsed = time.time() - started
    st.running = False
    st.finished = time.time()
    summary = (
        f"循环结束：{cycles} 轮，耗时 {elapsed / 60:.1f} 分钟，"
        f"异常 {errors} 次，重启 {restarts} 次"
    )
    log(summary)
    emit("done", {"cycles": cycles, "errors": errors, "restarts": restarts, "elapsed": elapsed})
    return 0


def _advance_floor(
    sess: Session,
    plan: mlgg.bot.floor_plan.FloorPlan | None,
    quiet: bool,
) -> None:
    """一局探索结束后，按计划把下一局的目标层数推进一格。

    区间内逐层 +1，到终点回到起点；单层模式保持不变。
    没有计划时什么也不做，打游戏自己记住的层。
    """
    if plan is None or not plan.active:
        return
    if sess.floor_target is None:
        return
    nxt = plan.next_after(sess.floor_target)
    if nxt != sess.floor_target and not quiet:
        print(f"  next run floor: {nxt}", flush=True)
    sess.floor_target = nxt


def _handle_page(
    sess: Session,
    page: mlgg.vision.states.Page,
    quiet: bool,
    on_event: EventFn | None = None,
    plan: mlgg.bot.floor_plan.FloorPlan | None = None,
) -> str:
    """处理单个页面，返回动作结果标记。

    "acted"  已执行一个推进动作
    "reset"  页面状态已重置（如重新登录），需要重新识别
    "stop"   需要人工介入，调用方应停止
    "wait"   只是等待，不算一次动作
    """
    emit = _make_emitter(on_event)

    # 战斗：SKIP 可点就点，不可点就等战斗自己打完进 VICTORY 页
    if page == mlgg.vision.states.Page.BATTLE:
        frame = sess.grab()
        if mlgg.bot.shop.skip_clickable(frame):
            if not quiet:
                print("  -> SKIP")
            sess.click_norm(*BATTLE_SKIP)
            time.sleep(0.8)
        else:
            if not quiet:
                print("  .. SKIP unavailable, wait battle end")
            time.sleep(1.2)
        return "wait"

    # 加载过场或被遮挡时只等待，不动作
    if page == mlgg.vision.states.Page.LOADING:
        if not quiet:
            print("  .. loading or occluded, waiting")
        time.sleep(0.8)
        return "wait"

    # 弹窗（每日登录、签到、公告、活动提示、重新登录、确认结束等）
    if page == mlgg.vision.states.Page.POPUP:
        frame = sess.grab()
        if mlgg.bot.boot.has_relogin_button(frame):
            # 「由于日期变更，需要重新登录」：点返回标题，然后重走启动流程
            print("  -> sign-in-again dialog, back to title and relogin", flush=True)
            sess.click_norm(*mlgg.bot.boot.RELOGIN_BTN)
            time.sleep(3.0)
            sess.hwnd, sess.rect, sess.offset = mlgg.bot.boot.boot_until_home()
            return "reset"
        # 「龙宫矿还有剩余，确定要结束吗？」：资源没花完绝不能点 OK，
        # 点了资源就被回收，等于白打。先点「取消」回到调装页继续花。
        ore = mlgg.bot.shop.read_resource(frame)
        if ore is not None and ore > 0 and mlgg.bot.popup.find_close_button(frame) is None:
            print(f"  -> ore left {ore}, click cancel back to shop", flush=True)
            sess.click_norm(*CONFIRM_CANCEL)
            time.sleep(1.5)
            return "acted"
        # 各类弹窗的关闭按钮位置不固定，用视觉检测找右上角的白色 X
        btn = mlgg.bot.popup.find_close_button(frame)
        if btn is None:
            # 不再点「右上角常见位置」兜底。那个坐标 (0.963, 0.055)
            # 在主界面上是设置齿轮：点它会打开设置菜单，菜单的 X 关掉后
            # 回到主界面又点齿轮，实测来回 13 轮以上。
            # 找不到 X 说明这一页大概根本不是弹窗，而是被误判的正常页面。
            if mlgg.bot.boot.has_bottom_nav(frame):
                print("  -> popup without X, click home as normal page", flush=True)
                sess.click_and_wait(mlgg.bot.boot.TAB_HOME, page)
                return "acted"
            print("  -> popup without X, wait reclassify", flush=True)
            time.sleep(1.0)
            return "wait"
        if not quiet:
            print(f"  -> close popup @ ({btn[0]:.3f}, {btn[1]:.3f})")
        sess.click_norm(*btn)
        time.sleep(1.2)
        return "acted"

    # 战败：点右下「下一步」回大厅。龙宫矿随本次探索一起作废，
    # 但必须把流程推下去，否则会一直停在战败页反复判同一页。
    if page == mlgg.vision.states.Page.DEFEAT:
        if not quiet:
            print("  -> defeated, next back to lobby")
        sess.click_and_wait(NEXT_STEP, page)
        return "acted"

    if page == mlgg.vision.states.Page.RELIC:
        if not quiet:
            print("  -> pick first relic")
        sess.click_and_wait(RELIC_FIRST_CARD, page)
        return "acted"

    # 召唤外援：用户要求不招募，点右下「离开」直接跳过。
    # 参考 MuvLuvAssist 的做法，外援三态（选属性 / 候选列表 / 确认）
    # 共用同一个离开坐标，不需要区分当前在哪一态。
    if page == mlgg.vision.states.Page.SUPPORT:
        if not quiet:
            print("  -> support page, click leave to skip")
        sess.click_and_wait(LEAVE_BTN, page)
        return "acted"

    # 迷宫中途商店：用户要求不消费，点「离开」直接走。
    # 龙宫矿是本次探索专属资源，但用户明确表示这里不花。
    if page == mlgg.vision.states.Page.MID_SHOP:
        if not quiet:
            print("  -> mid shop, click leave, no spend")
        sess.click_and_wait(LEAVE_BTN, page)
        return "acted"

    # 随机事件：必须选一个才能推进，选第一个。
    # 参考实现按优先级选（回血/增益优先），这里保持「总是第一个」的简单策略，
    # 与遗物选择一致，避免引入无法验证的偏好逻辑。
    if page == mlgg.vision.states.Page.EVENT:
        if not quiet:
            print("  -> random event, pick first option")
        sess.click_and_wait(EVENT_CHOICES[0], page)
        return "acted"
    if page == mlgg.vision.states.Page.ROUTE:
        if not quiet:
            print("  -> confirm route")
        sess.click_and_wait(ROUTE_CONFIRM, page)
        return "acted"
    if page == mlgg.vision.states.Page.VICTORY:
        if not quiet:
            print("  -> next")
        sess.click_and_wait(NEXT_STEP, page)
        return "acted"
    if page == mlgg.vision.states.Page.SHOP:
        # 探索结束的结算页。龙宫矿（右上角资源）必须花到 0 才能退出，
        # 否则退出时会被系统回收，等于白打。
        if not quiet:
            print("  -> shop settlement, buy per slot (skip marked)")
        sp = mlgg.bot.shop.Shop(sess)
        outcome = sp.drain()
        # drain 期间每次购买都会更新 sp.ore，GUI 靠它实时显示资源下降
        emit("shop", sp)

        if outcome == mlgg.bot.shop.UNKNOWN:
            # 连数值都读不到，无法判断是否花完。停下来让人看比猜着退出安全。
            print(
                "  cannot read ore value, stopped without finishing.\n"
                "  check OCR manually (top-right resource area).",
                flush=True,
            )
            return "stop"

        if outcome == mlgg.bot.shop.BLOCKED_ALL:
            # 所有购买位都买不动但资源还有剩。这一局仍要正常结束，
            # 否则已经投出去的部分也白花了；但之后不该再开新局。
            print(
                f"  all slots maxed or limited, ore left {sp.ore}.\n"
                "  more maze runs just waste time, stopping after this run.",
                flush=True,
            )
            sess.click_and_wait(mlgg.bot.shop.FINISH_BTN, page)
            _advance_floor(sess, plan, quiet)
            return "exhausted"

        print("  ore drained, click done to exit", flush=True)
        sess.click_norm(*mlgg.bot.shop.FINISH_BTN)
        time.sleep(1.5)
        # 完成可能触发「龙宫矿还有剩余，确定要结束吗」之类的确认弹窗
        page2, _ = sess.snapshot()
        if page2 == mlgg.vision.states.Page.POPUP:
            print("  exit confirm dialog, click OK", flush=True)
            sess.click_norm(*CONFIRM_OK)
            time.sleep(2.0)
        sess.wait_page_change(page)
        _advance_floor(sess, plan, quiet)
        return "acted"
    if page == mlgg.vision.states.Page.HOME:
        if not quiet:
            print("  -> bottom stage tab")
        sess.click_and_wait(TAB_STAGE, page)
        return "acted"
    if page == mlgg.vision.states.Page.STAGE_MENU:
        if not quiet:
            print("  -> maze entry")
        sess.click_and_wait(STAGE_MAZE_ENTRY, page)
        return "acted"
    if page == mlgg.vision.states.Page.MAZE_HOME:
        # 用户指定了层数计划时，先把「探索开始区域」切到目标层再进。
        # 切层失败（超出解锁范围等）就按当前显示的层打，不阻断流程。
        if plan is not None and plan.active and plan.start is not None:
            target = sess.floor_target if sess.floor_target is not None else plan.start
            current = mlgg.bot.maze.read_floor(sess.grab())
            if current != target:
                if not quiet:
                    print(f"  -> switch floor {current} -> {target}", flush=True)
                if not mlgg.bot.maze.select_floor(sess, target):
                    print(
                        f"  !! cannot switch to floor {target}, using {current}",
                        flush=True,
                    )
                    sess.floor_target = current
                else:
                    sess.floor_target = target
            else:
                sess.floor_target = target
        if not quiet:
            print("  -> explore prep")
        sess.click_and_wait(EXPLORE_PREPARE, page)
        return "acted"
    if page == mlgg.vision.states.Page.STAGE_PREP:
        if not quiet:
            print("  -> start explore")
        sess.click_and_wait(EXPLORE_START, page)
        return "acted"

    if not quiet:
        print("  -> unknown page, waiting")
    time.sleep(1.0)
    return "acted"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="自动探索循环")
    parser.add_argument("--max-cycles", type=int, default=60, help="最大动作轮次")
    parser.add_argument("--stall-limit", type=int, default=15, help="同页面最多轮询次数，超过判定卡死")
    parser.add_argument("--hours", type=float, default=0.0, help="按时间运行的小时数，0 表示只按轮次")
    parser.add_argument("--no-restart", action="store_true", help="游戏崩溃时不自动重启")
    parser.add_argument("--quiet", action="store_true", help="只输出关键事件")
    parser.add_argument("--floor", type=int, default=None, help="只打指定层")
    parser.add_argument(
        "--floor-range",
        type=int,
        nargs=2,
        metavar=("START", "END"),
        default=None,
        help="从 START 层打到 END 层，到顶后回到 START 循环",
    )
    args = parser.parse_args(argv)

    plan = None
    if args.floor is not None:
        plan = mlgg.bot.floor_plan.FloorPlan.single(args.floor)
    elif args.floor_range is not None:
        plan = mlgg.bot.floor_plan.FloorPlan.range_(*args.floor_range)
    if plan is not None:
        err = plan.validate()
        if err:
            parser.error(err)

    return run(
        args.max_cycles,
        args.stall_limit,
        args.quiet,
        max_hours=args.hours,
        restart_on_crash=not args.no_restart,
        plan=plan,
    )


if __name__ == "__main__":
    raise SystemExit(main())
