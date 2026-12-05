"""启动游戏并推进到游戏主页。

启动链路：定位路径 → 拉起进程 → 等窗口出现 → 点过标题页 / 免责声明 / 登录弹窗。

标题页背景是会动的动画，整屏像素都在变（实测 3 帧差异率 0.43~0.92），
没有任何静态锚点可用，因此不能靠像素特征识别。这里改用行为策略：
识别不出已知页面时，点一下屏幕，用「点错也没损失」来换取鲁棒性。

标题页、免责声明页、每日登录弹窗都接受点击推进或有关闭按钮，
所以「未知就点中心」在启动阶段是安全且有效的。
"""

from __future__ import annotations

import time

import mlgg.vision.detect
from mlgg.vision.detect import Frame
import mlgg.core.window
import mlgg.bot.popup as popup_mod
import mlgg.core.input
import mlgg.vision.states
import mlgg.core.steam

# 标题页 / 免责声明页：点屏幕中央任意位置都能推进
CENTER = (0.5, 0.5)

# 弹窗右上角关闭按钮（每日登录奖励等）
POPUP_CLOSE = (0.963, 0.055)

# 「需要重新登录」弹窗的「返回标题界面」粉色按钮
RELOGIN_BTN = (0.499, 0.750)

# 战斗页右上角 SKIP 按钮
BATTLE_SKIP = (0.934, 0.0915)

# 底部导航「首页」tab（回主页）
TAB_HOME = (0.3518, 0.9522)


def has_bottom_nav(frame: Frame) -> bool:
    """底部是否有导航栏，用来判断当前是否已在游戏内界面。

    游戏内各页面底部都有一排圆角标签（首页/社团/剧情/关卡/...），
    该区域白色占比约 0.4 以上；加载过场和标题页没有这条栏。
    """
    import mlgg.vision.states

    return mlgg.vision.states.ratio(frame, 0.25, 0.90, 0.98, 1.0, mlgg.vision.states._is_white, 2) > 0.35

# 判断弹窗是否带粉色主按钮的区域（重新登录弹窗特征）
POPUP_BTN_ROI = (0.42, 0.72, 0.58, 0.78)

# 进入主页的标志页面。首页/关卡菜单/迷宫探索页都算「启动完成」，
# 后续导航由 auto_loop 按页面类型逐步推进。
# 战斗、遗物、路线这些也已经是在游戏内了，同样交回给 auto_loop，
# 不要让 boot 在启动阶段硬扛战斗——实测会在战斗页和加载页之间反复横跳，
# 最后点中央误入学员列表等无关页面。
HOME_PAGES = {
    mlgg.vision.states.Page.HOME,
    mlgg.vision.states.Page.STAGE_MENU,
    mlgg.vision.states.Page.MAZE_HOME,
    mlgg.vision.states.Page.STAGE_PREP,
    mlgg.vision.states.Page.SHOP,
    mlgg.vision.states.Page.BATTLE,
    mlgg.vision.states.Page.RELIC,
    mlgg.vision.states.Page.ROUTE,
    mlgg.vision.states.Page.VICTORY,
    # 迷宫途中分支页同样说明已在游戏内，交回 auto_loop 处理。
    # 不放进来的话启动阶段遇到外援/事件页会落到「未知就点中央」，
    # 在迷宫深处点中央可能误触其他入口。
    mlgg.vision.states.Page.SUPPORT,
    mlgg.vision.states.Page.EVENT,
    mlgg.vision.states.Page.MID_SHOP,
}

# 启动途中可能遇到的、需要按固定按钮推进的页面。
# 游戏可能停在上次的结算/选择页，光靠「点中央」推不动这些页。
KNOWN_ADVANCE = {
    mlgg.vision.states.Page.VICTORY: (0.9025, 0.929),   # 右下「下一步」
    mlgg.vision.states.Page.RELIC: (0.230, 0.492),      # 第一张遗物卡
    mlgg.vision.states.Page.ROUTE: (0.9094, 0.9139),    # 右下「路线选择」
    mlgg.vision.states.Page.BATTLE: None,               # 战斗不操作，等自动结束
    # 浅色三页的推进点：首页→关卡 tab，关卡菜单→迷宫探索入口，迷宫探索页→探索准备
    mlgg.vision.states.Page.HOME: (0.5876, 0.949),
    mlgg.vision.states.Page.STAGE_MENU: (0.891, 0.310),
    mlgg.vision.states.Page.MAZE_HOME: (0.8955, 0.8224),
}


def has_relogin_button(frame: Frame) -> bool:
    """是否为「需要重新登录」弹窗。

    必须同时满足两条，缺一条就会误判：

    1. 底部中央有粉色主按钮。
    2. OCR 读到「重新登录」「日期变更」之类的字样。

    早期只看粉色：实测设置菜单那个位置恰好有白色按钮，被当成粉色，
    于是循环去点「返回标题界面」，把好好的游戏踢回标题页。
    """
    x0, y0, x1, y1 = POPUP_BTN_ROI
    xa, ya = int(x0 * frame.width), int(y0 * frame.height)
    xb, yb = int(x1 * frame.width), int(y1 * frame.height)
    n = hit = 0
    for y in range(ya, yb + 1, 2):
        for x in range(xa, xb + 1, 2):
            n += 1
            r, g, b = frame.pixel(x, y)
            if r > 200 and g < 130 and b > 90 and (r - g) > 90:
                hit += 1
    if not (n > 0 and hit / n > 0.25):
        return False

    # 颜色只是快速排除，必须再读文字确认。读不到就当不是——
    # 误判成重新登录会把游戏踢回标题页，代价远大于漏判。
    try:
        import mlgg.vision.ocr

        texts = mlgg.vision.ocr.read_items(frame)
    except Exception:  # noqa: BLE001 - OCR 不可用时按否处理，避免误踢
        return False
    joined = "".join(t.text for t in texts)
    return any(k in joined for k in ("重新登录", "重新登入", "日期变更", "重新登陸"))


class BootError(RuntimeError):
    pass


def wait_window(timeout: float = 120.0, poll: float = 1.0) -> tuple[int, mlgg.core.input.ClientRect, tuple[int, int]]:
    """等游戏窗口出现，返回 (hwnd, 客户区矩形, 客户区偏移)。"""
    mlgg.core.window.set_dpi_awareness()
    deadline = time.time() + timeout
    while time.time() < deadline:
        pids = mlgg.core.window.find_pids(mlgg.core.window.DEFAULT_EXE)
        if pids:
            geo = mlgg.core.window.pick_game_window(mlgg.core.window.enum_windows(pids))
            if geo and geo.client_local["width"] > 0:
                rect = mlgg.core.input.ClientRect(
                    geo.client_origin["x"],
                    geo.client_origin["y"],
                    geo.client_local["width"],
                    geo.client_local["height"],
                )
                offset = (
                    geo.client_origin["x"] - geo.window["left"],
                    geo.client_origin["y"] - geo.window["top"],
                )
                return geo.hwnd, rect, offset
        time.sleep(poll)
    raise BootError(f"等待游戏窗口超时（{timeout}s）")


def grab(hwnd: int, rect: mlgg.core.input.ClientRect, offset: tuple[int, int]) -> Frame:
    return Frame.grab_window(rect, hwnd, offset)


def click(rect: mlgg.core.input.ClientRect, nx: float, ny: float) -> None:
    """点击。焦点由 boot_until_home 开头统一置前一次，不在这里反复切换。"""
    mlgg.core.input.click_norm_preserving_cursor(rect, nx, ny)


def boot_until_home(max_steps: int = 25, verbose: bool = True) -> tuple[int, mlgg.core.input.ClientRect, tuple[int, int]]:
    """启动游戏并一路推进到主页。已启动则跳过启动步骤。

    每一步都重新识别页面：认出主页就停；认出已知可操作的页面就按规则操作；
    认不出（标题页、免责声明、各类弹窗）就点屏幕中央，靠游戏自身的
    「点击推进」行为过关。

    开头置前一次是必要的：Unity 只认前台窗口的输入，而标题页必须点掉才能继续。
    这是整个流程里唯一主动改焦点的地方——启动阶段用户还没开始操作别的窗口，
    代价最小。进入主循环后不再动焦点，游戏不在前台就暂停等待。
    """
    if mlgg.core.steam.is_running():
        if verbose:
            print("game already running, skip launch")
    else:
        if verbose:
            print("launching game...")
        ok, msg = mlgg.core.steam.launch()
        if verbose:
            print(f"  {msg}")
        if not ok:
            raise BootError(msg)

    hwnd, rect, offset = wait_window()
    mlgg.core.window.activate(hwnd)
    if verbose:
        print(f"window ready HWND=0x{hwnd:08X} client {rect.width}x{rect.height}")

    # 窗口刚出现时可能还在黑屏加载，先给一点缓冲
    time.sleep(2.0)

    last_page = None
    same_count = 0
    for step in range(max_steps):
        page, feat = mlgg.vision.states.classify(grab(hwnd, rect, offset))

        if page in HOME_PAGES:
            if verbose:
                print(f"entered home page: {page.value}")
            return hwnd, rect, offset

        if page == last_page:
            same_count += 1
        else:
            same_count = 0
            last_page = page

        if verbose:
            print(f"  [{step:02d}] {page.value} (white={feat.full_white:.2f} center={feat.center_white:.2f}) -> click to advance")

        # 加载态：前几次耐心等，持续不动就当作静态白底页（免责声明等）去点击推进。
        # 免责声明页是白底带少量文字，full_white 在 0.93~0.97，会被判成加载态，
        # 但它其实需要点击才能过，光等是等不出来的。
        if page == mlgg.vision.states.Page.LOADING:
            if same_count < 2:
                time.sleep(1.5)
                continue
            if verbose:
                print("    loading stuck, treat as static page, click to advance")
            click(rect, *CENTER)
            time.sleep(1.8)
            continue

        # 弹窗：重新登录弹窗要点「返回标题界面」；普通弹窗点右上角关闭
        if page == mlgg.vision.states.Page.POPUP:
            frame = grab(hwnd, rect, offset)
            if has_relogin_button(frame):
                if verbose:
                    print("    sign-in-again dialog detected, back to title")
                click(rect, *RELOGIN_BTN)
                time.sleep(2.5)
            else:
                # 公告/签到/活动提示等弹窗形态各异，X 位置不固定，用视觉检测
                btn = popup_mod.find_close_button(frame)
                if btn is None:
                    # 兜底坐标 (0.963, 0.055) 只在启动阶段安全——标题页、
                    # 免责声明页点哪里都能推进。已经在游戏内时那个位置是
                    # 设置齿轮，点它会打开设置菜单，越关越多。
                    if has_bottom_nav(frame):
                        if verbose:
                            print("    popup without X and in-game, click home to avoid gear")
                        click(rect, *TAB_HOME)
                    else:
                        if verbose:
                            print("    popup without X, fallback top-right")
                        btn = POPUP_CLOSE
                        click(rect, *btn)
                else:
                    if verbose:
                        print(f"    close popup @ ({btn[0]:.3f}, {btn[1]:.3f})")
                    click(rect, *btn)
                time.sleep(1.2)
            continue

        # 结算/遗物/路线这些页有明确的推进按钮，点中央往往没反应
        if page in KNOWN_ADVANCE:
            target = KNOWN_ADVANCE[page]
            if target is None:
                # 战斗页：点 SKIP 直接跳结算，省下十几秒
                if verbose:
                    print("    in battle, click SKIP")
                click(rect, *BATTLE_SKIP)
                time.sleep(1.2)
                continue
            if verbose:
                print(f"    {page.value} page, click advance button")
            click(rect, *target)
            time.sleep(1.8)
            continue

        # 未知页面：如果底部有导航栏（说明已经在游戏内），点「首页」回主页，
        # 而不是乱点中央——实测点中央会误触各种入口（学员、道具、招募等）。
        if page in (mlgg.vision.states.Page.UNKNOWN, mlgg.vision.states.Page.LOADING) and same_count >= 2:
            frame = grab(hwnd, rect, offset)
            if has_bottom_nav(frame):
                if verbose:
                    print("    in-game, click bottom home to return")
                click(rect, *TAB_HOME)
                time.sleep(1.8)
                same_count = 0
                continue
            if verbose:
                print("    loading stuck, treat as static page, click to advance")
            click(rect, *CENTER)
            time.sleep(1.8)
            same_count = 0
            continue

        click(rect, *CENTER)
        time.sleep(1.8)

        # 连续多次点不动，可能还有别的弹窗挡住，补一次关闭
        if same_count >= 3:
            # 优先用视觉检测到的 X。兜底坐标 (0.963, 0.055) 在游戏内是设置齿轮，
            # 只有启动阶段（标题页、免责声明）点那里才安全。
            btn = popup_mod.find_close_button(grab(hwnd, rect, offset))
            if btn is None:
                if verbose:
                    print("    center click ineffective, no X, fallback top-right")
                btn = POPUP_CLOSE
            elif verbose:
                print(f"    center click ineffective, close popup @ ({btn[0]:.3f}, {btn[1]:.3f})")
            click(rect, *btn)
            time.sleep(1.2)
            same_count = 0

    raise BootError(f"{max_steps} 步内未进入主页")


def restart(verbose: bool = True) -> tuple[int, mlgg.core.input.ClientRect, tuple[int, int]]:
    """杀掉游戏进程、重新启动、推进到主页。

    游戏会卡在 LOADING 转圈不动，这时任何点击都没有响应、识别结果永远是同一页，
    程序层面无解。实测迷宫探索页连点二十多次「探索准备」画面不变，
    只有重启进程才能恢复。

    杀之前不在游戏内做任何操作，也不等存档——卡死状态下等多久都不会变。
    杀完留 3 秒再 launch：进程刚消失时 Steam 可能还在收尾，立刻启动会被忽略。
    """
    if verbose:
        print("  restart game: killing process", flush=True)
    if mlgg.core.steam.is_running() and not mlgg.core.steam.kill():
        raise BootError("游戏进程无法结束")
    time.sleep(3.0)

    if verbose:
        print("  restart game: relaunching", flush=True)
    ok, msg = mlgg.core.steam.launch()
    if verbose:
        print(f"    {msg}", flush=True)
    if not ok:
        raise BootError(msg)
    return boot_until_home(verbose=verbose)


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="启动游戏并推进到主页")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    hwnd, rect, offset = boot_until_home(verbose=not args.quiet)
    print(f"ready HWND=0x{hwnd:08X} client {rect.width}x{rect.height}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
