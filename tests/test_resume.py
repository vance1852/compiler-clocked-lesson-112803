"""换机接续与暂停恢复的状态保留专项测试。"""

import unittest

from rplang.analyze import Analyzer
from rplang.engine import Engine
from rplang.parser import parse_source
from rplang.records import build_trajectories, load_records
from rplang.runner import run_lesson

SOURCE = (
    "clock pad every 250 ms phase 0\n"
    "clock screen every 1000 ms phase 0\n"
    "signal raw on pad = input mat\n"
    "signal viewed on screen = hold raw\n"
    "signal acc on screen = 0 -> acc + 1\n"
    "on pause freeze screen\n")


class SnapshotResumeTests(unittest.TestCase):
    def _engine(self, records, pause=None):
        compiled = Analyzer(parse_source(SOURCE), 4000).analyze()
        return Engine(compiled, build_trajectories(records), pause or [])

    def test_snapshot_carries_phase_delay_and_hold(self):
        records = {"samples": [(t, 1) for t in range(0, 2000, 250)],
                   "control": [], "presented": [], "responses": [],
                   "caps": {}, "clocks": {}}
        engine = self._engine(records)
        engine.run(until=1000)
        snap = engine.snapshot_state()
        # 时钟相位以下一拍序号形式保留
        self.assertEqual(snap.clock_indices["screen"], 2)
        # fby 反馈状态与 hold 状态随快照迁移
        self.assertIn("acc", snap.last_values)
        self.assertTrue(snap.fby_state)
        self.assertTrue(snap.hold_state)

        # 用快照在新引擎接续，相位与初值不重置
        compiled = Analyzer(parse_source(SOURCE), 4000).analyze()
        engine2 = Engine(compiled, build_trajectories(records), [],
                         snapshot=snap)
        engine2.run(until=2000)
        # 接续后 screen 不再重复处理 0、1000 两拍
        screen_times = [o.time for o in engine2.observations
                        if o.clock == "screen"]
        self.assertNotIn(0, screen_times)
        self.assertNotIn(1000, screen_times)
        # 反馈 acc 在接续后继续累加，而非从初值重来
        acc_after = [o.values["acc"] for o in engine2.observations
                     if o.clock == "screen"]
        self.assertTrue(all(v > 1 for v in acc_after))

    def test_pause_keeps_source_clock_but_freezes_screen(self):
        records = {"samples": [(t, 1) for t in range(0, 4000, 250)],
                   "control": [["start", 0], ["pause", 500],
                               ["resume", 1500]],
                   "presented": [], "responses": [], "caps": {},
                   "clocks": {}}
        engine = self._engine(records, pause=[(500, 1500)])
        engine.run()
        screen = [o for o in engine.observations if o.clock == "screen"]
        # 1000 落在暂停区间被冻结，恢复后不补这一拍
        self.assertTrue(any(o.frozen and o.time == 1000 for o in screen))
        delivered_times = [o.time for o in screen if not o.frozen]
        self.assertNotIn(1000, delivered_times)
        # pad 源时钟在暂停期间继续出拍
        pad_in_pause = [o for o in engine.observations
                        if o.clock == "pad" and 500 <= o.time < 1500]
        self.assertTrue(pad_in_pause)

    def test_move_transfers_state_between_terminals(self):
        records = load_records("samples/records.json")
        with open("samples/lesson.txt", encoding="utf-8") as fh:
            lesson_source = fh.read()
        result = run_lesson(lesson_source, records, run_id="move")
        # 两个终端都收到各自时段的发布
        self.assertTrue(result.record.availability["small"])
        self.assertTrue(result.record.availability["studio"])
        # 换机发生在 1500：studio 的首条发布不早于该时刻
        studio_times = [row["time"] for row in
                        result.record.availability["studio"]]
        self.assertGreaterEqual(min(studio_times), 1500)
        # 快照记录了换机时的相位与全部信号
        self.assertIn("screen",
                      result.record.snapshot_summary["clock_indices"])


if __name__ == "__main__":
    unittest.main()
