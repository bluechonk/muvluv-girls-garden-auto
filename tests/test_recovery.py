"""卡死恢复策略的单测。

这块逻辑只在游戏真卡住时才走到，实机无法按需复现。而它曾经静默失效过：
引用未导入的名字抛 NameError，被空 except 吞掉，脱困从来没生效过也没人发现。
所以把决策抽成纯函数 next_recovery_action，用单测锁住升级顺序与停止边界。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from mlgg.bot.loop import MAX_GAME_RESTARTS, next_recovery_action  # noqa: E402


class RecoveryTest(unittest.TestCase):
    def test_first_attempt_only_clicks_home(self):
        """第一次只点首页 tab：多数卡住是浮层遮挡，代价小的先试。"""
        self.assertEqual(next_recovery_action(1), "home")

    def test_escalates_to_restart(self):
        """点首页没用就重启游戏进程。"""
        self.assertEqual(next_recovery_action(2), "restart")

    def test_restarts_are_bounded(self):
        """重启次数有上限，超过就停手交人工，不能无限重启空转。"""
        self.assertEqual(next_recovery_action(MAX_GAME_RESTARTS + 1), "restart")
        self.assertEqual(next_recovery_action(MAX_GAME_RESTARTS + 2), "stop")

    def test_stop_is_absorbing(self):
        """进入 stop 后不会退回其他动作。"""
        for n in range(MAX_GAME_RESTARTS + 2, MAX_GAME_RESTARTS + 8):
            self.assertEqual(next_recovery_action(n), "stop")

    def test_only_one_home_step(self):
        """home 只占一次，不会反复点首页拖延重启。"""
        self.assertEqual(
            [next_recovery_action(n) for n in range(1, 4)],
            ["home", "restart", "restart"],
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
