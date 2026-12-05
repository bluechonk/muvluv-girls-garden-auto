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
import time

import boot
import detect
import game_window
import popup
import rpa_core
import shop
import states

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
POPUP_CLOSE = (0.963, 0.055)
# 「确定要结束吗」类确认弹窗的 OK 按钮
CONFIRM_OK = (0.576, 0.765)
# 同类弹窗的「取消」按钮（左半边），资源未花完时点它回到调装页
CONFIRM_CANCEL = (0.408, 0.765)
# 战斗页右上角 SKIP 按钮。战斗全自动十余秒结束，点了能立刻跳到结算，
# 所以一检测到战斗就要点，不能等。
BATTLE_SKIP = (0.934, 0.0915)

# 等待页面切换的超时与轮询间隔
POLL_INTERVAL = 0.4
ACTION_TIMEOUT = 6.0


class Session:
    def __init__(self, activate: bool = True, yield_to_user: bool = True, autostart: bool = True):
        game_window.set_dpi_awareness()
        self.activate = activate
        # 用户在用鼠标时暂停自动点击，避免互相打架
        self.yield_to_user = yield_to_user
        self.guard = rpa_core.UserActivityGuard() if yield_to_user else None
        self.hwnd = 0
        self.rect: rpa_core.ClientRect | None = None
        # 客户区相对窗口左上角的偏移，PrintWindow 裁切时用
        self.offset = (0, 0)
        if autostart:
            # 交给 boot 负责拉起进程、过标题页/免责声明/弹窗，直到主页
            self.hwnd, self.rect, self.offset = boot.boot_until_home()
        else:
            self.refresh_window()

    def refresh_window(self) -> None:
        pids = game_window.find_pids(game_window.DEFAULT_EXE)
        if not pids:
            raise SystemExit("未找到游戏进程")
        geo = game_window.pick_game_window(game_window.enum_windows(pids))
        if geo is None:
            raise SystemExit("未找到游戏窗口")
        self.hwnd = geo.hwnd
        self.rect = rpa_core.ClientRect(
            geo.client_origin["x"],
            geo.client_origin["y"],
            geo.client_local["width"],
            geo.client_local["height"],
        )
        self.offset = (
            geo.client_origin["x"] - geo.window["left"],
            geo.client_origin["y"] - geo.window["top"],
        )

    def ensure_foreground(self) -> None:
        """截图前确保游戏在前台。

        已废弃：现在截图走 PrintWindow，不需要窗口在前台；点击也不要求前台。
        保留空实现只为兼容旧调用点。
        """

    def grab(self) -> detect.Frame:
        # PrintWindow 截图：窗口被遮挡、不在前台都能拿到内容，不打断用户
        return detect.Frame.grab_window(self.rect, self.hwnd, self.offset)

    def snapshot(self) -> tuple[states.Page, states.Features]:
        return states.classify(self.grab())

    def click_norm(self, nx: float, ny: float) -> None:
        # 用户在用鼠标时先让行，避免抢用户的输入
        if self.guard is not None and not self.guard.wait_until_idle(timeout=8.0):
            print("  用户持续操作鼠标，跳过本次点击", flush=True)
            return
        # 统一走光标还原版：点完立刻把光标放回原位，不打断用户操作鼠标
        rpa_core.click_norm_preserving_cursor(self.rect, nx, ny)

    def click_norm_plain(self, nx: float, ny: float) -> None:
        """会移动真实光标的版本，仅用于需要人工确认的场景。"""
        rpa_core.click_norm(self.rect, nx, ny)

    def click_norm_preserve(self, nx: float, ny: float) -> None:
        rpa_core.click_norm_preserving_cursor(self.rect, nx, ny)

    def wait_page_change(self, current: states.Page, timeout: float = ACTION_TIMEOUT) -> states.Page | None:
        """轮询直到页面不再等于 current，超时返回 None。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(POLL_INTERVAL)
            page, _ = self.snapshot()
            if page != current:
                return page
        return None

    def try_points(self, points: list[tuple[float, float]], current: states.Page, label: str = "") -> bool:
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
                    print(f"    [{label}] 候选点 {i + 1}/{len(points)} 生效", flush=True)
                return True
        return False


def describe(page: states.Page) -> str:
    return {
        states.Page.BATTLE: "战斗中",
        states.Page.RELIC: "遗物选择",
        states.Page.ROUTE: "路线选择",
        states.Page.VICTORY: "战斗结算",
        states.Page.HOME: "游戏首页",
        states.Page.STAGE_MENU: "关卡菜单",
        states.Page.MAZE_HOME: "迷宫探索",
        states.Page.STAGE_PREP: "关卡准备",
        states.Page.SHOP: "调装（探索结算）",
        states.Page.POPUP: "弹窗",
        states.Page.LOADING: "加载中/被遮挡",
        states.Page.UNKNOWN: "未知页面",
    }[page]


def run(max_cycles: int, stall_limit: int, quiet: bool) -> int:
    sess = Session()
    last_page: states.Page | None = None
    same_count = 0
    cycles = 0

    # 进游戏后可能挂着公告、签到、活动提示等各种弹窗，先把它们全关掉，
    # 否则后续识别和点击都会被遮挡层干扰。
    if not quiet:
        print("清理启动弹窗...")
    closed = popup.dismiss_all(sess, verbose=not quiet)
    if not quiet:
        print(f"  关闭 {closed} 个弹窗")

    if not quiet:
        print(f"窗口客户区 {sess.rect.width}x{sess.rect.height} @ ({sess.rect.x},{sess.rect.y})")

    while cycles < max_cycles:
        page, feat = sess.snapshot()

        if page != last_page:
            if not quiet:
                print(
                    f"[{cycles:02d}] {describe(page)}  "
                    f"(ui_blue={feat.top_ui_blue:.2f} dark={feat.top_dark_blue:.2f} "
                    f"white={feat.top_white:.2f} pink={feat.bottom_pink:.2f})"
                )
            same_count = 0
            last_page = page
        else:
            same_count += 1

        # 战斗：SKIP 可点就点，不可点就等战斗自己打完进 VICTORY 页。
        # 战斗全自动十余秒结束，能跳过就省十几秒；跳不了也不能干等，
        # 要持续轮询等 VICTORY 出现，再由下一步分支点右下角按钮。
        if page == states.Page.BATTLE:
            frame = sess.grab()
            if shop.skip_clickable(frame):
                if not quiet:
                    print("  -> SKIP")
                sess.click_norm(*BATTLE_SKIP)
                time.sleep(0.8)
            else:
                if not quiet:
                    print("  .. SKIP 不可点，等战斗结束")
                time.sleep(1.2)
            continue

        # 加载过场或被遮挡时只等待，不动作
        if page == states.Page.LOADING:
            if not quiet:
                print("  .. 加载中或被遮挡，等待")
            time.sleep(0.8)
            continue

        # 弹窗（每日登录、签到、公告、活动提示、重新登录等）
        if page == states.Page.POPUP:
            frame = sess.grab()
            if boot.has_relogin_button(frame):
                # 「由于日期变更，需要重新登录」：点返回标题，然后重走启动流程
                print("  -> 检测到重新登录弹窗，返回标题并重新登录", flush=True)
                sess.click_norm(*boot.RELOGIN_BTN)
                time.sleep(3.0)
                sess.hwnd, sess.rect, sess.offset = boot.boot_until_home()
                last_page = None
                same_count = 0
                continue
            # 「龙宫矿还有剩余，确定要结束吗？」：资源没花完绝不能点 OK，
            # 点了资源就被回收，等于白打。先点「取消」回到调装页继续花。
            ore = shop.read_resource(frame)
            if ore is not None and ore > 0 and popup.find_close_button(frame) is None:
                print(f"  -> 资源还剩 {ore}，点「取消」回到调装页继续花", flush=True)
                sess.click_norm(*CONFIRM_CANCEL)
                time.sleep(1.5)
                continue
            # 各类弹窗的关闭按钮位置不固定，用视觉检测找右上角的白色 X
            btn = popup.find_close_button(frame)
            if btn is None:
                # 找不到 X 就点右上角常见位置兜底
                btn = POPUP_CLOSE
            if not quiet:
                print(f"  -> 关闭弹窗 @ ({btn[0]:.3f}, {btn[1]:.3f})")
            sess.click_norm(*btn)
            time.sleep(1.2)
            continue

        # 非战斗页面长时间不变，视为卡死
        if same_count > stall_limit:
            print(f"卡死：停留在 {describe(page)} 超过 {stall_limit} 次轮询，退出", flush=True)
            return 2

        if page == states.Page.RELIC:
            if not quiet:
                print("  -> 选第一张遗物")
            sess.click_norm(*RELIC_FIRST_CARD)
            sess.wait_page_change(page)
            cycles += 1
        elif page == states.Page.ROUTE:
            if not quiet:
                print("  -> 确认路线")
            sess.click_norm(*ROUTE_CONFIRM)
            sess.wait_page_change(page)
            cycles += 1
        elif page == states.Page.VICTORY:
            if not quiet:
                print("  -> 下一步")
            sess.click_norm(*NEXT_STEP)
            sess.wait_page_change(page)
            cycles += 1
        elif page == states.Page.SHOP:
            # 探索结束的结算页。龙宫矿（右上角资源）必须花到 0 才能退出，
            # 否则退出时会被系统回收，等于白打。
            if not quiet:
                print("  -> 调装结算，开始花光龙宫矿")
            sp = shop.Shop(sess)
            drained = sp.drain()
            if drained:
                print("  龙宫矿已归零，点完成退出探索", flush=True)
                sess.click_norm(*shop.FINISH_BTN)
                time.sleep(1.5)
                # 完成可能触发「龙宫矿还有剩余，确定要结束吗」之类的确认弹窗
                page2, _ = sess.snapshot()
                if page2 == states.Page.POPUP:
                    print("  出现结束确认弹窗，点 OK", flush=True)
                    sess.click_norm(*CONFIRM_OK)
                    time.sleep(2.0)
                sess.wait_page_change(page)
            else:
                # 资源没花完就退出会白打，这里必须停下来让人处理
                print(
                    "  龙宫矿仍有剩余且无法继续消耗，已停止且不点完成。\n"
                    "  请人工检查购买额度/素材，或手动花完后再退出探索。",
                    flush=True,
                )
                return 3
            cycles += 1
        elif page == states.Page.HOME:
            # 游戏首页：点底部「关卡」tab 进关卡菜单
            if not quiet:
                print("  -> 底部「关卡」tab")
            sess.click_norm(*TAB_STAGE)
            time.sleep(1.8)
            cycles += 1
        elif page == states.Page.STAGE_MENU:
            # 关卡菜单：点右上「迷宫探索」入口卡片
            if not quiet:
                print("  -> 迷宫探索入口")
            sess.click_norm(*STAGE_MAZE_ENTRY)
            time.sleep(2.5)
            cycles += 1
        elif page == states.Page.MAZE_HOME:
            # 迷宫探索页：点右下「探索准备」进关卡准备
            if not quiet:
                print("  -> 探索准备")
            sess.click_norm(*EXPLORE_PREPARE)
            sess.wait_page_change(page)
            cycles += 1
        elif page == states.Page.STAGE_PREP:
            # 关卡准备页：点「探索」开始战斗
            if not quiet:
                print("  -> 开始探索")
            sess.click_norm(*EXPLORE_START)
            sess.wait_page_change(page)
            cycles += 1
        else:
            if not quiet:
                print("  -> 未知页面，等待")
            time.sleep(1.0)
            cycles += 1

    print(f"达到轮次上限 {max_cycles}，退出", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="自动探索循环")
    parser.add_argument("--max-cycles", type=int, default=60, help="最大动作轮次")
    parser.add_argument("--stall-limit", type=int, default=15, help="同页面最多轮询次数，超过判定卡死")
    parser.add_argument("--quiet", action="store_true", help="只输出关键事件")
    args = parser.parse_args(argv)
    return run(args.max_cycles, args.stall_limit, args.quiet)


if __name__ == "__main__":
    raise SystemExit(main())
