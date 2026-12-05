"""调装页自动购买/强化。

页面结构（实测 buildid 26966939）：
  左侧主 tab：每日 / 类型装备 / 采掘 / 圣遗物
  每日页顶部子 tab：技能报告I / 技能报告II / 磁盘 / 单元，内容为 2 列 × 3 行购买项
  采掘 / 圣遗物 / 类型装备：顶部 3 个类型 tab（物理型/EN型/敏捷型），内容为 2 列强化项

按钮状态判据（实测）：
  可点击   亮品红 (253, 40, 151)   R>200
  禁用     暗红   (102, 17, 61)    R≈102
所以只认 R>200 的品红块，暗红自动跳过，不会误点。

坐标不写死：按钮位置靠扫描亮品红连通域动态获取，列表滚动或条目增减都不受影响。
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import mlgg.vision.detect
from mlgg.vision.detect import Frame
import mlgg.core.input
import mlgg.vision.states

# 左侧主 tab（归一化中心），与 shop_state.TAB_POSITIONS 保持一致
TAB_DAILY = (0.0637, 0.3224)
TAB_EQUIP = (0.0645, 0.4413)
TAB_DIG = (0.0649, 0.5601)
TAB_RELIC = (0.0645, 0.6790)

# 每日页顶部子 tab
SUB_REPORT1 = (0.1900, 0.1698)
SUB_REPORT2 = (0.3120, 0.1698)
SUB_DISK = (0.4280, 0.1698)
SUB_UNIT = (0.5450, 0.1698)

# 内容区扫描范围（归一化），排除左侧 tab 列、顶部子 tab 与底部按钮条
CONTENT_ROI = (0.13, 0.22, 0.99, 0.76)

# 圣遗物页的「投入」按钮是蓝灰底，按颜色扫描会误命中背景，改用固定坐标。
# 布局为 2 列 × 3 行，实测中心点：
INVEST_BUTTONS = [
    (0.4685, 0.2937),  # 左列第 1 行
    (0.8760, 0.2937),  # 右列第 1 行
    (0.4685, 0.4781),  # 左列第 2 行
    (0.8760, 0.4781),  # 右列第 2 行
    (0.4685, 0.6612),  # 左列第 3 行
]


def invest_button_enabled(frame: mlgg.vision.detect.Frame, nx: float, ny: float) -> bool:
    """判断圣遗物页某个「投入」按钮是否可点。

    判据是按钮顶部那条蓝色描边：可点时有（实测一行 190+ 个蓝色像素），
    点满或资源不足后描边消失。按钮内部底色可点与不可点都是浅灰 (235,237,239)，
    分不开，所以只能看描边。
    """
    import mlgg.vision.states

    cx, cy = int(nx * frame.width), int(ny * frame.height)
    # 按钮高度约 60px，中心到顶边约 30px；取中心上方 5~12px 这一带找描边
    for dy in range(-12, -4):
        y = cy + dy
        blue = 0
        for x in range(cx - 95, cx + 96):
            if 0 <= x < frame.width and 0 <= y < frame.height:
                r, g, b = frame.pixel(x, y)
                h, s, v = mlgg.vision.states.hsv(r, g, b)
                if 190 <= h <= 230 and s > 0.4 and v > 0.6:
                    blue += 1
        if blue > 60:
            return True
    return False

FINISH_BTN = (0.912, 0.925)

# 倍率控件：点击灰框切换 ×1 → ×10 → MAX → ×1
MULTIPLIER_BTN = (0.9206, 0.1815)

# 倍率框内文字区域（归一化），用于统计文字像素数判断当前倍率
MULT_TEXT_ROI = (0.8964, 0.1651, 0.9501, 0.1924)

# 三档倍率的文字像素数实测值：×1=141 ×10=244 MAX=356
# 取 MAX 的判定阈值在 244 与 356 之间，留足余量
MULT_MAX_THRESHOLD = 300

# 右上角龙宫矿数字区域（归一化）。这是本次探索的专属资源，
# 退出探索时若有剩余会被系统回收，所以必须花到 0 才能点「完成」。
RESOURCE_ROI = (0.925, 0.055, 1.0, 0.115)


def read_resource(frame: mlgg.vision.detect.Frame) -> int | None:
    """用 OCR 读右上角龙宫矿数值，读不到返回 None。

    为什么用 OCR 而不是数像素：这个数字是 1~3 位可变长度，颜色判据和
    水平跨度都不够可靠——实测「1」的跨度 30px 与「0」的 35px 几乎一样，
    会被误判成已归零，导致资源还剩 1 点时提前退出探索，等于白打。
    OCR 能直接读出确切数值，实测 1 / 307 / 0 全部读准。
    """
    from mlgg.vision import ocr

    texts = ocr.read_text(frame, RESOURCE_ROI)
    for t in texts:
        digits = "".join(ch for ch in t if ch.isdigit())
        if digits:
            return int(digits)
    return None


def count_resource_pixels(frame: mlgg.vision.detect.Frame) -> int:
    """保留给诊断用：统计资源数字区域的深色像素数。"""
    x0, y0, x1, y1 = RESOURCE_ROI
    xa, ya = int(x0 * frame.width), int(y0 * frame.height)
    xb, yb = int(x1 * frame.width), int(y1 * frame.height)
    n = 0
    for y in range(ya, yb + 1):
        for x in range(xa, xb + 1):
            r, g, b = frame.pixel(x, y)
            if r < 130 and g < 130 and b < 130 and abs(r - g) < 45 and abs(g - b) < 45:
                n += 1
    return n


def resource_is_zero(frame: mlgg.vision.detect.Frame) -> bool:
    """龙宫矿是否已归零。

    只有 OCR 明确读出 0 才算归零。读不到数字时按未归零处理——
    宁可多花一轮，也不能误判成已清零而提前退出探索。
    """
    value = read_resource(frame)
    return value == 0


def is_enabled_button(r: int, g: int, b: int) -> bool:
    """亮品红按钮，R>200。禁用态是 (102,17,61)，不会命中。

    圣遗物页的「投入」按钮是蓝灰底，颜色与页面白底太接近，
    按颜色扫描会误命中大片背景（实测采掘页从 2 个误报成 13 个），
    所以那一页改用固定坐标点（见 INVEST_BUTTONS）。
    """
    return r > 200 and g < 120 and b > 100


@dataclass
class Button:
    cx: int
    cy: int
    width: int
    height: int

    def norm(self, rect: mlgg.core.input.ClientRect) -> tuple[float, float]:
        return round(self.cx / (rect.width - 1), 4), round(self.cy / (rect.height - 1), 4)


def find_buttons(frame: mlgg.vision.detect.Frame, roi=CONTENT_ROI, min_area: int = 1500, min_height: int = 40) -> list[Button]:
    """扫描内容区内的亮品红按钮，按从上到下、从左到右排序。

    min_height 过滤掉按钮上半部分「强化」文字行被单独切出的细长块——
    同一个按钮的品红会被按钮内文字割裂，必须丢弃高度不足的碎片。

    另外排除画面正中央的窄条：弹窗提示条里的粉色装饰会被误判成按钮，
    实测「通关区域 X 后解锁」提示就因此被当成可点按钮连点了 12 次。
    真实按钮宽 200px 以上，中央提示条的品红块明显更窄。
    """
    W, H = frame.width, frame.height
    xa, ya = int(roi[0] * W), int(roi[1] * H)
    xb, yb = min(int(roi[2] * W), W - 1), min(int(roi[3] * H), H - 1)

    mask = bytearray(W * H)
    for y in range(ya, yb + 1):
        base = y * W
        for x in range(xa, xb + 1):
            if is_enabled_button(*frame.pixel(x, y)):
                mask[base + x] = 1

    visited = bytearray(W * H)
    out: list[Button] = []
    for y in range(ya, yb + 1):
        for x in range(xa, xb + 1):
            if not mask[y * W + x] or visited[y * W + x]:
                continue
            stack = [(x, y)]
            visited[y * W + x] = 1
            mnx = mxx = x
            mny = mxy = y
            n = 0
            while stack:
                cx, cy = stack.pop()
                n += 1
                if cx < mnx:
                    mnx = cx
                elif cx > mxx:
                    mxx = cx
                if cy < mny:
                    mny = cy
                elif cy > mxy:
                    mxy = cy
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    nx, ny = cx + dx, cy + dy
                    if xa <= nx <= xb and ya <= ny <= yb and mask[ny * W + nx] and not visited[ny * W + nx]:
                        visited[ny * W + nx] = 1
                        stack.append((nx, ny))
            w = mxx - mnx + 1
            h = mxy - mny + 1
            # 真实按钮宽 200px 以上；弹窗提示条里的粉色装饰窄得多，排除掉
            if n >= min_area and h >= min_height and w >= 150:
                out.append(Button((mnx + mxx) // 2, (mny + mxy) // 2, w, h))

    # 按行分组：同一行内 y 差小于按钮高度一半视为同行
    out.sort(key=lambda b: (b.cy, b.cx))
    return out


def count_mult_text(frame: mlgg.vision.detect.Frame) -> int:
    """统计倍率框内的浅色文字像素数，用来判断当前倍率档位。

    三档实测：×1=141、×10=244、MAX=356。文字越长像素越多，间隔充足。
    框内上下边框也是浅色，因此 ROI 只取中间文字行。
    """
    x0, y0, x1, y1 = MULT_TEXT_ROI
    xa, ya = int(x0 * frame.width), int(y0 * frame.height)
    xb, yb = int(x1 * frame.width), int(y1 * frame.height)
    n = 0
    for y in range(ya, yb + 1):
        for x in range(xa, xb + 1):
            r, g, b = frame.pixel(x, y)
            if r > 170 and g > 170 and b > 170:
                n += 1
    return n


def is_max_multiplier(frame: mlgg.vision.detect.Frame) -> bool:
    return count_mult_text(frame) > MULT_MAX_THRESHOLD


# 战斗页右上角 SKIP 按钮区域（归一化）
SKIP_ROI = (0.90, 0.06, 0.97, 0.12)


def skip_clickable(frame: mlgg.vision.detect.Frame) -> bool:
    """SKIP 按钮当前是否可点。

    可点时是亮青色，实测该区域亮青像素占比 0.54~0.66；
    按钮置灰或消失时占比接近 0。判据取 0.25 留足余量。
    """
    import mlgg.vision.states

    xa, ya = int(SKIP_ROI[0] * frame.width), int(SKIP_ROI[1] * frame.height)
    xb, yb = int(SKIP_ROI[2] * frame.width), int(SKIP_ROI[3] * frame.height)
    n = hit = 0
    for y in range(ya, yb, 2):
        for x in range(xa, xb, 2):
            n += 1
            r, g, b = frame.pixel(x, y)
            h, s, v = mlgg.vision.states.hsv(r, g, b)
            if 180 <= h <= 210 and s > 0.5 and v > 0.65:
                hit += 1
    return n > 0 and hit / n > 0.25


class Shop:
    def __init__(self, session):
        self.s = session
        # GUI 要实时显示「龙宫矿还剩多少、买了多少次、当前在哪个模块」。
        # 这些都是显示用的派生状态，不参与购买决策。
        self.ore: int | None = None
        self.bought = 0
        self.stage = ""
        self.filled: dict[str, bool] = {}

    def progress(self) -> dict:
        """当前进度快照，供 GUI 轮询。"""
        return {
            "ore": self.ore,
            "bought": self.bought,
            "stage": self.stage,
            "filled": dict(self.filled),
        }

    def click(self, nx: float, ny: float, settle: float = 0.5) -> None:
        # 用光标还原版点击，不抢用户鼠标
        self.s.click_norm_preserve(nx, ny)
        time.sleep(settle)

    def switch_tab(self, pos: tuple[float, float], settle: float = 0.6) -> None:
        self.click(*pos, settle=settle)

    def ensure_max_multiplier(self) -> bool:
        """把购买/强化倍率拉到最大。

        倍率按 ×1 → ×10 → MAX → ×1 循环，最多点 3 次必然经过 MAX。
        每次点击后重新截图判定，命中 MAX 即停，避免多点一圈绕回 ×1。
        """
        for attempt in range(3):
            if is_max_multiplier(self.s.grab()):
                print(f"  倍率已是 MAX（尝试 {attempt} 次）", flush=True)
                return True
            self.click(*MULTIPLIER_BTN, settle=0.5)
        if is_max_multiplier(self.s.grab()):
            print("  倍率已拉到 MAX", flush=True)
            return True
        print("  警告：未能确认倍率为 MAX", flush=True)
        return False

    def buttons(self) -> list[Button]:
        return find_buttons(self.s.grab())

    def buy_all(self, max_rounds: int = 12, label: str = "") -> int:
        """把当前页第一个可点按钮买满，再顺延到下一个，直到买不动。

        每次都重新截图扫描：买完一个按钮会变禁用，位置可能变化，不能缓存。
        按钮按从上到下、从左到右排序，所以「点第一个」天然就是
        「集中投当前项、填满才换下一个」。

        倍率始终保持在 MAX（用户要求）。MAX 下若宝石或额度不足以买满一组，
        按钮会全部呈禁用态（实测提示「无法购买更多」），此时直接结束本页，
        不做降级——降级会违背「始终最大倍率」的约束。
        """
        bought = 0
        if label:
            self.stage = label
        for _ in range(max_rounds):
            frame = self.s.grab()
            self.ore = read_resource(frame)
            if self.ore == 0:
                break
            btns = find_buttons(frame)
            if not btns:
                break
            b = btns[0]
            nx, ny = b.norm(self.s.rect)
            self.click(nx, ny, settle=0.6)
            bought += 1
            self.bought += 1
            print(f"    [{label}] 第 {bought} 次 -> norm=({nx}, {ny})", flush=True)
        return bought

    def fill_in_order(self) -> int:
        """按模块 → 子模块顺序，把资源集中投进当前第一个未填满的项。

        每个模块点完立刻看资源是否归零，归零就停——省下后面所有翻页。
        """
        total = 0
        for key in ("daily", "dig", "relic", "equip"):
            if resource_is_zero(self.s.grab()):
                return total
            before = self.bought
            if key == "daily":
                total += self._fill_daily()
            elif key == "dig":
                total += self._fill_dig()
            elif key == "relic":
                total += self._fill_relic()
            else:
                total += self._fill_equip()
            # 本轮一次都没买出去，说明这个模块已经填满了
            self.filled[key] = self.bought == before
        return total

    def _fill_daily(self) -> int:
        """每日页：按 技能报告II → I → 磁盘 → 单元 顺序，每个子 tab 买到买不动。

        磁盘/单元需通关区域 100 层才解锁，点了只会弹提示。
        切过去后先确认没有「通关区域」锁定提示，有就跳过，
        避免把弹窗里的粉色装饰误当成购买按钮乱点。
        """
        import mlgg.bot.shop_state

        self.switch_tab(TAB_DAILY)
        total = 0
        for sub_key in mlgg.bot.shop_state.DAILY_SUBTAB_ORDER:
            if resource_is_zero(self.s.grab()):
                break
            self.switch_tab(mlgg.bot.shop_state.DAILY_SUBTABS[sub_key])
            time.sleep(1.0)
            frame = self.s.grab()
            if mlgg.bot.shop_state._is_locked_hint(frame):
                print(f"    每日/{mlgg.bot.shop_state.DAILY_SUBTAB_LABEL[sub_key]}: 未解锁，跳过", flush=True)
                continue
            self.ensure_max_multiplier()
            n = self.buy_all(max_rounds=12, label=mlgg.bot.shop_state.DAILY_SUBTAB_LABEL[sub_key])
            if n:
                print(f"    每日/{mlgg.bot.shop_state.DAILY_SUBTAB_LABEL[sub_key]}: {n} 次", flush=True)
            total += n
        return total

    def _fill_dig(self) -> int:
        """采掘页：资金 → 训练报告 → 技术报告，依次拉满。"""
        self.switch_tab(TAB_DIG)
        self.ensure_max_multiplier()
        n = self.buy_all(max_rounds=40, label="采掘")
        print(f"    采掘: {n} 次", flush=True)
        return n

    def _fill_relic(self) -> int:
        """圣遗物页：三个类型 tab 各按固定坐标顺序点满。"""
        import mlgg.bot.shop_state

        self.switch_tab(TAB_RELIC)
        total = 0
        for type_key in mlgg.bot.shop_state.TYPE_TAB_ORDER:
            if resource_is_zero(self.s.grab()):
                return total
            self.switch_tab(mlgg.bot.shop_state.TYPE_TABS[type_key])
            time.sleep(0.7)
            self.ensure_max_multiplier()
            type_total = 0
            for idx, (nx, ny) in enumerate(INVEST_BUTTONS):
                for _ in range(15):
                    if resource_is_zero(self.s.grab()):
                        return total + type_total
                    if not invest_button_enabled(self.s.grab(), nx, ny):
                        break
                    self.click(nx, ny, settle=0.6)
                    type_total += 1
            if type_total:
                print(f"    圣遗物/{mlgg.bot.shop_state.TYPE_TAB_LABEL[type_key]}: {type_total} 次", flush=True)
            total += type_total
        return total

    def _fill_equip(self) -> int:
        """类型装备页：三个类型 tab 各依次强化。"""
        import mlgg.bot.shop_state

        self.switch_tab(TAB_EQUIP)
        total = 0
        for type_key in mlgg.bot.shop_state.TYPE_TAB_ORDER:
            if resource_is_zero(self.s.grab()):
                return total
            self.switch_tab(mlgg.bot.shop_state.TYPE_TABS[type_key])
            time.sleep(0.7)
            self.ensure_max_multiplier()
            n = self.buy_all(max_rounds=30, label=f"装备/{mlgg.bot.shop_state.TYPE_TAB_LABEL[type_key]}")
            if n:
                print(f"    类型装备/{mlgg.bot.shop_state.TYPE_TAB_LABEL[type_key]}: {n} 次", flush=True)
            total += n
        return total

    def drain(self, max_rounds: int = 15) -> bool:
        """把龙宫矿花到 0，这是退出探索的硬性前提。

        策略（用户指定）：遍历四个模块（每日 → 采掘 → 圣遗物 → 类型装备），
        某个模块的某项买不了或已满就换下一个模块，一轮走完还有资源就再来一轮，
        直到右上角资源真正归零。归零后才允许退出迷宫。

        为什么必须循环而不是走一遍：单个模块可能因为「今日购买次数上限」
        或「素材不足」暂时买不动，但别的模块还能花。只走一遍会带着剩余资源
        退出，资源被系统回收，等于白打。

        停滞保护：连续两轮资源完全没变，说明所有模块都买不动了（额度耗尽等），
        此时才停止并告警，交人工处理。
        """
        import mlgg.bot.shop_state

        # 状态缓存 10 分钟内复用，避免每次进调装页都跑全页 OCR
        state = mlgg.bot.shop_state.load_cache()
        if state is not None:
            age = int(time.time() - state.ts)
            print(f"  复用 {age}s 前的状态缓存（有效期 {int(mlgg.bot.shop_state.CACHE_TTL)}s）", flush=True)
            print(mlgg.bot.shop_state.describe(state), flush=True)
        else:
            print("  状态缓存过期或不存在，重新采集", flush=True)
            state = mlgg.bot.shop_state.collect(self.s)
            mlgg.bot.shop_state.save_cache(state)
            print(mlgg.bot.shop_state.describe(state), flush=True)

        last_value = None
        stagnant = 0
        for round_no in range(max_rounds):
            frame = self.s.grab()
            value = read_resource(frame)
            self.ore = value
            if value == 0:
                print(f"  龙宫矿已归零（第 {round_no} 轮）", flush=True)
                return True
            print(f"  [第 {round_no} 轮] 龙宫矿剩余 {value if value is not None else '?'}，遍历四模块", flush=True)

            if last_value is not None and value == last_value:
                stagnant += 1
                if stagnant >= 2:
                    print(
                        "  连续两轮资源无变化：四个模块都买不动了（额度或素材耗尽）",
                        flush=True,
                    )
                    break
            else:
                stagnant = 0
            last_value = value

            self.fill_in_order()

        final = read_resource(self.s.grab())
        self.ore = final
        if final == 0:
            print("  龙宫矿已归零", flush=True)
            return True

        # 区分「全部满级」和「额度受限」：前者是真的没东西可买，
        # 后者只是今天买不了、明天还能买。
        # 全部满级时剩余资源花不掉是游戏设计使然，不该判定为失败并停止循环——
        # 实测采掘三项全 LvMAX 后，每次探索结束都会剩几十上百龙宫矿，
        # 原来的实现每次都返回 False、退出码 3，循环根本跑不下去。
        if all(m.filled for m in state.modules.values() if m.items):
            print(
                f"  所有模块均已满级，龙宫矿剩余 {final if final is not None else '未知'} "
                "无法消耗（正常情况，继续探索）",
                flush=True,
            )
            return True

        print(
            f"  警告：龙宫矿剩余 {final if final is not None else '未知'}，"
            "可能受购买额度或素材限制，请人工确认后再退出",
            flush=True,
        )
        return False
