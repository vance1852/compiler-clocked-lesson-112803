"""执行引擎测试：确定性、hold/when、delay/fby、窗口未知、暂停冻结。"""

import unittest

from rplang.analyze import Analyzer
from rplang.engine import Engine
from rplang.parser import parse_source
from rplang.records import Trajectory, Unknown, is_unknown


def make_engine(text, samples, pause=None, horizon=4000):
    compiled = Analyzer(parse_source(text), horizon).analyze()
    traj = {"mat": Trajectory(samples, "mat"),
            "s": Trajectory(samples, "s")}
    return Engine(compiled, traj, pause or []), compiled


class DeterminismTests(unittest.TestCase):
    def test_same_tick_value_independent_of_processing(self):
        text = ("clock fast every 250 ms phase 0\n"
                "clock slow every 1000 ms phase 0\n"
                "signal raw on fast = input mat\n"
                "signal held on slow = hold raw\n")
        samples = [(t, 1 if t < 500 else 2) for t in range(0, 4000, 250)]
        engine, compiled = make_engine(text, samples)
        engine.run()
        slow = [o for o in engine.observations if o.clock == "slow"]
        # slow 拍 0 取到 fast 在 0 的值；1000 取最近发布的 2
        self.assertEqual(slow[0].values["held"], 1)
        self.assertEqual(slow[1].values["held"], 2)
        # 重放结果逐拍一致
        engine2, _ = make_engine(text, samples)
        engine2.run()
        self.assertEqual(
            [(o.clock, o.time, o.values) for o in engine.observations],
            [(o.clock, o.time, o.values) for o in engine2.observations])


class DelayFbyTests(unittest.TestCase):
    def test_delay_uses_explicit_init_then_previous(self):
        text = ("clock c every 100 ms phase 0\n"
                "signal x on c = input mat\n"
                "signal d on c = delay(x, 7)\n")
        engine, _ = make_engine(text, [(0, 10), (100, 20), (200, 30)],
                                horizon=300)
        engine.run()
        vals = [o.values["d"] for o in engine.observations]
        self.assertEqual(vals, [7, 10, 20, 30])

    def test_fby_feedback_accumulates(self):
        text = ("clock c every 100 ms phase 0\n"
                "signal x on c = input mat\n"
                "signal acc on c = 0 -> acc + x\n")
        engine, _ = make_engine(text, [(0, 1), (100, 2), (200, 3), (300, 4)],
                                horizon=300)
        engine.run()
        vals = [o.values["acc"] for o in engine.observations]
        # 首拍初值 0；之后 acc = 上一拍 acc + 当前 x
        self.assertEqual(vals, [0, 0 + 2, 2 + 3, 5 + 4])


class WhenHoldTests(unittest.TestCase):
    def test_when_samples_on_meeting_ticks(self):
        text = ("clock fast every 250 ms phase 0\n"
                "clock slow every 1000 ms phase 0\n"
                "signal raw on fast = input mat\n"
                "signal sampled on slow = raw when slow\n")
        samples = [(t, t) for t in range(0, 2000, 250)]
        engine, _ = make_engine(text, samples, horizon=1000)
        engine.run()
        slow = [o for o in engine.observations if o.clock == "slow"]
        self.assertEqual([o.values["sampled"] for o in slow], [0, 1000])

    def test_hold_unknown_before_first_source(self):
        text = ("clock fast every 250 ms phase 500\n"
                "clock slow every 250 ms phase 0\n"
                "signal raw on fast = input mat\n"
                "signal h on slow = hold raw\n")
        engine, _ = make_engine(text, [(500, 9)], horizon=500)
        engine.run()
        first = next(o for o in engine.observations if o.time == 0)
        self.assertTrue(is_unknown(first.values["h"]))


class WindowTests(unittest.TestCase):
    def test_window_marks_unknown_for_missing_history(self):
        text = ("clock c every 100 ms phase 0\n"
                "signal x on c = input mat\n"
                "signal w on c = window(x, 3)\n")
        engine, _ = make_engine(text, [(0, 1), (100, 2), (200, 3), (300, 4)],
                                horizon=300)
        engine.run()
        windows = [o.values["w"] for o in engine.observations]
        self.assertEqual(windows[0], [Unknown, Unknown, 1])
        self.assertEqual(windows[1], [Unknown, 1, 2])
        self.assertEqual(windows[2], [1, 2, 3])
        self.assertEqual(windows[3], [2, 3, 4])


class PauseTests(unittest.TestCase):
    def test_frozen_clock_skips_and_keeps_hold(self):
        text = ("clock pad every 250 ms phase 0\n"
                "clock screen every 1000 ms phase 0\n"
                "signal raw on pad = input mat\n"
                "signal viewed on screen = hold raw\n"
                "on pause freeze screen\n")
        samples = [(t, 1) for t in range(0, 4000, 250)]
        # 暂停 500..1500：screen 在 1000 的拍被冻结
        engine, _ = make_engine(text, samples, pause=[(500, 1500)])
        engine.run()
        frozen = [o for o in engine.observations if o.frozen]
        self.assertEqual([o.time for o in frozen], [1000])
        # pad 在暂停期间继续
        pad_in_pause = [o for o in engine.observations
                        if o.clock == "pad" and 500 <= o.time < 1500]
        self.assertTrue(pad_in_pause)
        # 恢复后 screen 2000 正常出拍，hold 不补 1000
        screen2000 = next(o for o in engine.observations
                          if o.clock == "screen" and o.time == 2000)
        self.assertFalse(screen2000.frozen)
        self.assertEqual(screen2000.values["viewed"], 1)

    def test_unknown_propagates_through_arith(self):
        text = ("clock c every 100 ms phase 0\n"
                "signal x on c = input mat\n"
                "signal y on c = x + 1\n")
        engine, _ = make_engine(text, [(0, 5)], horizon=200)
        engine.run()
        obs = engine.observations
        self.assertEqual(obs[0].values["y"], 6)
        self.assertTrue(is_unknown(obs[1].values["y"]))


if __name__ == "__main__":
    unittest.main()
