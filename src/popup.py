"""弹窗清理：识别并关闭各类遮挡弹窗（公告、签到、活动提示等）。

不同弹窗的关闭按钮位置不固定（实测每日登录弹窗 X 在 0.967，
重新登录弹窗在 0.963，活动提示可能是别的形态），所以不能靠固定坐标。
改为视觉检测「右上角的白色叉形按钮」：X 是粗白线条组成的方框，
在深色圆角底上对比强烈，用白色像素密度 + 正方形包围盒就能稳定找到。
"""

from __future__ import annotations

import time

import detect
import states


def _looks_like_x(mask: bytearray, W: int, x0: int, y0: int, w: int, h: int) -> bool:
    """判断包围盒内是否是 X 形。

    X 的关键特征：两条对角线上的白像素明显多于同一行的平均水平。
    首页的礼物图标、调装页的白色文字都过不了这一关——
    它们的白像素分布是横向成片的，对角线没有优势。
    """
    diag_a = diag_b = total = 0
    for i in range(min(w, h)):
        # 主对角线
        if mask[(y0 + i) * W + (x0 + i)]:
            diag_a += 1
        # 副对角线
        if mask[(y0 + i) * W + (x0 + w - 1 - i)]:
            diag_b += 1
    for yy in range(h):
        for xx in range(w):
            if mask[(y0 + yy) * W + (x0 + xx)]:
                total += 1
    if total == 0:
        return False
    # 两条对角线都要有足够覆盖，且对角线像素占总量比例不能太低
    diag_ratio = (diag_a + diag_b) / total
    return diag_a >= min(w, h) * 0.5 and diag_b >= min(w, h) * 0.5 and diag_ratio > 0.25


def find_close_button(frame: detect.Frame) -> tuple[float, float] | None:
    """在画面右上角找白色 X 关闭按钮，返回归一化中心坐标。

    只扫右上角，避免误认其他白色图标。

    这个检测器目前的可靠度有限：实测现有 121 张截图里没有一张能在
    右上角找到真正的 X（扫描出来全是顶部资源条和图标区）。所以判据
    设得很严——宁可返回 None 让调用方走固定坐标兜底，也不能乱报一个
    位置出来。弹窗形态各异，误报一次就会把点击浪费在无意义的地方。
    """
    W, H = frame.width, frame.height
    xa, ya = int(0.88 * W), int(0.01 * H)
    xb, yb = W - 1, int(0.15 * H)

    mask = bytearray(W * H)
    for y in range(ya, yb + 1):
        base = y * W
        for x in range(xa, xb + 1):
            r, g, b = frame.pixel(x, y)
            if r > 210 and g > 210 and b > 210:
                mask[base + x] = 1

    size = 40  # X 实测边长约 40px
    best: tuple[int, int, int] | None = None  # (score, cx, cy)
    step = 4
    for cy in range(ya + size // 2, yb - size // 2, step):
        for cx in range(xa + size // 2, xb - size // 2, step):
            score = _x_score(mask, W, cx, cy, size)
            if score > 0 and (best is None or score > best[0]):
                best = (score, cx, cy)

    if best is None:
        return None
    score, cx, cy = best
    # 必须接近满分才认：X 的两条臂应该几乎连续不断
    if score < 95:
        return None
    return (cx / (W - 1), cy / (H - 1))


def _x_score(mask: bytearray, W: int, cx: int, cy: int, size: int) -> int:
    """给以 (cx,cy) 为中心、边长 size 的窗口打 X 形匹配分。

    X 由两条粗对角线组成，每条臂约 4px 宽。做法是沿两条对角线各采样，
    统计「该点或其左右 ±2px 内有白像素」的比例——这样能容忍臂的粗细
    和 1~2px 的中心偏移，又不会被实心方块蒙混（实心块覆盖率虽高，
    但四个角落也是白的，用「四角白度」反向扣分）。

    返回 0~100 的百分比分数。
    """
    half = size // 2
    hits = total = 0
    # 连续段统计：记下对角线上最长的连续命中长度
    best_run = run = 0
    for i in range(-half, half + 1):
        for sign in (1, -1):
            x = cx + i * sign
            y = cy + i
            total += 1
            # 臂宽容忍 ±1px。放到 ±2 时，提示条里的白色文字也能凑出
            # 高覆盖率——实测误报成 X，连点同一位置 10 次都没关掉任何东西。
            found = False
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    ny, nx = y + dy, x + dx
                    if 0 <= ny < len(mask) // W and 0 <= nx < W and mask[ny * W + nx]:
                        found = True
            if found:
                hits += 1
                run += 1
                best_run = max(best_run, run)
            else:
                run = 0
    if total == 0:
        return 0
    diag_ratio = hits / total

    # 四角白度：X 的四角是空的，实心图标四角是白的
    corner_hits = 0
    for sx in (-1, 1):
        for sy in (-1, 1):
            x = cx + sx * half
            y = cy + sy * half
            if 0 <= x < W and 0 <= y < len(mask) // W and mask[y * W + x]:
                corner_hits += 1

    # 连续段至少覆盖对角线的 60%：X 的两条臂是连续的，
    # 散落文字的最长连续段通常不到 30%
    if diag_ratio < 0.80 or best_run < size * 0.6 or corner_hits > 1:
        return 0
    return int(diag_ratio * 100)


def dismiss_all(session, max_rounds: int = 6, verbose: bool = True) -> int:
    """反复关闭遮挡弹窗，直到画面回到可识别的正常页面。

    只在页面确实被判为 POPUP / UNKNOWN 时才动手。早期版本在正常页面上也
    找 X，结果迷宫探索页右上角的图标和提示条文字被当成 X，连点同一个位置
    10 次，一次也没关掉任何东西——那种空转比不清理更糟，会把点击浪费在
    无意义的位置上。

    每次点击后重新识别：画面没变就说明这一点没用，立即停止，不硬撑到
    max_rounds。
    """
    import rpa_core

    closed = 0
    last_page: states.Page | None = None
    for _ in range(max_rounds):
        frame = session.grab()
        page, _ = states.classify(frame)

        if page not in (states.Page.POPUP, states.Page.UNKNOWN):
            return closed

        # 连续两次判成同一个弹窗，说明上一次点击没生效，再点也没用
        if page == last_page:
            if verbose:
                print(f"    弹窗未关闭（{page.value} 未变），停止清理", flush=True)
            return closed
        last_page = page

        btn = find_close_button(frame)
        if btn is None:
            # 找不到视觉锚点就点右上角常见位置。这一步只在已经确认是弹窗时
            # 才做，不会误伤正常页面。
            btn = (0.963, 0.055)
            if verbose:
                print("    弹窗未找到 X，点右上角兜底", flush=True)
        elif verbose:
            print(f"    关闭弹窗 @ ({btn[0]:.3f}, {btn[1]:.3f})", flush=True)

        rpa_core.click_norm_preserving_cursor(session.rect, btn[0], btn[1])
        time.sleep(1.2)
        closed += 1

    return closed
