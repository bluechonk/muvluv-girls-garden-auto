"""购买账本与按位购买策略的单测。

覆盖三件事：
1. 标签的打标 / 跳过 / 按原因分 TTL 过期
2. 落盘与加载，以及文件损坏时的降级
3. drain 按优先级推进、跳过已打标的位、全满时给出正确结局

第 3 项用假的 session 与购买函数，不依赖真实游戏窗口——
CI 上没有游戏，而且真实购买路径要跑几分钟。
"""

from __future__ import annotations

import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from mlgg.bot import ledger, shop  # noqa: E402


class SlotTest(unittest.TestCase):
    def test_key_roundtrip(self):
        """key 要能无损还原成 Slot，落盘靠的就是这个字符串。"""
        for slot in (
            ledger.Slot("daily", "report2"),
            ledger.Slot("dig", "", 0),
            ledger.Slot("relic", "physical", 4),
        ):
            self.assertEqual(ledger.Slot.from_key(slot.key), slot)

    def test_different_slots_have_different_keys(self):
        """同一个类型 tab 下不同购买位必须区分开，否则打标会互相覆盖。"""
        keys = {ledger.Slot("relic", "physical", i).key for i in range(5)}
        self.assertEqual(len(keys), 5)


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.led = ledger.PurchaseLedger()
        self.slot = ledger.Slot("daily", "report1")

    def test_unmarked_slot_is_not_blocked(self):
        self.assertFalse(self.led.is_blocked(self.slot))

    def test_marked_slot_is_blocked(self):
        self.led.mark(self.slot, ledger.REASON_DAILY_LIMIT)
        self.assertTrue(self.led.is_blocked(self.slot))

    def test_daily_limit_expires_in_30_min(self):
        """今日额度是按天重置的，标签不能永久有效。"""
        self.led.mark(self.slot, ledger.REASON_DAILY_LIMIT)
        self.assertFalse(self.led.is_blocked(self.slot, now=time.time() + 31 * 60))

    def test_max_level_expires_in_24_hours(self):
        """满级是永久信号，30 分钟就重探纯属浪费。"""
        slot = ledger.Slot("dig", "", 0)
        self.led.mark(slot, ledger.REASON_MAX_LEVEL)
        self.assertTrue(self.led.is_blocked(slot, now=time.time() + 30 * 60))
        self.assertFalse(self.led.is_blocked(slot, now=time.time() + 25 * 3600))

    def test_expired_mark_is_removed(self):
        """过期标签要真的删掉，否则 blocked_count 会虚高，
        GUI 上「已标记 N 项」会越积越多对不上实况。"""
        self.led.mark(self.slot, ledger.REASON_UNAVAILABLE)
        self.led.is_blocked(self.slot, now=time.time() + 11 * 60)
        self.assertEqual(len(self.led.marks), 0)

    def test_blocked_count_ignores_expired(self):
        self.led.mark(ledger.Slot("daily", "report1"), ledger.REASON_UNAVAILABLE)
        self.led.mark(ledger.Slot("daily", "unit"), ledger.REASON_MAX_LEVEL)
        # 11 分钟后：unavailable 过期，max_level 仍在
        self.assertEqual(self.led.blocked_count(now=time.time() + 11 * 60), 1)

    def test_save_and_load(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "ledger.json"
            led = ledger.PurchaseLedger(path=path)
            led.mark(self.slot, ledger.REASON_DAILY_LIMIT)
            led.save()
            loaded = ledger.PurchaseLedger.load(path)
            self.assertTrue(loaded.is_blocked(self.slot))
            self.assertEqual(loaded.marks[self.slot.key].reason, ledger.REASON_DAILY_LIMIT)

    def test_corrupt_file_falls_back_to_empty(self):
        """账本坏了不影响正确性（最坏是多试探几次），必须能自愈。"""
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "ledger.json"
            path.write_text("{ not json", encoding="utf-8")
            self.assertEqual(len(ledger.PurchaseLedger.load(path).marks), 0)

    def test_missing_file_is_ok(self):
        with tempfile.TemporaryDirectory() as d:
            led = ledger.PurchaseLedger.load(Path(d) / "nope.json")
            self.assertEqual(len(led.marks), 0)


class SlotOrderTest(unittest.TestCase):
    def test_daily_comes_first(self):
        """优先级必须是 每日 -> 采掘 -> 圣遗物 -> 类型装备（用户指定）。"""
        order = [s.module for s in shop.all_slots()]
        self.assertEqual(order[:4], ["daily"] * 4)
        self.assertEqual(
            [order.index("daily"), order.index("dig"), order.index("relic"), order.index("equip")],
            [0, 4, 9, 24],
        )

    def test_report2_before_report1(self):
        """技能报告II 比 I 划算，要排在前面。"""
        subs = [s.sub for s in shop.all_slots() if s.module == "daily"]
        self.assertEqual(subs[0], "report2")
        self.assertEqual(subs[1], "report1")

    def test_no_duplicate_keys(self):
        keys = [s.key for s in shop.all_slots()]
        self.assertEqual(len(keys), len(set(keys)))


class _FakeFrame:
    width = 1303
    height = 733

    def pixel(self, x, y):
        return 10, 10, 10


class _FakeSession:
    """只满足 Shop 用到的接口。

    资源数值靠 pop_ore() 供数：drain 里每次读资源都消耗一个值，
    读到底就重复最后一个——这样能模拟「买了几次才花完」的序列。
    """

    rect = None

    def __init__(self, ore_sequence):
        self._seq = list(ore_sequence)
        self._i = 0
        self.clicks = []

    def grab(self):
        f = _FakeFrame()
        f.session = self
        return f

    def click_norm(self, nx, ny):
        self.clicks.append((nx, ny))

    def pop_ore(self):
        v = self._seq[min(self._i, len(self._seq) - 1)]
        self._i += 1
        return v


class DrainTest(unittest.TestCase):
    """drain 的三种结局与跳过逻辑。"""

    def setUp(self):
        # drain 会 save()，账本必须指向临时文件，
        # 否则测试会污染真实的 config/purchase_ledger.json
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._path = Path(self._tmp.name) / "ledger.json"
        # read_resource 走 OCR，假帧读不出任何东西。
        # 换成从 session 的序列取数，才能测出 drain 的分支逻辑。
        patcher = mock.patch.object(
            shop, "read_resource", lambda frame: frame.session.pop_ore()
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _make_shop(self, ore_sequence):
        sess = _FakeSession(ore_sequence)
        sp = shop.Shop.__new__(shop.Shop)
        sp.s = sess
        sp.ore = None
        sp.bought = 0
        sp.stage = ""
        sp.filled = {}
        sp.ledger = ledger.PurchaseLedger(path=self._path)
        return sp, sess

    def test_returns_drained_when_ore_zero(self):
        sp, _ = self._make_shop([0])
        self.assertEqual(sp.drain(), shop.DRAINED)

    def test_skips_marked_slots(self):
        """已打标的位不能再点——这是省掉无效点击的核心。"""
        sp, sess = self._make_shop([100, 100, 100])
        for s in shop.all_slots():
            sp.ledger.mark(s, ledger.REASON_MAX_LEVEL)
        result = sp.drain()
        self.assertEqual(result, shop.BLOCKED_ALL)
        self.assertEqual(sess.clicks, [])

    def test_blocked_all_when_nothing_purchasable(self):
        """所有位都买不动但资源有剩，必须是 BLOCKED_ALL 而不是 DRAINED。

        这个区分决定循环是否停止：误判成 DRAINED 会一直白打下去。
        """
        sp, _ = self._make_shop([300])
        sp._goto = lambda slot: None
        sp.ensure_max_multiplier = lambda: True
        sp._pour = lambda slot: ledger.REASON_MAX_LEVEL
        self.assertEqual(sp.drain(), shop.BLOCKED_ALL)

    def test_stops_early_once_ore_empties(self):
        """资源一归零立即返回，不该把剩下的位也走一遍。"""
        sp, _ = self._make_shop([100, 0])
        calls = []
        sp._goto = lambda slot: calls.append(slot.key)
        sp.ensure_max_multiplier = lambda: True
        sp._pour = lambda slot: "empty"
        self.assertEqual(sp.drain(), shop.DRAINED)
        self.assertEqual(len(calls), 1)

    def test_marks_only_after_genuinely_blocked(self):
        """买出去过（spent）的位不能打标——它还能吃，下轮还要来。"""
        sp, _ = self._make_shop([100, 100])
        sp._goto = lambda slot: None
        sp.ensure_max_multiplier = lambda: True
        sp._pour = lambda slot: "spent"
        seen = []

        def pour(slot):
            seen.append(slot.key)
            if len(seen) >= 2:
                return ledger.REASON_MAX_LEVEL
            return "spent"

        sp._pour = pour
        sp.drain()
        # 第一个位 spent 不该被标记
        self.assertFalse(sp.ledger.is_blocked(shop.all_slots()[0]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
