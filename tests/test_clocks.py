"""时钟数学与确定性事件合并测试。"""

import unittest

from rplang.clocks import (Clock, first_meeting, meetings, merge_tick_streams,
                           ever_meet)


class ClockMathTests(unittest.TestCase):
    def test_tick_membership(self):
        c = Clock("screen", 1000, 250)
        self.assertTrue(c.is_tick(250))
        self.assertTrue(c.is_tick(1250))
        self.assertFalse(c.is_tick(1000))
        self.assertEqual(c.index_of(2250), 2)
        self.assertIsNone(c.index_of(2000))

    def test_first_meeting_aligned(self):
        pad = Clock("pad", 250, 0)
        screen = Clock("screen", 1000, 250)
        self.assertEqual(first_meeting(pad, screen), 250)
        self.assertEqual(meetings(pad, screen, 3250),
                         [250, 1250, 2250, 3250])

    def test_never_meet_phase_congruence(self):
        # 周期有公因数 250，但相位差不可达：c1 拍在偶数 250，c2 在 250+奇数*500
        c1 = Clock("a", 500, 0)
        c2 = Clock("b", 500, 250)
        self.assertFalse(ever_meet(c1, c2, 10000))
        self.assertIsNone(first_meeting(c1, c2, 10000))

    def test_meet_outside_horizon(self):
        c1 = Clock("a", 300, 0)
        c2 = Clock("b", 500, 100)
        # 解 300k = 100 + 500j：首次相遇在 600（k=2, j=1）
        self.assertEqual(first_meeting(c1, c2, 2000), 600)
        self.assertIsNone(first_meeting(c1, c2, 300))

    def test_merge_order_is_declaration_order(self):
        pad = Clock("pad", 250, 0)
        screen = Clock("screen", 1000, 250)
        events = merge_tick_streams([(pad, pad.ticks_until(1250)),
                                     (screen, screen.ticks_until(1250))])
        times = [(t, c.name) for t, c in events]
        # 同一时刻按声明顺序，且全部按时间升序
        self.assertEqual(times[0], (0, "pad"))
        self.assertEqual([t for t, _ in times], sorted(t for t, _ in times))
        # 250 时刻 pad(声明0) 在 screen(声明1) 前
        at250 = [name for t, name in times if t == 250]
        self.assertEqual(at250, ["pad", "screen"])


if __name__ == "__main__":
    unittest.main()
