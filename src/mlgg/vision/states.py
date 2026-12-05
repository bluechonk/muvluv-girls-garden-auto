"""页面状态识别：以文字指纹为主判据，颜色特征做粗分与兜底。

为什么文字为主：颜色特征在不同页面间严重重叠。实测 37 张截图的特征矩阵，
battle 的 top_dark_blue 落在 0.00~0.86，route 落在 0.60~0.85，几乎被完全包含；
靠颜色判页的一致率只有 20/37（54%）。而文字指纹区分度极高：

  页面        左上角标题        中上大字        右上 HUD              右下按钮
  遗物选择    进度, 3/5         遗物选择        206(龙宫矿)           —
  路线选择    进度, 2/5         路线选择        89                    路线选择
  战斗        —                 —               TURN/SKIP/X3/QUEST    —
  调装        调装              —               306                   完成
  迷宫探索    迷宫探索          —               20,477                招募/商店
  召唤外援    进度              请选择…外援属性  342                   离开

OCR 噪声要正视：「进度」在单独小 ROI 里只读到「度」，全图 OCR 才读得全；
「VICTORY」被读成「TUF」；「SELECT」被读成「VSELECTV」。
所以关键词一律用「包含」而不是相等，且优先挑不会被装饰线干扰的中文字。

性能：一次全图 OCR 约 1.0~1.5 秒，比分区域多次 OCR 快 4 倍
（实测分 4 次 ROI 要 4.2 秒，那是识别不稳的直接原因）。
所以每轮只 OCR 一次，各判据从同一批结果里按坐标取用。

颜色一律用色相+饱和度+亮度，不用固定 RGB：战斗场景光照会让 SKIP 按钮从
(108,191,235) 变到 (13,140,196)，写死 RGB 必然失效。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

from mlgg.vision.detect import Frame


# 文字区域（归一化 x0, x1, y0, y1）。按实测 OCR 块中心位置定的。
ZONES = {
    "title": (0.02, 0.35, 0.01, 0.10),   # 左上角页面标题
    "cave": (0.30, 0.72, 0.00, 0.14),    # 迷宫分支页的中上大字
    "hud": (0.70, 1.00, 0.00, 0.10),     # 右上 HUD：TURN / SKIP / 资源数值
    "action": (0.78, 1.00, 0.86, 1.00),  # 右下主按钮
}

# 进度标记「x/5」这类分数，遗物/路线/外援页都有
_PROGRESS_RE = re.compile(r"\d+\s*/\s*\d+")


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
    # 迷宫途中的三个分支页面，都靠左上角标题 OCR 区分。
    # 用户规则：外援与消费一律直接离开，不选不买。
    SUPPORT = "support"
    EVENT = "event"
    MID_SHOP = "mid_shop"
    DEFEAT = "defeat"
    POPUP = "popup"
    LOADING = "loading"
    UNKNOWN = "unknown"


# ---------------------------------------------------------------- 文字指纹

DEFEAT_TITLES = ("战败", "DEFEAT", "DEFERT", "TRY AGAIN", "RETIRE")

# 文字规则分两组，按页面底色分层——这是被实测逼出来的：
# 「商店」既可能是首页的商店 tab（浅色页），也可能是迷宫中途的商店（暗蓝页），
# 放进同一张表里无论怎么排顺序都会判错其中一个。

# 跨底色通用：这些特征只可能出现在特定页面
TEXT_RULES_ALWAYS: tuple[tuple[Page, str, tuple[str, ...]], ...] = (
    # 右上 HUD 有回合数或跳过按钮，只可能是战斗
    (Page.BATTLE, "hud", ("TURN", "SKIP", "X3", "X10", "X2")),
    # 战败横幅。必须排在结算类判据之前——两者都是大字横幅加右下按钮，
    # 但战败点「下一步」是回大厅重试，结算点「下一步」是进遗物选择，
    # 判错方向会白跑一趟。
    (Page.DEFEAT, "cave", DEFEAT_TITLES),
    (Page.DEFEAT, "title", DEFEAT_TITLES),
    # 迷宫分支页的中上大字
    (Page.RELIC, "cave", ("遗物",)),
    (Page.ROUTE, "cave", ("路线",)),
    # 确认类弹窗的主按钮
    (Page.POPUP, "action", ("确定", "取消")),
    # 这两个词只可能出现在迷宫内，浅色导航页不会有，所以跨底色通用
    (Page.SUPPORT, "title", ("召唤", "外援", "支援", "助战", "编入",
                             "HELPER", "SUPPORT")),
    (Page.EVENT, "title", ("事件", "EVENT", "遭遇", "抉择")),
)

# 仅浅色页面适用：左上角是导航页标题
TEXT_RULES_LIGHT: tuple[tuple[Page, str, tuple[str, ...]], ...] = (
    (Page.SHOP, "title", ("调装",)),
    (Page.MAZE_HOME, "title", ("迷宫探索",)),
    # 「关卡准备」必须早于「关卡」，否则被抢先
    (Page.STAGE_PREP, "title", ("关卡准备", "准备")),
    (Page.STAGE_MENU, "title", ("关卡",)),
    (Page.HOME, "title", ("指挥官", "RANK", "商店", "道具", "学员",
                          "招募", "社团", "剧情", "编队", "宿舍")),
)

# 战败横幅。参考实现连 OCR 误读形式一起收（DEFERT 是 DEFEAT 的常见误识），
# 中文实测可能是「战败」「挑战失败」。
# 注意不能只写「失败」——登录失败、连接失败的提示里也有这两个字，
# 那些属于标题页状态，误判成战败会去点不存在的按钮。

# 右下只有「离开」可点的两类页面（用户规则：一律离开，不选不买）
LEAVE_TEXTS = ("离开", "離開", "LEAVE", "EXIT")

# 左上角标题区域（归一化），各页面标题文字在此
TITLE_ROI = (0.03, 0.01, 0.35, 0.09)

# 迷宫途中分支页面的标题关键词。参考 MuvLuvAssist 的 badge 文字分类，
# 它的枚举里对应 SELECT_HELPER / EVENT / SHOP 三类。
# 用「任一命中」而不是精确相等：OCR 会把空格和标点吃掉，
# 实测中文标题里还可能夹带装饰字符。
SUPPORT_TITLES = ("召唤", "外援", "支援", "助战", "SUPPORT", "HELPER")
EVENT_TITLES = ("事件", "EVENT", "遭遇", "抉择")
MID_SHOP_TITLES = ("商店", "购买", "SHOP", "补给")

# 游戏主界面的各个 tab 页。这些是正常页面，绝不能被当成弹窗去「关闭」。
# 实测商店页（底部「商店」tab 高亮）中心大片白、没有标题栏，
# 会被判成 POPUP，然后循环去点右上角——那里是主页/邮箱图标，
# 点开一个关一个，无限循环。
NAV_PAGE_TITLES = ("商店", "道具", "学员", "招募", "社团", "剧情", "编队")

# 迷宫分支页的大字标题区（归一化）。「遗物选择」「路线选择」这类标题
# 在画面中上，不在左上角 TITLE_ROI 里——左上角只有关卡类页面才有标题。
CAVE_TITLE_ROI = (0.30, 0.0, 0.72, 0.14)

# 实测 OCR 结果：遗物页 -> ['遗物选择']，路线页 -> ['路线选择', 'VSELECTY']。
# 英文写法一并留着，换语言时不用重测。
RELIC_TITLES = ("遗物", "SELECT RELIC", "SELECTRELIC")
ROUTE_TITLES = ("路线", "SELECT ROUTE", "SELECTROUTE")

# 右下角按钮文字区（归一化）。召唤外援页与中途商店页都只有「离开」可点。
LEAVE_ROI = (0.80, 0.88, 1.0, 0.98)


def read_zones(frame: Frame) -> dict[str, str]:
    """一次全图 OCR，按坐标把文字分到各区域。

    为什么不是每个区域单独 OCR：实测分 4 次 ROI 共 4.2 秒，
    一次全图只要 1.0~1.5 秒，差 4 倍。而且小 ROI 裁剪会切掉上下文，
    「进度」在单独 ROI 里只读到「度」，全图能读全。

    返回 {"title": "...", "cave": "...", "hud": "...", "action": "..."}，
    OCR 不可用时返回全空，调用方会退回颜色判据。
    """
    empty = {k: "" for k in ZONES}
    try:
        from mlgg.vision import ocr

        boxes = ocr.read_items(frame)
    except Exception:  # noqa: BLE001 - OCR 是可选依赖，装不上时退回颜色判据
        return empty
    if not boxes:
        return empty

    W, H = frame.width, frame.height
    parts: dict[str, list[str]] = {k: [] for k in ZONES}
    for b in boxes:
        nx, ny = b.cx / W, b.cy / H
        for name, (x0, x1, y0, y1) in ZONES.items():
            if x0 <= nx <= x1 and y0 <= ny <= y1:
                parts[name].append(b.text)
                break
    return {k: "".join(v) for k, v in parts.items()}


def match_text_page(zones: dict[str, str], light_page: bool) -> Page | None:
    """按文字指纹判页。命中返回 Page，全都不中返回 None。

    light_page 决定用哪组规则：浅色页面才认导航页标题，
    暗蓝页面（迷宫内）不认——否则迷宫中途的「商店」会被认成首页。
    顺序即优先级，越具体的越靠前。
    """
    rules = TEXT_RULES_LIGHT if light_page else ()
    for table in (TEXT_RULES_ALWAYS, rules):
        for page, zone, keys in table:
            text = zones.get(zone, "")
            if not text:
                continue
            upper = text.upper()
            if any(k in text or k in upper for k in keys):
                return page
    # 迷宫内的两类「只能离开」页面：召唤外援 / 中途商店。
    # 实测它们的说明文字位置各异，唯一稳定的是右下「离开」按钮。
    action = zones.get("action", "")
    if action and any(k in action for k in LEAVE_TEXTS):
        title = zones.get("title", "")
        if any(k in title for k in MID_SHOP_TITLES):
            return Page.MID_SHOP
        return Page.SUPPORT
    return None


def has_progress_marker(zones: dict[str, str]) -> bool:
    """左上角是否有「x/5」进度标记。

    遗物 / 路线 / 外援这些迷宫内分支页都有，用来在文字判据落空时
    区分「在迷宫分支页」和「战斗场景」。
    """
    return bool(_PROGRESS_RE.search(zones.get("title", "")))


def read_cave_title(frame: Frame) -> str:
    """OCR 读迷宫分支页的中上大字标题，返回拼接文本。"""
    try:
        from mlgg.vision import ocr

        return "".join(ocr.read_text(frame, CAVE_TITLE_ROI))
    except Exception:  # noqa: BLE001 - OCR 是可选依赖，装不上时退回颜色判据
        return ""


def has_leave_button(frame: Frame) -> bool:
    """右下角是否只有「离开」可点。

    这是召唤外援页与中途商店页的硬判据，比标题可靠。实测同一区域：
      外援页 -> ['离开']
      遗物页 -> []
      路线页 -> ['路线选择']
      结算页 -> ['哈基墩', '09/30']

    为什么不用标题：这两页的说明文字在画面中间
    （实测「请选择想要编入的外援属性」在 (0.62, 0.26)），
    左上角 TITLE_ROI 是空的。之前只靠标题判据，外援页被误判成遗物选择，
    实测连点二十多次第一张遗物卡空转，卡死检测都救不回来。
    """
    try:
        from mlgg.vision import ocr

        texts = ocr.read_text(frame, LEAVE_ROI)
    except Exception:  # noqa: BLE001 - OCR 是可选依赖，装不上时不认这两页
        return False
    return any(any(k in t for k in LEAVE_TEXTS) for t in texts)


def read_title(frame: Frame) -> str:
    """OCR 读左上角标题，返回拼接后的文本。

    颜色特征分不清首页/关卡菜单/迷宫探索页——三者都是浅色顶栏、无暗蓝、
    左下角区域特征重叠（首页左侧广告还是轮播的，占比在 0.32~0.42 浮动）。
    标题文字是最稳的判据：迷宫探索页写「迷宫探索」、关卡菜单写「关卡」、
    首页没有标题但有「指挥官 RANK」。
    """
    try:
        from mlgg.vision import ocr

        return "".join(ocr.read_text(frame, TITLE_ROI))
    except Exception:  # noqa: BLE001 - OCR 是可选依赖，装不上时不能拖垮识别
        # 返回空串，调用方按「标题无法区分」走兜底分支。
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


def classify_maze_branch(frame: Frame, title: str) -> Page | None:
    """迷宫途中的分支页面：召唤外援 / 随机事件 / 中途商店。

    这三页和遗物、路线一样是暗蓝底，颜色特征分不开，只能靠标题。
    标题读不到时返回 None，让调用方按遗物/路线处理——那是这两页的
    默认分支，误判成它们比误判成外援更安全（外援页点「离开」是固定
    位置，点错会误触其他按钮）。

    命中顺序有讲究：中途商店的标题里可能带「购买」，而外援页的说明
    文字里也可能出现「购买」，所以先判标题里更独有的词。
    """
    if not title:
        return None
    upper = title.upper()
    if any(k in title or k in upper for k in SUPPORT_TITLES):
        return Page.SUPPORT
    if any(k in title or k in upper for k in EVENT_TITLES):
        return Page.EVENT
    if any(k in title or k in upper for k in MID_SHOP_TITLES):
        return Page.MID_SHOP
    return None


def _x_score(mask: bytearray, W: int, cx: int, cy: int, size: int) -> int:
    """以 (cx,cy) 为中心、边长 size 的窗口打 X 形匹配分。

    放在 states 里而不是 popup 里：classify 要用它判弹窗，而 popup 又要用
    classify 判页面，两边互相引用会形成循环导入。

    X 的两条臂约 4~5px 宽，四条判据缺一不可：

    1. 对角线覆盖率：沿两条对角线采样，每点 ±1px 内有白像素。
    2. 臂是实心的：每个采样点周围 3×3 里至少 6 个白像素。
       实测散落的白字噪点也能凑出高覆盖率（每行只有 1~2 个孤立白点），
       但凑不出实心臂。
    3. 四角必须空：X 的四角是背景，实心图标的四角是白的。
    4. 外圈必须干净：X 是独立浮在背景上的，紧邻外圈几乎无白像素。
       实测主界面右上角的齿轮图标（0.963, 0.055）也能凑出实心对角线，
       但它周围挤着邮箱、主页等一堆白色图标——这一条把它们排除掉。
       漏掉这条的后果很严重：齿轮被当成 X，点它打开设置菜单，
       关掉菜单后又点齿轮，来回死循环。
    """
    half = size // 2
    rows = len(mask) // W
    hits = total = solid_hits = 0
    best_run = run = 0

    def white(x: int, y: int) -> bool:
        return 0 <= x < W and 0 <= y < rows and mask[y * W + x] == 1

    for i in range(-half, half + 1):
        for sign in (1, -1):
            x = cx + i * sign
            y = cy + i
            total += 1
            found = any(
                white(x + dx, y + dy) for dy in (-1, 0, 1) for dx in (-1, 0, 1)
            )
            if found:
                hits += 1
                run += 1
                best_run = max(best_run, run)
                cnt = sum(
                    1 for dy in (-1, 0, 1) for dx in (-1, 0, 1) if white(x + dx, y + dy)
                )
                if cnt >= 6:
                    solid_hits += 1
            else:
                run = 0

    if total == 0:
        return 0
    diag_ratio = hits / total
    solid_ratio = solid_hits / total

    corner_hits = 0
    for sx in (-1, 1):
        for sy in (-1, 1):
            if white(cx + sx * half, cy + sy * half):
                corner_hits += 1

    # 外圈干净度：在边长 size*1.6 的方环上采样，统计白像素占比
    ring = int(size * 0.8)
    ring_total = ring_hits = 0
    for i in range(-ring, ring + 1, 2):
        for px, py in (
            (cx + i, cy - ring),
            (cx + i, cy + ring),
            (cx - ring, cy + i),
            (cx + ring, cy + i),
        ):
            ring_total += 1
            if white(px, py):
                ring_hits += 1
    ring_ratio = ring_hits / ring_total if ring_total else 1.0

    # 实测真实 X：diag≈0.88~0.96，solid≈0.85+，best_run≈size*0.9，
    #   外圈白像素占比 < 0.05（周围是干净的深色背景）
    # 实测齿轮图标：对角线也能过，但外圈挤满其他白色图标，ring_ratio > 0.3
    if (
        diag_ratio < 0.80
        or solid_ratio < 0.70
        or best_run < size * 0.6
        or corner_hits > 1
        or ring_ratio > 0.12
    ):
        return 0
    return int(diag_ratio * 100)


def find_close_x(frame: Frame) -> tuple[float, float] | None:
    """在右上角找白色 X 关闭按钮，返回归一化中心坐标。

    窗口尺寸要扫多个值：实测限时商店弹窗的 X 是 34×32px（客户区 1303x733），
    固定 size=40 时窗口四角落在 X 外面，四角判据直接判 0 分——
    这就是早期「扫遍 121 张截图一张都找不到」的原因。

    实测校准（.tmp/stuck_now.png）：
      size=32 -> 93~96 分；size=34 -> 88~91 分；size=36 -> 83~86 分
      size=40 及以上 -> 0 分
    负样本（首页、关卡菜单、调装页、遗物页）全部 0 分。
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

    # 积分图：滑窗统计白像素数从 O(size^2) 降到 O(1)。
    # 之前 5 个尺寸 × 78 × 40 = 1.5 万次全窗口打分，实测 1960ms，
    # 比 OCR 还慢。先用白像素总数粗筛掉绝大多数窗口，再细打分。
    Hm = yb + 1
    integral = [0] * ((W + 1) * (Hm + 2))
    for y in range(ya, Hm):
        row_acc = 0
        base = y * W
        cur = (y + 1) * (W + 1)
        prev = y * (W + 1)
        for x in range(W):
            row_acc += mask[base + x]
            integral[cur + x + 1] = integral[prev + x + 1] + row_acc

    def box_white(x0: int, y0: int, x1: int, y1: int) -> int:
        return (integral[y1 * (W + 1) + x1] - integral[y0 * (W + 1) + x1]
                - integral[y1 * (W + 1) + x0] + integral[y0 * (W + 1) + x0])

    best: tuple[int, int, int] | None = None
    for size in (30, 32, 34, 36, 38):
        half = size // 2
        # X 的两条臂约 2*size*4 个白像素，少于这个数一半就不可能是 X
        min_white = size * 3
        for cy in range(ya + half, yb - half, 2):
            for cx in range(xa + half, xb - half, 2):
                if box_white(cx - half, cy - half, cx + half, cy + half) < min_white:
                    continue
                score = _x_score(mask, W, cx, cy, size)
                if score > 0 and (best is None or score > best[0]):
                    best = (score, cx, cy)

    if best is None:
        return None
    score, cx, cy = best
    if score < 85:
        return None
    return (cx / (W - 1), cy / (H - 1))


def has_close_x(frame: Frame) -> bool:
    """右上角是否有可关闭的 X。"""
    return find_close_x(frame) is not None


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
    """判定当前页面：文字指纹优先，颜色特征兜底。

    顺序是有依据的，不能随便调：

    1. 整屏全白 -> LOADING。这是白屏/加载过场，OCR 读不出东西。
    2. 「确认」类弹窗（顶部蓝条 + 底部粉按钮）。必须早于加载判据，
       否则它没有标题栏会被当成加载插画，循环只等待不处理。
    3. 右上角有 X 的浮层。有 X 就一定能关，比任何颜色特征都硬。
    4. 文字指纹。这一步是主力——实测颜色判页只有 54% 一致率，
       而文字指纹几乎每页都能唯一定位。
    5. 颜色兜底。文字读不到时（OCR 挂掉、极端遮挡）才走这里。

    第 5 步的默认值是「等待」而不是猜一个页面去点：猜错会对着错的
    按钮空转，而等待最差只是慢一轮。实测战斗开场动画被猜成遗物页后，
    对着战斗画面连点第一张卡的位置，一路空转到卡死。
    """
    f = features(frame)

    # 1. 整屏白：加载过场或窗口被白色界面遮挡
    if f.full_white > 0.85:
        return Page.LOADING, f

    # 2. 「确认」类弹窗：顶部蓝条 + 底部粉色主按钮
    if f.dialog_bar > 0.5 and f.dialog_btn > 0.3:
        return Page.POPUP, f

    # 3. 带右上角 X 的浮层弹窗（限时商店、公告、活动提示等）
    if has_close_x(frame):
        return Page.POPUP, f

    # 4. 只有「特征唯一」的页面才允许在 OCR 之前用颜色定案。
    #    为省 2 秒 OCR 把不唯一的特征前置，等于拿准确率换性能——
    #    实测 VICTORY 的颜色特征就同时被关卡准备页满足，前置后误判。
    # 调装：左侧 tab 色带多（实测 10~15，首页只有 2~5）+ 完成钮 + 中央白
    if f.left_band >= 8 and f.finish_btn > 0.5 and f.center_white > 0.4:
        return Page.SHOP, f
    # 战斗：右上角 SKIP 的 UI 蓝。占比在 0.35~0.54 波动，只当快速通道
    if f.top_ui_blue > 0.25:
        return Page.BATTLE, f

    # 5. 文字指纹：一次全图 OCR，按区域取词匹配
    zones = read_zones(frame)
    # 暗蓝底说明在迷宫内，浅色说明在导航页
    page = match_text_page(zones, light_page=f.top_dark_blue < 0.25)
    if page is not None:
        return page, f

    # 文字定不下来时才用 VICTORY 的颜色特征。必须排在文字之后：
    # 关卡准备、活动页等浅色页面同样满足「顶部白 + 右下粉」，
    # 只有靠标题里的「关卡准备」才能分开。实测把这条前置会让
    # 关卡准备页（top_white=0.78 / bottom_pink=0.27）被误判成 victory。
    if f.top_white > 0.35 and f.bottom_pink > 0.15:
        return Page.VICTORY, f

    # 5. 颜色兜底 —— 只在文字完全读不到时走到这里
    # 加载过场插画：整屏立绘，没有标题栏也没有导航栏
    if f.title_bar < 0.08 and f.nav_bar < 0.25 and f.top_dark_blue < 0.15:
        # 有「x/5」进度标记说明是迷宫分支页而不是过场插画，
        # 只是大字没读出来。交给下面的暗蓝分支按颜色分。
        if not has_progress_marker(zones):
            return Page.LOADING, f

    # VICTORY 结算动画：中央白、右下整片白，粉色大字还没浮现
    if f.center_white > 0.55 and f.finish_btn > 0.8 and f.bottom_pink < 0.10:
        return Page.LOADING, f

    # 战斗快速通道：右上角 SKIP 的 UI 蓝占比高。战斗光照会让占比在
    # 0.35~0.54 波动，光靠它有漏判，所以只当快速通道
    if f.top_ui_blue > 0.25:
        return Page.BATTLE, f

    # 弹窗：中央大片白、底部无粉色主按钮、右下也不是纯白
    if f.center_white > 0.45 and f.bottom_pink < 0.10 and f.finish_btn < 0.8:
        return Page.POPUP, f

    # 暗蓝底：战斗、遗物、路线都落在这里，颜色上分不开
    if f.top_dark_blue >= 0.25:
        # 有进度标记 = 迷宫分支页；有粉色确认按钮的是路线，否则遗物
        if has_progress_marker(zones):
            return (Page.ROUTE if f.bottom_pink > 0.15 else Page.RELIC), f
        # 没进度标记也没读到文字：战斗场景或 OCR 挂了。
        # 有亮色卡片才可能是遗物/路线（实测 0.055~0.06），
        # 战斗场景只有 0.003。都够不上就判战斗等待。
        if f.center_white > 0.03:
            return (Page.ROUTE if f.bottom_pink > 0.15 else Page.RELIC), f
        return Page.BATTLE, f

    # 非暗蓝底的常规页面
    if f.bottom_pink > 0.15:
        return Page.STAGE_PREP, f
    return classify_light_page(frame), f
