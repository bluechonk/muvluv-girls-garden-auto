"""层数读取与切换的单测。

真实识别依赖游戏窗口，这里只测纯逻辑：
1. 识别文本解析（`1.78` / `17 8` 这类要拼回 178）
2. select_floor 的方向选择、批量推进、端点停滞
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from mlgg.bot import maze  # noqa: E402


class ParseFloorTest(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(maze._parse_floor("178"), 178)

    def test_with_dot(self):
        """补白边会让识别结果变成 `1.78`，必须拼回 178 而不是取 1。"""
        self.assertEqual(maze._parse_floor("1.78"), 178)

    def test_with_space(self):
        self.assertEqual(maze._parse_floor("17 8"), 178)

    def test_single_digit(self):
        self.assertEqual(maze._parse_floor("7"), 7)

    def test_no_digits(self):
        self.assertIsNone(maze._parse_floor("abc"))

    def test_empty(self):
        self.assertIsNone(maze._parse_floor(""))

    def test_too_long_rejected(self):
        """四位以上视为误读，避免把装饰线读成数字后返回离谱值。"""
        self.assertIsNone(maze._parse_floor("12345"))


class _FakeSession:
    """用可编程的层数序列模拟游戏：每次 grab 返回下一个值。"""

    def __init__(self, floors):
        self._floors = list(floors)
        self._i = 0
        self.clicks = []

    def grab(self):
        v = self._floors[min(self._i, len(self._floors) - 1)]
        self._i += 1
        return v

    def click_norm(self, nx, ny):
        self.clicks.append((nx, ny))


class SelectFloorTest(unittest.TestCase):
    def _patch(self, values):
        """把 read_floor 换成按 values 序列返回，避免真实 OCR。"""
        it = iter(values)
        return mock.patch.object(maze, "read_floor", lambda frame: next(it, None))

    def test_noop_when_already_there(self):
        sess = _FakeSession([50])
        with self._patch([50]):
            self.assertTrue(maze.select_floor(sess, 50))
        self.assertEqual(sess.clicks, [])

    def test_click_right_to_increase(self):
        sess = _FakeSession([0] * 20)
        # 读 40，点一下读到 45（一次点击可能多步），命中
        with self._patch([40, 45]):
            self.assertTrue(maze.select_floor(sess, 45))
        self.assertTrue(all(pos == maze.ARROW_RIGHT for pos in sess.clicks))

    def test_click_left_to_decrease(self):
        sess = _FakeSession([0] * 20)
        with self._patch([45, 40]):
            self.assertTrue(maze.select_floor(sess, 40))
        self.assertTrue(all(pos == maze.ARROW_LEFT for pos in sess.clicks))

    def test_one_click_can_advance_multiple(self):
        """一次点击可能推进多步，算法必须靠回读而不是计数。"""
        sess = _FakeSession([0] * 20)
        with self._patch([40, 48, 53]):
            self.assertTrue(maze.select_floor(sess, 53))
        self.assertEqual(len(sess.clicks), 2)

    def test_gives_up_at_boundary(self):
        """端点停住不再变，连点两次没动就放弃，不无限空转。"""
        sess = _FakeSession([0] * 50)
        with self._patch([1, 1, 1, 1, 1, 1]):
            self.assertFalse(maze.select_floor(sess, 50))

    def test_returns_false_when_unreadable(self):
        sess = _FakeSession([0] * 5)
        with self._patch([None]):
            self.assertFalse(maze.select_floor(sess, 50))


if __name__ == "__main__":
    unittest.main(verbosity=2)
