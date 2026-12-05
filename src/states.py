"""页面状态识别：只看颜色区域占比，不依赖 OCR 与模板。

设计依据来自对 8 张实测截图的特征统计（见 .tmp/analyze_states*.py）：
  页面        右上UI蓝  顶带暗蓝  顶带白   右下粉
  战斗         0.42     0.87    0.013    0.001
  路线选择      0.02     0.60~0.64 0.07   0.266
  遗物选择      0.00     0.69    0.036    0.000
  迷宫探索      0.09     0.00    0.186    0.003
  关卡准备      0.08     0.00    0.219    0.274
  VICTORY      0.00     0.00    0.501    0.281

判别顺序按特征强度从强到弱，先判最容易区分的，避免边界模糊导致误判。
颜色一律用色相+饱和度+亮度，不用固定 RGB：战斗场景光照会让 SKIP 按钮从
(108,191,235) 变到 (13,140,196)，写死 RGB 必然失效。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from detect import Frame


class Page(str, Enum):
    BATTLE = "battle"
    RELIC = "relic"
    ROUTE = "route"
    VICTORY = "victory"
    # 原来笼统归为 maze_home 的三个页面，靠左上角标题区分：
    #   游戏首页（无标题，有「指挥官 RANK」）
    #   关卡菜单（标题「关卡」，含主线关卡/迷宫探索/模拟战斗等入口）
    #   迷宫探索页（标题「迷宫探索」，含区域选择与「探索准备」）
    HOME = "home"
    STAGE_MENU = "stage_menu"
    MAZE_HOME = "maze_home"
    STAGE_PREP = "stage_prep"
    SHOP = "shop"
    POPUP = "popup"
    LOADING = "loading"
    UNKNOWN = "unknown"


# 左上角标题区域（归一化），各页面标题文字在此
TITLE_ROI = (0.03, 0.01, 0.35, 0.09)


def read_title(frame: Frame) -> str:
    """OCR 读左上角标题，返回拼接后的文本。

    颜色特征分不清首页/关卡菜单/迷宫探索页——三者都是浅色顶栏、无暗蓝、
    左下角区域特征重叠（首页左侧广告还是轮播的，占比在 0.32~0.42 浮动）。
    标题文字是最稳的判据：迷宫探索页写「迷宫探索」、关卡菜单写「关卡」、
    首页没有标题但有「指挥官 RANK」。
    """
    try:
        import ocr

        return "".join(ocr.read_text(frame, TITLE_ROI))
    except Exception:
        return ""


def classify_light_page(frame: Frame) -> Page:
    """浅色顶栏页面的细分：首页 / 关卡菜单 / 迷宫探索页。

    标题优先；标题读不到时退回首页特征（指挥官 RANK）判断，
    再不行归 MAZE_HOME——那是导航链路的终点，误判影响最小。
    """
    title = read_title(frame)
    if "迷宫探索" in title:
        return Page.MAZE_HOME
    if "关卡" in title:
        return Page.STAGE_MENU
    if "指挥官" in title or "RANK" in title:
        return Page.HOME
    # 标题读不出时，用底部导航栏判断是否为首页（首页有 8 个 tab）
    return Page.MAZE_HOME


def hsv(r: int, g: int, b: int) -> tuple[float, float, float]:
    mx, mn = max(r, g, b), min(r, g, b)
    d = mx - mn
    if d == 0:
        h = 0.0
    elif mx == r:
        h = (60 * ((g - b) / d)) % 360
    elif mx == g:
        h = 60 * ((b - r) / d) + 120
    else:
        h = 60 * ((r - g) / d) + 240
    return h, (0.0 if mx == 0 else d / mx), mx / 255


def _is_ui_blue(r: int, g: int, b: int) -> bool:
    """UI 蓝：SKIP/x3 这类按钮的青色。"""
    h, s, v = hsv(r, g, b)
    return 180 <= h <= 220 and s > 0.45 and v > 0.55


def _is_pink(r: int, g: int, b: int) -> bool:
    return r > 200 and g < 120 and 60 < b < 190 and (r - g) > 90


def _is_dark_blue(r: int, g: int, b: int) -> bool:
    return b > 60 and r < 70 and g < 70 and (b - r) > 30


def _is_white(r: int, g: int, b: int) -> bool:
    return r > 200 and g > 200 and b > 200


def ratio(frame: Frame, x0: float, y0: float, x1: float, y1: float, pred, step: int = 3) -> float:
    """区域内满足条件的像素占比。step 抽稀以控制耗时。"""
    xa, ya = int(x0 * frame.width), int(y0 * frame.height)
    xb, yb = min(int(x1 * frame.width), frame.width - 1), min(int(y1 * frame.height), frame.height - 1)
    n = hit = 0
    for y in range(ya, yb + 1, step):
        for x in range(xa, xb + 1, step):
            n += 1
            if pred(*frame.pixel(x, y)):
                hit += 1
    return hit / n if n else 0.0


@dataclass
class Features:
    top_ui_blue: float
    top_dark_blue: float
    top_white: float
    bottom_pink: float
    full_white: float
    left_tab: float
    finish_btn: float
    center_white: float
    left_band: int
    title_bar: float
    nav_bar: float
    dialog_bar: float
    dialog_btn: float


def left_band_count(frame: Frame) -> int:
    """统计左侧 tab 列区域的蓝色横向色带数。

    调装页左侧是 4 个独立 tab，每个 tab 的上下描边都会形成一条色带，
    实测 10~12 条；游戏首页左侧是整块轮播广告位，只有 2~5 条。
    这个差异比单纯统计蓝色占比稳得多——广告图内容会变，占比在 0.32~0.42 间浮动。
    """
    W, H = frame.width, frame.height
    xa, xb = int(0.005 * W), int(0.125 * W)
    bands = 0
    prev = False
    for y in range(int(0.20 * H), int(0.75 * H)):
        cnt = 0
        for x in range(xa, xb, 2):
            if _is_ui_blue(*frame.pixel(x, y)):
                cnt += 1
        cur = cnt > 3
        if cur and not prev:
            bands += 1
        prev = cur
    return bands


def features(frame: Frame) -> Features:
    return Features(
        top_ui_blue=ratio(frame, 0.86, 0.04, 1.0, 0.14, _is_ui_blue, 1),
        top_dark_blue=ratio(frame, 0.0, 0.0, 1.0, 0.18, _is_dark_blue),
        top_white=ratio(frame, 0.0, 0.0, 1.0, 0.09, _is_white, 2),
        bottom_pink=ratio(frame, 0.78, 0.86, 1.0, 1.0, _is_pink, 2),
        full_white=ratio(frame, 0.0, 0.0, 1.0, 1.0, _is_white, 6),
        left_tab=ratio(frame, 0.005, 0.25, 0.125, 0.72, _is_ui_blue, 2),
        finish_btn=ratio(frame, 0.82, 0.90, 0.99, 0.96, _is_white, 2),
        # 中央大片白：各类弹窗（每日登录、重新登录提示）的特征，主页中央不会是白
        center_white=ratio(frame, 0.13, 0.05, 0.87, 0.92, _is_white, 3),
        left_band=left_band_count(frame),
        # 左上标题栏与底部导航栏的白色占比。有 UI 框架的页面（首页、关卡、弹窗）
        # 两者都明显非零；加载过场插画是整屏立绘，这两个区域几乎没有白。
        title_bar=ratio(frame, 0.02, 0.005, 0.30, 0.09, _is_white, 2),
        nav_bar=ratio(frame, 0.25, 0.90, 0.98, 1.0, _is_white, 2),
        # 「确认」类弹窗：顶部蓝色标题条 + 底部粉色主按钮。
        # 这类弹窗盖住底层页面后没有标题栏和导航栏，会被误判成加载插画，
        # 导致循环只等待不处理，实测卡了 15 次轮询。
        dialog_bar=ratio(frame, 0.24, 0.19, 0.76, 0.28, _is_ui_blue, 2),
        dialog_btn=ratio(frame, 0.52, 0.74, 0.68, 0.80, _is_pink, 2),
    )


def classify(frame: Frame) -> tuple[Page, Features]:
    """判定当前页面。阈值取自实测语料，留足间隔避免临界抖动。

    颜色特征先跑一遍，能定的直接返回；定不下来（暗蓝底、且不在已知暗蓝页的
    判别区间）时再用 OCR 读右上角 TURN 回合数确认是否战斗。
    """
    f = features(frame)

    # 整屏几乎全白：加载过场，或窗口被白色界面遮挡。必须单独判，否则会误判成探索页
    if f.full_white > 0.85:
        return Page.LOADING, f

    # 「确认」类弹窗：顶部蓝条 + 底部粉色主按钮。
    # 必须排在加载插画判断之前——这类弹窗盖住底层页面后没有标题栏和导航栏，
    # 会被加载插画判据吃掉，导致循环只等待不处理（实测卡住 15 次轮询）。
    if f.dialog_bar > 0.5 and f.dialog_btn > 0.3:
        return Page.POPUP, f

    # 加载过场插画：整屏角色立绘，没有 UI 框架。
    # 这类画面中央白度可能很高（浅色立绘），会被误判成弹窗，
    # 但它没有左上标题栏、也没有底部导航栏，靠这两点区分。
    # 注意必须排在暗蓝页判断之后：战斗/路线/遗物同样没有浅色 UI 框架，
    # 放在前面会把它们全吞成加载态。
    if f.title_bar < 0.08 and f.nav_bar < 0.25 and f.top_dark_blue < 0.15:
        return Page.LOADING, f

    # VICTORY 结算动画：中央白、右下整片白，但粉色大字还没浮现。
    # 这一帧不适合任何操作，归为加载态让循环等待
    if f.center_white > 0.55 and f.finish_btn > 0.8 and f.bottom_pink < 0.10:
        return Page.LOADING, f

    # 战斗：右上角 SKIP 按钮的 UI 蓝占比高。这只是快速通道——战斗场景光照
    # 会让 SKIP 从亮青变深青，占比在 0.35~0.54 波动，光靠它会有漏判
    if f.top_ui_blue > 0.25:
        return Page.BATTLE, f

    # VICTORY：大面积白底 + 顶部粉色大字
    if f.top_white > 0.35 and f.bottom_pink > 0.15:
        return Page.VICTORY, f

    # 调装页：左侧 tab 列的蓝色色带数高（实测 10~12）+ 右下「完成」按钮 + 中央白色内容区。
    # 三个条件缺一不可：
    #   - 游戏首页左侧是整块轮播广告位，色带只有 2~5
    #   - 关卡页左侧大图边框也能凑出 7 条色带，但中央是彩色插画（cw≈0.23）
    #   - 调装页中央是白色商品列表（cw≈0.52）
    if f.left_band >= 8 and f.finish_btn > 0.5 and f.center_white > 0.4:
        return Page.SHOP, f

    # 弹窗：中央大片白、底部无粉色主按钮、右下也不是纯白。
    # VICTORY 结算页的动画阶段中央同样很白，但右下角会先整片变白（finish_btn≈1.0），
    # 弹窗右下则保留背景内容（finish_btn≈0.3）。靠这一点避免把结算动画当成弹窗。
    if f.center_white > 0.45 and f.bottom_pink < 0.10 and f.finish_btn < 0.8:
        return Page.POPUP, f

    # 暗蓝底：战斗、遗物、路线三者都落在这里。先用颜色粗分，
    # 但战斗页会因光照混进遗物/路线的特征区间，所以这一档统一交给 OCR 复核。
    if f.top_dark_blue >= 0.25:
        # 路线选择右下有粉色确认按钮，遗物选择没有
        guess = Page.ROUTE if f.bottom_pink > 0.15 else Page.RELIC
        try:
            import ocr

            if ocr.is_battle(frame):
                return Page.BATTLE, f
        except Exception:
            # OCR 不可用时退回颜色判断，宁可漏判战斗也不误判成别的页
            pass
        return guess, f

    # 非暗蓝底的常规页面
    # 关卡准备与其余浅色页都有浅色顶栏，靠右下粉色按钮区分（准备页有探索按钮）
    if f.bottom_pink > 0.15:
        return Page.STAGE_PREP, f
    # 首页 / 关卡菜单 / 迷宫探索页三者颜色特征重叠，交给标题 OCR 细分
    return classify_light_page(frame), f
