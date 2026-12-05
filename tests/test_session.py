"""Session 构造完整性测试。

踩过的坑：wait_foreground 读 self.should_stop，但该字段只在主循环里
「controller 不为 None 时」才注入。CLI 不传 controller，属性根本不存在，
长跑跑到「游戏不在前台」分支就抛 AttributeError，被 except 记成
「页面动作异常」——不崩但功能失效，很难发现。

这类「属性在别处赋值、某条路径没赋值」的遗漏，靠读代码容易漏，
所以直接构造一个 Session 检查字段齐全。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from mlgg.bot.loop import Session  # noqa: E402


def fake_geo():
    return SimpleNamespace(
        hwnd=0x1234,
        pid=1,
        window={"left": 0, "top": 0},
        client_origin={"x": 0, "y": 0},
        client_local={"width": 1303, "height": 733},
    )


def make_session() -> Session:
    """造一个不依赖真实游戏窗口的 Session。

    Session(autostart=False) 会走 refresh_window 枚举窗口，
    CI 上没有游戏进程，所以整条窗口链路都要 mock 掉。
    """
    with mock.patch("mlgg.core.window.find_pids", return_value=[1]), \
         mock.patch("mlgg.core.window.enum_windows", return_value=[]), \
         mock.patch("mlgg.core.window.pick_game_window", return_value=fake_geo()):
        return Session(autostart=False, yield_to_user=False)


class SessionFieldsTest(unittest.TestCase):
    def test_runtime_fields_all_initialized(self):
        """运行期会被读到的字段必须在 __init__ 里就有值。

        只靠「主循环注入」不够：CLI 路径不注入 controller，
        等待前台的代码仍会读 should_stop。
        """
        sess = make_session()
        for field in ("hwnd", "rect", "offset", "guard", "should_stop",
                      "waiting_foreground"):
            self.assertTrue(
                hasattr(sess, field),
                f"Session 缺少字段 {field}，某条执行路径会 AttributeError",
            )

    def test_wait_foreground_works_without_controller(self):
        """没注入 controller 时真的走一遍 wait_foreground，不能抛 AttributeError。

        之前就是这里崩的：should_stop 只在主循环 controller 不为 None 时赋值，
        CLI 路径下属性不存在，而 wait_foreground 无条件读它。
        """
        sess = make_session()
        self.assertIsNone(sess.should_stop)
        # 游戏在前台：应立即返回，不进等待循环
        with mock.patch.object(sess, "is_foreground", return_value=True):
            self.assertTrue(sess.wait_foreground(timeout=0.1))

    def test_wait_foreground_times_out_without_controller(self):
        """游戏一直不在前台时应超时放弃，而不是因为缺属性崩溃。"""
        sess = make_session()
        with mock.patch.object(sess, "is_foreground", return_value=False), \
             mock.patch.object(sess, "ensure_alive", return_value=True):
            self.assertFalse(sess.wait_foreground(timeout=0.3))
        # 放弃后必须置标志，主循环才不会把它当成程序卡死
        self.assertTrue(sess.waiting_foreground)

    def test_waiting_flag_starts_false(self):
        """初始不应处于「等待前台」状态，否则第一轮会被当成用户在忙。"""
        self.assertFalse(make_session().waiting_foreground)


class MinimizedWindowTest(unittest.TestCase):
    """窗口最小化时的报错必须说清原因。

    最小化后客户区尺寸为 0，pick_game_window 会把它过滤掉，
    调用方只拿到 None。若直接崩在属性访问上，用户完全看不出是
    「窗口最小化了」还是「游戏没开」。
    """

    def _refresh_with(self, windows):
        sess = Session.__new__(Session)
        with mock.patch("mlgg.core.window.find_pids", return_value=[1]), \
             mock.patch("mlgg.core.window.enum_windows", return_value=windows), \
             mock.patch("mlgg.core.window.pick_game_window", return_value=None):
            sess.refresh_window()

    def test_minimized_window_reports_reason(self):
        win = SimpleNamespace(visible=True, minimized=True)
        with self.assertRaises(SystemExit) as ctx:
            self._refresh_with([win])
        self.assertIn("最小化", str(ctx.exception))

    def test_no_window_at_all(self):
        with self.assertRaises(SystemExit) as ctx:
            self._refresh_with([])
        self.assertNotIn("最小化", str(ctx.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
