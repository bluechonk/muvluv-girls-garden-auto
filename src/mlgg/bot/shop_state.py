"""调装页状态采集与缓存。

记录四个模块（每日 / 采掘 / 圣遗物 / 类型装备）里每一项的：
  - 名称
  - 当前等级 / 满级（每日页没有等级，只有持有数）
  - 是否还能购买（按钮可点）
  - 价格（宝石数）

为什么用 OCR 而不是像素判据：等级是「Lv36/40」这种变长文本，
按钮价格是变长数字，颜色扫描分不出数值。OCR 带坐标返回，
可以按纵向位置把「名称」和它的「等级 / 价格」配对。

缓存策略：10 分钟内复用上次读取结果。调装页每次探索结束都会进，
但等级变化很慢，每 10 分钟真正读一次足够，避免每次都跑 OCR。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import mlgg.vision.detect
from mlgg.vision.detect import Frame
from mlgg.vision import ocr

# 缓存有效期：10 分钟
CACHE_TTL = 600.0

# 缓存落盘位置，与 config 同级
CACHE_PATH = Path(__file__).resolve().parents[3] / "config" / "shop_state.json"

# 四个主模块的 tab 坐标。用 OCR 读出的文字中心实测校准——
# 原来配的 0.425/0.525/0.625 分别偏了 0.016/0.035/0.054，
# 越往下偏得越多，导致点不中后三个 tab，所有模块都读到每日页的内容。
TAB_POSITIONS = {
    "daily": (0.0637, 0.3224),
    "equip": (0.0645, 0.4413),
    "dig": (0.0649, 0.5601),
    "relic": (0.0645, 0.6790),
}

MODULE_ORDER = ["daily", "dig", "relic", "equip"]
MODULE_LABEL = {
    "daily": "每日",
    "dig": "采掘",
    "relic": "圣遗物",
    "equip": "类型装备",
}

# 每日页的四个子 tab。坐标用 OCR 读出的文字中心实测校准，
# 原来配的 0.428/0.545 偏了 5~10px，点在按钮边缘外导致切 tab 失败。
DAILY_SUBTABS = {
    "report1": (0.1932, 0.1721),
    "report2": (0.3130, 0.1721),
    "disk": (0.4324, 0.1721),
    "unit": (0.5530, 0.1721),
}
DAILY_SUBTAB_ORDER = ["report2", "report1", "disk", "unit"]
DAILY_SUBTAB_LABEL = {
    "report2": "技能报告II",
    "report1": "技能报告I",
    "disk": "磁盘",
    "unit": "单元",
}

# 采掘/圣遗物/类型装备页顶部的类型 tab，坐标与每日子 tab 相同
TYPE_TABS = {
    "physical": (0.1928, 0.1728),
    "en": (0.3130, 0.1721),
    "agile": (0.4324, 0.1728),
}
TYPE_TAB_ORDER = ["physical", "en", "agile"]
TYPE_TAB_LABEL = {
    "physical": "物理型",
    "en": "EN型",
    "agile": "敏捷型",
}

_LEVEL_RE = re.compile(r"Lv\s*(\d+)\s*/\s*(\d+)", re.IGNORECASE)
_LEVEL_MAX_RE = re.compile(r"Lv\s*MAX", re.IGNORECASE)
_HOLD_RE = re.compile(r"持有数\s*(\d+)")


@dataclass
class ItemState:
    """单个购买/强化项的状态。"""

    name: str
    level: int | None = None          # 当前等级；每日页为 None
    level_max: int | None = None      # 满级；每日页为 None
    at_max: bool = False              # 是否已满级
    price: int | None = None          # 需要多少宝石
    hold: int | None = None           # 每日页的持有数
    buyable: bool = False             # 当前是否还能买

    @property
    def filled(self) -> bool:
        """这一项是否已经填满（满级，或不可再买）。"""
        if self.at_max:
            return True
        if self.level is not None and self.level_max is not None:
            return self.level >= self.level_max
        return not self.buyable


@dataclass
class ModuleState:
    """一个模块（或每日页的一个子 tab）的状态。"""

    key: str
    label: str
    items: list[ItemState] = field(default_factory=list)

    @property
    def filled(self) -> bool:
        return all(i.filled for i in self.items) if self.items else True


@dataclass
class ShopState:
    """整页状态快照。"""

    ts: float
    resource: int | None
    daily_count: str = ""             # 「0/12」这种今日购买次数
    modules: dict[str, ModuleState] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "ts": self.ts,
            "resource": self.resource,
            "daily_count": self.daily_count,
            "modules": {k: asdict(v) for k, v in self.modules.items()},
        }

    @classmethod
    def from_dict(cls, d: dict) -> "ShopState":
        modules = {}
        for k, v in d.get("modules", {}).items():
            items = [ItemState(**i) for i in v.get("items", [])]
            modules[k] = ModuleState(key=v["key"], label=v["label"], items=items)
        return cls(
            ts=d.get("ts", 0.0),
            resource=d.get("resource"),
            daily_count=d.get("daily_count", ""),
            modules=modules,
        )


# 这些是页面上的操作按钮或说明文字，不是可购买条目
_NON_ITEM_WORDS = ("详情", "中断探索", "完成", "购买次数上限", "今日购买次数", "调装进度")

# 名称后面常跟的属性后缀，OCR 有时会漏掉，用等级所在组的其他块补全
_NAME_KEYWORDS = ("技能报告", "圣遗物", "采掘效率", "装备", "电池", "发动机")


def _parse_item_fields(boxes: list[ocr.TextBox]) -> ItemState:
    """从一组属于同一条目的文本块里解析出状态。"""
    item = ItemState(name="")
    name_parts: list[str] = []
    for b in boxes:
        t = b.text.strip()
        if _LEVEL_MAX_RE.search(t):
            item.at_max = True
        m = _LEVEL_RE.search(t)
        if m:
            item.level = int(m.group(1))
            item.level_max = int(m.group(2))
        m = _HOLD_RE.search(t)
        if m:
            item.hold = int(m.group(1))
        # 纯数字且不是等级里的数字，视为价格
        if t.isdigit() and not _LEVEL_RE.search(t) and item.price is None:
            item.price = int(t)
        if any(k in t for k in _NAME_KEYWORDS):
            name_parts.append(t)

    # 同一组里可能有「圣遗物」和「【HP】」两块，拼起来才是完整名称
    item.name = "".join(name_parts) if name_parts else ""
    return item


def _group_into_items(boxes: list[ocr.TextBox]) -> list[list[ocr.TextBox]]:
    """把文本块按「列 × 行」聚成条目。

    页面是 2 列布局，左列条目中心 x≈390、右列 x≈950，两列同一行的 y 很接近。
    如果只按 y 分组，左右两列的条目会被并成一组（实测「LvMAX」和「Lv36/40」
    因此混在一起）。所以先按 x 分左右列，再在每列内按 y 分条目。

    条目的横向跨度约 560px，以内容区中线 0.56 为界分左右。
    """
    if not boxes:
        return []

    # 用所有块的实际 x 范围推算中线，避免依赖窗口尺寸
    all_x0 = min(b.x0 for b in boxes)
    all_x1 = max(b.x1 for b in boxes)
    mid_x = (all_x0 + all_x1) / 2

    left = [b for b in boxes if b.cx < mid_x]
    right = [b for b in boxes if b.cx >= mid_x]

    def split_rows(col: list[ocr.TextBox], tol: float) -> list[list[ocr.TextBox]]:
        if not col:
            return []
        col = sorted(col, key=lambda b: b.cy)
        groups: list[list[ocr.TextBox]] = []
        cur = [col[0]]
        for b in col[1:]:
            if abs(b.cy - cur[-1].cy) <= tol:
                cur.append(b)
            else:
                groups.append(cur)
                cur = [b]
        groups.append(cur)
        return groups

    # 条目高度约 100px，同一列内相邻条目的 y 差约 135px，容差取 60
    return split_rows(left, 60.0) + split_rows(right, 60.0)


# 未解锁子 tab 被点击时弹出的提示文字
_LOCKED_HINT = "通关区域"


def _switch_and_settle(session, pos: tuple[float, float], wait: float = 1.4) -> Frame:
    """切 tab 并等画面稳定，返回稳定后的截图。

    单纯 sleep 固定时长不够可靠：切 tab 后内容有淡入动画，
    过早截图会读到上一个 tab 的残留（实测采掘页的内容被读进了圣遗物页）。
    这里轮询到连续两帧一致才认为稳定。
    """
    import mlgg.core.input

    mlgg.core.input.click_norm_preserving_cursor(session.rect, pos[0], pos[1])
    prev = None
    stable = 0
    deadline = time.time() + 5.0
    frame = session.grab()
    while time.time() < deadline:
        time.sleep(0.3)
        frame = session.grab()
        sig = _frame_signature(frame)
        if prev is not None and sig == prev:
            stable += 1
            if stable >= 1:
                break
        else:
            stable = 0
        prev = sig
    time.sleep(max(0.0, wait - 0.6))
    return session.grab()


def _frame_signature(frame: Frame) -> bytes:
    """取内容区采样点指纹，用于判断画面是否稳定。"""
    xa, ya = int(0.15 * frame.width), int(0.25 * frame.height)
    xb, yb = int(0.85 * frame.width), int(0.70 * frame.height)
    buf = bytearray()
    for y in range(ya, yb, 12):
        for x in range(xa, xb, 12):
            buf.extend(frame.pixel(x, y))
    return bytes(buf)


def _is_locked_hint(frame: Frame) -> bool:
    """画面中部是否出现「通关区域 XXX 后解锁」这类锁定提示。

    磁盘/单元子 tab 需要通关区域 100 层才解锁，点击后不切换，
    而是在画面中间弹一条提示。
    """
    texts = mlgg.vision.ocr.read_text(frame, roi=(0.20, 0.35, 0.85, 0.62))
    return any(_LOCKED_HINT in t for t in texts)


def read_module(frame: Frame, key: str, label: str) -> ModuleState:
    """读取当前显示模块的状态。

    只取内容区（排除左侧 tab 列与底部按钮条），避免把 tab 文字当成条目。
    """
    boxes = mlgg.vision.ocr.read_items(frame, roi=(0.13, 0.19, 0.99, 0.80))
    groups = _group_into_items(boxes)
    items: list[ItemState] = []
    for g in groups:
        st = _parse_item_fields(g)
        if not st.name:
            continue
        # 过滤掉页面按钮与说明文字
        if any(w in st.name for w in _NON_ITEM_WORDS):
            continue
        # 有「购买」或「强化」或「投入」字样说明按钮存在
        joined = " ".join(b.text for b in g)
        st.buyable = any(w in joined for w in ("购买", "强化", "投入"))
        items.append(st)
    return ModuleState(key=key, label=label, items=items)


def read_daily_count(frame: Frame) -> str:
    """读取「今日购买次数：0/12」。"""
    boxes = mlgg.vision.ocr.read_items(frame, roi=(0.13, 0.80, 0.75, 0.90))
    for b in boxes:
        m = re.search(r"(\d+)\s*/\s*(\d+)", b.text)
        if m:
            return f"{m.group(1)}/{m.group(2)}"
    return ""


def load_cache() -> ShopState | None:
    """读缓存，过期返回 None。"""
    if not CACHE_PATH.is_file():
        return None
    try:
        d = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        st = ShopState.from_dict(d)
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if time.time() - st.ts > CACHE_TTL:
        return None
    return st


def save_cache(st: ShopState) -> None:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        CACHE_PATH.write_text(
            json.dumps(st.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        pass


def collect(session) -> ShopState:
    """遍历四个模块采集完整状态。

    需要真实点击切 tab，所以会操作游戏界面；调用方应确保当前已在调装页。
    每日页要额外遍历四个子 tab。

    每次切 tab 后都要等页面渲染完再截图，否则会读到上一个 tab 的内容
    （实测不等刷新会导致四个子 tab 读到同一份数据，条目重复 4 遍）。
    """
    import mlgg.bot.shop

    sp = mlgg.bot.shop.Shop(session)
    modules: dict[str, ModuleState] = {}

    # 每日页：四个子 tab 各读一次，合成一个模块
    daily_items: list[ItemState] = []
    _switch_and_settle(session, TAB_POSITIONS["daily"])
    for sub_key in DAILY_SUBTAB_ORDER:
        label = DAILY_SUBTAB_LABEL[sub_key]
        frame = _switch_and_settle(session, DAILY_SUBTABS[sub_key])
        # 未解锁的子 tab（磁盘/单元需通关区域 100 层）点了会弹「通关区域 X 后解锁」，
        # 内容不切换。识别到提示就跳过，避免把同一份内容重复记多次。
        if _is_locked_hint(frame):
            print(f"    子 tab {label} 未解锁，跳过", flush=True)
            continue
        sub = read_module(frame, sub_key, label)
        for it in sub.items:
            it.name = f"[{label}] {it.name}"
        daily_items.extend(sub.items)
    modules["daily"] = ModuleState(key="daily", label=MODULE_LABEL["daily"], items=daily_items)

    # 其余三个模块。采掘没有类型 tab；圣遗物和类型装备各有物理型/EN型/敏捷型三个，
    # 三者的条目完全不同（同一等级体系但不同装备），必须都采。
    frame = _switch_and_settle(session, TAB_POSITIONS["dig"])
    modules["dig"] = read_module(frame, "dig", MODULE_LABEL["dig"])

    for key in ("relic", "equip"):
        _switch_and_settle(session, TAB_POSITIONS[key])
        merged: list[ItemState] = []
        for type_key in TYPE_TAB_ORDER:
            frame = _switch_and_settle(session, TYPE_TABS[type_key])
            sub = read_module(frame, type_key, TYPE_TAB_LABEL[type_key])
            for it in sub.items:
                it.name = f"[{TYPE_TAB_LABEL[type_key]}] {it.name}"
            merged.extend(sub.items)
        modules[key] = ModuleState(key=key, label=MODULE_LABEL[key], items=merged)

    frame = session.grab()
    return ShopState(
        ts=time.time(),
        resource=mlgg.bot.shop.read_resource(frame),
        daily_count=read_daily_count(frame),
        modules=modules,
    )


def describe(st: ShopState) -> str:
    """输出人类可读的状态摘要。"""
    lines = [f"资源 {st.resource}  今日次数 {st.daily_count or '?'}"]
    for key in MODULE_ORDER:
        m = st.modules.get(key)
        if m is None:
            continue
        lines.append(f"  {m.label}（{'已满' if m.filled else '未满'}）")
        for it in m.items:
            if it.level is not None:
                lv = f"Lv{it.level}/{it.level_max}"
            elif it.at_max:
                lv = "LvMAX"
            elif it.hold is not None:
                lv = f"持有{it.hold}"
            else:
                lv = "-"
            price = f"{it.price}宝石" if it.price is not None else "-"
            lines.append(f"    {it.name:20s} {lv:10s} {price:8s} {'可买' if it.buyable else '不可买'}")
    return "\n".join(lines)
