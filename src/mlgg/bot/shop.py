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

from mlgg.bot import ledger
import mlgg.vision.detect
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


# drain 的三种结局。处理方式完全不同，所以不能用布尔。
DRAINED = "drained"        # 资源归零，正常退出探索
BLOCKED_ALL = "blocked"    # 所有位都买不动但资源有剩：刷迷宫已无收益，该停
UNKNOWN = "unknown"        # 读不到资源数值，无法判断

# 购买位的完整遍历顺序。
#
# 顺序即优先级（用户指定）：每日 -> 采掘 -> 圣遗物 -> 类型装备。
# 每日内部按 技能报告II -> 技能报告I -> 磁盘 -> 单元（II 比 I 划算）。
# 粒度按用户要求分四级：
#   每日打在子 tab 上（一个子 tab 内所有按钮都买不动才算这个子 tab 满）
#   采掘打在具体项上（资金 / 训练报告 / 技术报告 各算一项）
#   圣遗物与类型装备打在「类型 tab × 购买位索引」
#
# 采掘的项用按钮索引当代理：页内顺序固定，索引 0/1/2 就对应那三项。
# 圣遗物与装备的索引对应 INVEST_BUTTONS 的行列位置，同样稳定。
def all_slots() -> list:
    """按优先级展开所有购买位。"""
    import mlgg.bot.shop_state as shop_state

    slots = []
    for sub in shop_state.DAILY_SUBTAB_ORDER:
        slots.append(ledger.Slot("daily", sub))
    for idx in range(len(INVEST_BUTTONS)):
        slots.append(ledger.Slot("dig", "", idx))
    for module in ("relic", "equip"):
        for type_key in shop_state.TYPE_TAB_ORDER:
            for idx in range(len(INVEST_BUTTONS)):
                slots.append(ledger.Slot(module, type_key, idx))
    return slots


class Shop:
    def __init__(self, session):
        self.s = session
        # GUI 要实时显示「龙宫矿还剩多少、买了多少次、当前在哪个模块」。
        # 这些都是显示用的派生状态，不参与购买决策。
        self.ore: int | None = None
        self.bought = 0
        self.stage = ""
        self.filled: dict[str, bool] = {}
        # 买不动的位打上标签，下次直接跳过。带 TTL，过期后重新试探。
        self.ledger = ledger.PurchaseLedger.load()

    def progress(self) -> dict:
        """当前进度快照，供 GUI 轮询。"""
        return {
            "ore": self.ore,
            "bought": self.bought,
            "stage": self.stage,
            "filled": dict(self.filled),
            "blocked": self.ledger.blocked_count(),
        }

    def click(self, nx: float, ny: float, settle: float = 0.5) -> None:
        # 走 Session.click_norm：它同时负责光标还原与焦点归还
        self.s.click_norm(nx, ny)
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
                print(f"  multiplier already MAX (attempt {attempt})", flush=True)
                return True
            self.click(*MULTIPLIER_BTN, settle=0.5)
        if is_max_multiplier(self.s.grab()):
            print("  multiplier maxed", flush=True)
            return True
        print("  warning: cannot confirm multiplier MAX", flush=True)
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
            print(f"    [{label}] attempt {bought} -> norm=({nx}, {ny})", flush=True)
        return bought

    def _goto(self, slot: ledger.Slot) -> None:
        """把页面切到指定购买位。"""
        import mlgg.bot.shop_state as shop_state

        self.switch_tab(shop_state.TAB_POSITIONS[slot.module])
        if slot.module == "daily" and slot.sub:
            self.switch_tab(shop_state.DAILY_SUBTABS[slot.sub])
            self.stage = f"每日/{shop_state.DAILY_SUBTAB_LABEL.get(slot.sub, slot.sub)}"
        elif slot.module in ("relic", "equip") and slot.sub:
            self.switch_tab(shop_state.TYPE_TABS[slot.sub])
            label = shop_state.MODULE_LABEL[slot.module]
            self.stage = f"{label}/{shop_state.TYPE_TAB_LABEL.get(slot.sub, slot.sub)}"
        else:
            self.stage = shop_state.MODULE_LABEL[slot.module]
        time.sleep(0.6)

    def _pour(self, slot: ledger.Slot) -> str:
        """在当前位反复购买，直到买不动或资源归零。

        返回 "empty"（资源已零，最该看的信号）、"spent"（买出去过但还能买）、
        或某个 REASON_*（该位确认买不动，调用方据此打标）。
        """
        if self.ore is None:
            return ledger.REASON_UNAVAILABLE

        # 每日子 tab 先看左下角的今日限购计数：买满就不用再点了。
        # 这一条能省掉大量无效点击——每日额度是按天的，本轮内不会恢复。
        if slot.module == "daily":
            limit = mlgg.bot.shop_state.read_daily_count(self.s.grab())
            used, _, total = limit.partition("/")
            if used.strip().isdigit() and total.strip().isdigit() and int(total) > 0:
                if int(used) >= int(total):
                    return ledger.REASON_DAILY_LIMIT

        before = self.bought
        if slot.module in ("relic", "equip"):
            self._invest_one(slot)
        else:
            self.buy_all(max_rounds=40, label=self.stage)

        if self.ore == 0:
            return "empty"
        if self.bought > before:
            # 买出去过，说明这个位还能吃。继续留到下轮再试，不打标。
            return "spent"
        return self._why_blocked(slot)

    def _invest_one(self, slot: ledger.Slot) -> int:
        """圣遗物/装备页的单个投入位买到底。

        这一页的「投入」按钮底色可点与不可点都是浅灰，按颜色扫描会误命中
        大片白背景（实测采掘页从 2 个误报成 13 个），所以用固定坐标 +
        蓝色描边判据逐个处理，索引也就天然稳定。
        """
        if slot.index is None or slot.index >= len(INVEST_BUTTONS):
            return 0
        nx, ny = INVEST_BUTTONS[slot.index]
        n = 0
        for _ in range(20):
            frame = self.s.grab()
            self.ore = read_resource(frame)
            if self.ore == 0:
                return n
            if not invest_button_enabled(frame, nx, ny):
                return n
            self.click(nx, ny, settle=0.6)
            n += 1
            self.bought += 1
        return n

    def _why_blocked(self, slot: ledger.Slot) -> str:
        """区分买不动的原因，决定标签多久作废。

        等级显示 LvMAX 是永久信号（给 24 小时）；今日额度是按天的（给 30 分钟）；
        判不出来的给 10 分钟，宁可多试探也不要因一次误判永久跳过。
        """
        import mlgg.vision.ocr as ocr

        try:
            texts = "".join(ocr.read_text(self.s.grab()))
        except Exception:  # noqa: BLE001 - 读不到就走保守的短 TTL
            return ledger.REASON_UNAVAILABLE
        upper = texts.upper()
        if "MAX" in upper or "满级" in texts:
            return ledger.REASON_MAX_LEVEL
        if "上限" in texts or "无法购买更多" in texts or "额度" in texts:
            return ledger.REASON_DAILY_LIMIT
        return ledger.REASON_UNAVAILABLE

    def drain(self) -> str:
        """把龙宫矿花光。返回 DRAINED / BLOCKED_ALL / UNKNOWN 三态之一。

        策略（用户指定）：按优先级遍历购买位，一次只盯一个位买到底，
        买不动了就打标、推进到下一个位。已打标的位直接跳过，
        不再重复点击——这是省掉大量无效操作的关键。

        三态必须区分清楚，因为处理方式完全不同：

          DRAINED     资源归零，正常退出探索，继续下一局
          BLOCKED_ALL 所有位都买不动但资源还有剩 —— 说明刷迷宫已经
                      没有收益了（龙宫矿花不掉就是白打），跑完这局该停
          UNKNOWN     连资源数值都读不到，无法判断，停下来让人看

        旧实现把「花不完」一律当错误返回 False 停循环（B1、B28 两次都栽在
        这里），后来改成一律返回 True 继续跑（B25）——两个方向都不对。
        正确的是分清「暂时花不完」和「永远花不完」：前者继续试下一个位，
        后者要提示用户并停止，因为再打下去只是白打。
        """
        for slot in all_slots():
            if self.ledger.is_blocked(slot):
                continue
            frame = self.s.grab()
            self.ore = read_resource(frame)
            if self.ore is None:
                return UNKNOWN
            if self.ore == 0:
                return DRAINED

            self._goto(slot)
            self.ensure_max_multiplier()
            outcome = self._pour(slot)

            if outcome == "empty":
                print("  ore drained to zero", flush=True)
                return DRAINED
            if outcome != "spent":
                self.ledger.mark(slot, outcome)
                self.ledger.save()
                print(f"  mark unpurchasable {slot.key} reason={outcome}", flush=True)

        final = read_resource(self.s.grab())
        self.ore = final
        if final == 0:
            return DRAINED
        if final is None:
            return UNKNOWN
        print(
            f"  all slots unpurchasable, ore left {final}"
            " (daily limit or level maxed)",
            flush=True,
        )
        return BLOCKED_ALL
