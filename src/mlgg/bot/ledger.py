"""购买账本：记录哪些购买位已经买不动了，下次直接跳过。

为什么需要它：龙宫矿必须在探索内花光，否则退出时被系统回收等于白打。
但「花不光」有两种原因——等级拉满（永久）和今日额度用尽（按天重置）。
两种都不该继续反复点击：实测旧实现每次进调装页都把四个模块连同各子 tab
全扫一遍，光无效点击和 OCR 就要一两分钟，而且结果每次都一样。

做法是边买边打标：某个购买位买不动了就记下来，下次跳过它。
标签不是永久有效——游戏可能给新额度或解锁更高等级，所以按原因设不同 TTL，
过期后重新试探一次。

粒度分四级（用户要求）：

  每日     子 tab 级（技能报告II / 技能报告I / 磁盘 / 单元）
  采掘     具体项级（资金 / 训练报告 / 技术报告）
  圣遗物   类型 tab × 购买位索引
  类型装备 类型 tab × 购买位索引

比「整个模块」细是因为资金满级不代表训练报告也满；
比「只到子 tab」细是因为圣遗物一个 tab 下有 5 个投入位，
某一件满了其他件还能投。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

# 买不动的原因。TTL 按原因分，因为它们的恢复周期完全不同。
REASON_MAX_LEVEL = "max_level"      # 等级拉满，游戏不更新就不会变
REASON_DAILY_LIMIT = "daily_limit"  # 今日限购次数用尽，按天重置
REASON_UNAVAILABLE = "unavailable"  # 按钮在但点不动（素材不足等），恢复时机不明

# 各原因的标签有效期（秒）。
# 满级给 24 小时：等级上限变动是版本级事件，一天试探一次足够。
# 今日额度给 30 分钟：重置点通常在某个整点，30 分钟能保证跨过后
#   很快恢复尝试，代价只是偶尔多试探一次。
# 时机不明的给 10 分钟：宁可多试探，也不要因为一个误判永久跳过。
TTL_BY_REASON = {
    REASON_MAX_LEVEL: 24 * 3600.0,
    REASON_DAILY_LIMIT: 30 * 60.0,
    REASON_UNAVAILABLE: 10 * 60.0,
}

LEDGER_PATH = Path(__file__).resolve().parents[3] / "config" / "purchase_ledger.json"


@dataclass(frozen=True)
class Slot:
    """一个购买位。

    module 是四个主模块之一（daily/dig/relic/equip）；
    sub 是子 tab 或类型 tab 的 key，采掘按项名、每日按子 tab key；
    index 是同一 sub 内的第几个购买位，None 表示该 sub 只有一个逻辑位
    或者用名称即可区分。
    """

    module: str
    sub: str = ""
    index: int | None = None

    @property
    def key(self) -> str:
        idx = "" if self.index is None else str(self.index)
        return f"{self.module}|{self.sub}|{idx}"

    @classmethod
    def from_key(cls, key: str) -> Slot:
        module, sub, idx = key.split("|", 2)
        return cls(module=module, sub=sub, index=int(idx) if idx else None)


@dataclass
class Mark:
    """一个购买位的打标记录。"""

    reason: str
    ts: float

    def ttl(self) -> float:
        return TTL_BY_REASON.get(self.reason, TTL_BY_REASON[REASON_UNAVAILABLE])

    def expired(self, now: float | None = None) -> bool:
        return (now or time.time()) - self.ts >= self.ttl()


@dataclass
class PurchaseLedger:
    """购买位标签集合。落盘是为了跨进程重启保留——
    挂机脚本经常需要重启，每次重新试探一遍已买满的项很浪费。
    """

    marks: dict[str, Mark] = field(default_factory=dict)
    path: Path = LEDGER_PATH

    def mark(self, slot: Slot, reason: str) -> None:
        self.marks[slot.key] = Mark(reason=reason, ts=time.time())

    def is_blocked(self, slot: Slot, now: float | None = None) -> bool:
        """该位是否处于「已确认买不动」状态。过期标签视为未打标，重新试探。"""
        m = self.marks.get(slot.key)
        if m is None:
            return False
        if m.expired(now):
            del self.marks[slot.key]
            return False
        return True

    def blocked_count(self, now: float | None = None) -> int:
        return sum(1 for k in list(self.marks) if not self.marks[k].expired(now))

    def clear(self) -> None:
        self.marks.clear()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {k: {"reason": v.reason, "ts": v.ts} for k, v in self.marks.items()}
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    @classmethod
    def load(cls, path: Path = LEDGER_PATH) -> PurchaseLedger:
        if not path.is_file():
            return cls(path=path)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            # 账本坏了不影响正确性（最坏是多试探几次），重建即可
            return cls(path=path)
        marks = {
            k: Mark(reason=v["reason"], ts=float(v["ts"]))
            for k, v in raw.items()
            if isinstance(v, dict) and "reason" in v and "ts" in v
        }
        return cls(marks=marks, path=path)
