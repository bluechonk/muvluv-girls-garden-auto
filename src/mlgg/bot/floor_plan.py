"""层数选择与区间推进。

用户可指定「只打第 N 层」或「从 A 层打到 B 层」。
- 指定层：每次进迷宫探索页都切到该层，打完继续在同一层重开。
- 区间：从 A 打到 B，每打完一层往上推一层，到 B 后回到 A 继续循环。

状态记在内存里，不落盘——层数区间是本次运行的选择，
进程重启后从区间起点重新开始是合理行为。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class FloorPlan:
    """层数计划。

    start / end 都为 None 表示不干预，打游戏当前显示的层。
    start == end 表示只打这一层。
    start < end 表示区间，逐层推进。
    """

    start: int | None = None
    end: int | None = None

    @classmethod
    def single(cls, floor: int) -> FloorPlan:
        return cls(start=floor, end=floor)

    @classmethod
    def range_(cls, start: int, end: int) -> FloorPlan:
        lo, hi = min(start, end), max(start, end)
        return cls(start=lo, end=hi)

    @property
    def active(self) -> bool:
        return self.start is not None

    def validate(self) -> str | None:
        """返回错误信息，None 表示合法。"""
        if self.start is None and self.end is None:
            return None
        if self.start is None or self.end is None:
            return "层数区间的起止必须同时给出"
        if self.start < 1:
            return "层数必须从 1 开始"
        if self.start > self.end:
            return "起始层不能大于结束层"
        return None

    def next_after(self, floor: int) -> int:
        """打完 floor 层后下一局该打哪层。

        区间内逐层 +1，到终点后回到起点，形成循环。
        单层模式始终返回同一层。
        """
        if not self.active or self.start is None or self.end is None:
            return floor
        if self.start == self.end:
            return self.start
        if floor >= self.end:
            return self.start
        return floor + 1
