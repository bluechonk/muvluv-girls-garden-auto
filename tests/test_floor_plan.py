"""层数计划（单层 / 区间循环）的单测。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from mlgg.bot.floor_plan import FloorPlan  # noqa: E402


class FloorPlanTest(unittest.TestCase):
    def test_single_keeps_same_floor(self):
        """单层模式：打完还在同一层。"""
        plan = FloorPlan.single(50)
        self.assertEqual(plan.next_after(50), 50)

    def test_range_advances(self):
        plan = FloorPlan.range_(10, 12)
        self.assertEqual(plan.next_after(10), 11)
        self.assertEqual(plan.next_after(11), 12)

    def test_range_wraps_at_end(self):
        """到终点后回到起点，形成循环。"""
        plan = FloorPlan.range_(10, 12)
        self.assertEqual(plan.next_after(12), 10)

    def test_range_normalizes_reversed_input(self):
        """用户把起止写反了也要能工作。"""
        plan = FloorPlan.range_(12, 10)
        self.assertEqual(plan.start, 10)
        self.assertEqual(plan.end, 12)

    def test_inactive_keeps_floor(self):
        plan = FloorPlan()
        self.assertFalse(plan.active)
        self.assertEqual(plan.next_after(77), 77)

    def test_validate_ok(self):
        self.assertIsNone(FloorPlan.single(50).validate())
        self.assertIsNone(FloorPlan.range_(10, 20).validate())
        self.assertIsNone(FloorPlan().validate())

    def test_validate_rejects_half_range(self):
        self.assertIsNotNone(FloorPlan(start=10).validate())
        self.assertIsNotNone(FloorPlan(end=20).validate())

    def test_validate_rejects_zero(self):
        self.assertIsNotNone(FloorPlan.single(0).validate())


if __name__ == "__main__":
    unittest.main(verbosity=2)
