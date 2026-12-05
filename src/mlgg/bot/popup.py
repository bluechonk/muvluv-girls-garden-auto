"""弹窗清理：识别并关闭各类遮挡弹窗（公告、签到、活动提示等）。

不同弹窗的关闭按钮位置不固定（实测每日登录弹窗 X 在 0.967，
重新登录弹窗在 0.963，活动提示可能是别的形态），所以不能靠固定坐标。
改为视觉检测「右上角的白色叉形按钮」：X 是粗白线条组成的方框，
在深色圆角底上对比强烈，用白色像素密度 + 正方形包围盒就能稳定找到。
"""

from __future__ import annotations

import time

import mlgg.vision.detect
from mlgg.vision.detect import Frame
import mlgg.vision.states


def find_close_button(frame: Frame) -> tuple[float, float] | None:
    """在画面右上角找白色 X 关闭按钮，返回归一化中心坐标。

    实现在 states 里：classify 判弹窗要用同一个检测器，而 popup 又要用
    classify 判页面，放在这里会形成循环导入。这里只做转发。
    """
    return mlgg.vision.states.find_close_x(frame)


def _frame_signature(frame: Frame) -> int:
    """画面指纹：抽稀采样求像素和，用来判断「点了之后画面到底变没变」。

    不能用「页面类型是否相同」判断——弹窗是嵌套的。实测设置菜单关闭后
    露出底下的限时商店弹窗，两次都判成 POPUP，按类型判重会误以为
    「上一次点击没生效」，直接放弃清理，把没关完的弹窗留给主循环，
    然后主循环每次只关一层、立刻又被判成 POPUP，来回死循环。
    """
    total = 0
    for y in range(0, frame.height, 7):
        for x in range(0, frame.width, 7):
            r, g, b = frame.pixel(x, y)
            total += r + g + b
    return total


def dismiss_all(session, max_rounds: int = 10, verbose: bool = True) -> int:
    """反复关闭遮挡弹窗，直到画面回到可识别的正常页面。

    只在页面确实被判为 POPUP / UNKNOWN 时才动手。早期版本在正常页面上也
    找 X，结果迷宫探索页右上角的图标和提示条文字被当成 X，连点同一个位置
    10 次，一次也没关掉任何东西——那种空转比不清理更糟，会把点击浪费在
    无意义的位置上。

    判重靠画面指纹而不是页面类型：弹窗会嵌套（设置菜单 → 限时商店），
    两次都判 POPUP 但实际是两层不同的弹窗，按类型判重会提前放弃。
    只有画面真的没变化，才说明这次点击无效，立即停止。
    """
    import mlgg.core.input

    closed = 0
    last_sig: int | None = None
    for _ in range(max_rounds):
        frame = session.grab()
        page, _ = mlgg.vision.states.classify(frame)

        if page not in (mlgg.vision.states.Page.POPUP, mlgg.vision.states.Page.UNKNOWN):
            return closed

        sig = _frame_signature(frame)
        # 画面和上一次完全一样，说明上一次点击没生效，再点也没用
        if last_sig is not None and abs(sig - last_sig) < 5000:
            if verbose:
                print("    no screen change, stop cleanup", flush=True)
            return closed
        last_sig = sig

        btn = find_close_button(frame)
        if btn is None:
            # 找不到 X 就停手，不再点「右上角常见位置」兜底。
            # 实测那个位置 (0.963, 0.055) 在主界面上是设置齿轮：
            # 点它打开设置菜单，菜单的 X 关掉后回到主界面，又点齿轮，
            # 连续 13 轮死循环。没有可靠的 X 锚点说明这一页不该在这里关，
            # 交回主循环按页面类型处理。
            if verbose:
                print("    no X anchor, stop cleanup, hand to loop", flush=True)
            return closed
        if verbose:
            print(f"    close popup @ ({btn[0]:.3f}, {btn[1]:.3f})", flush=True)

        mlgg.core.input.click_norm_preserving_cursor(
            session.rect, btn[0], btn[1], hwnd=session.hwnd
        )
        time.sleep(1.2)
        closed += 1

    return closed
