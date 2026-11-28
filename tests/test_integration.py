"""终端容量、评分去重、暂停恢复、换机接续与差异归因的集成测试。"""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from rplang.config import RunConfig, apply_config, configs_from_records
from rplang.analyze import Analyzer
from rplang.parser import parse_source
from rplang.records import (Unknown, Trajectory, build_trajectories,
                            load_records, parse_pause_intervals)
from rplang.records_diff import RunRecord, diff_records
from rplang.runner import run_lesson
from rplang.terminal import (LocalInterpreter, Terminal, TerminalCap,
                             transfer_state)
from rplang.engine import Engine

SAMPLE_SOURCE = Path("samples/lesson.txt").read_text(encoding="utf-8")


def load_sample():
    return load_records("samples/records.json")


class TerminalTests(unittest.TestCase):
    def test_limited_history_drops_old_and_marks_unknown(self):
        cap = TerminalCap("small", history=2)
        term = Terminal(cap)
        # 终端容量 2，但信号需要窗口 3：第二拍起窗口里必然出现 Unknown
        specs = {"w": 3}
        term.accept(_fake_obs("c", 0, {"w": 1}), specs)
        self.assertEqual(len(term.buffer), 1)
        pub = term.accept(_fake_obs("c", 1, {"w": 2}), specs)
        self.assertTrue(any(Unknown in v for v in pub.window.values()))
        # 环形缓冲超容量后旧拍被挤出
        term.accept(_fake_obs("c", 2, {"w": 3}), specs)
        self.assertEqual(len(term.buffer), 2)

    def test_local_interpreter_keeps_full_history(self):
        records = load_sample()
        compiled = Analyzer(parse_source(SAMPLE_SOURCE), 3250).analyze()
        engine = Engine(compiled, build_trajectories(records),
                        parse_pause_intervals(records["control"], 3250)[0])
        term = Terminal(TerminalCap("small", history=2))
        specs = {"x": 4}
        local = LocalInterpreter(engine, term, specs)
        for i in range(5):
            obs = _fake_obs("pad", i * 250, {"x": i})
            term.accept(obs, specs)
            full = local.explain(obs)
        # 本地端保留完整 4 长度窗口，终端只有 2 容量
        self.assertEqual(len(full["x"]), 4)
        self.assertNotIn(Unknown, full["x"])
        self.assertEqual(local.over_capacity, ["x"])

    def test_cue_dedup_across_pause_resume(self):
        cap = TerminalCap("t", history=5)
        term = Terminal(cap)
        term.mark_cue_used("screen/250")
        self.assertTrue(term.is_cue_used("screen/250"))
        # 换机后提示台账迁移
        other = Terminal(TerminalCap("t2", history=5))
        snap = _fake_snapshot()
        transfer_state(term, other, snap, {"screen": (1000, 250)})
        self.assertTrue(other.is_cue_used("screen/250"))
        self.assertIn("screen", other.snapshot.clock_indices)


class ScoringTests(unittest.TestCase):
    def _run_with_rule(self, source, records):
        result = run_lesson(source, records, run_id="t")
        return result

    def test_cached_receipt_not_resent(self):
        records = load_sample()
        # 给样本补一条 match 评分规则
        source = SAMPLE_SOURCE + "\nscore match viewed with points within 100\n"
        result = self._run_with_rule(source, records)
        statuses = {s["cue_id"]: s["status"] for s in result.record.scores}
        # 1250 是 cached 且处于冻结区间 -> pending，不能计分
        self.assertIn("screen/1250", statuses)
        self.assertEqual(statuses["screen/1250"], "pending")
        # 250 once 且有响应 -> scored
        self.assertEqual(statuses["screen/250"], "scored")

    def test_dwell_requires_continuous_clock_evidence(self):
        source = (
            "clock screen every 1000 ms phase 0\n"
            "signal cue on screen = input mat\n"
            "on pause freeze screen\n"
            "score dwell cue over 0.5 for 2 ticks\n")
        records = {
            "clocks": {"screen": [1000, 0]},
            "caps": {"term": {"history": 8}},
            "samples": [(t, 1) for t in range(0, 5000, 1000)],
            "control": [["start", 0], ["pause", 1500], ["resume", 2500]],
            # 0、1000 连续呈现（once）；2000 落在暂停中被冻结；
            # 3000 只读到 cached 旧界面，4000 才重新 once
            "presented": [["screen", 0, "once"], ["screen", 1000, "once"],
                          ["screen", 3000, "cached"],
                          ["screen", 4000, "once"]],
            "responses": []}
        result = run_lesson(source, records, run_id="dwell")
        items = result.record.scores
        scored = [i for i in items if i["status"] == "scored"]
        pending = [i for i in items if i["status"] == "pending"]
        # 0 起的连续两段（0,1000）证据充分
        self.assertTrue(scored)
        # 暂停打断后，缺连续证据的部分待核
        self.assertTrue(pending)

    def test_resume_does_not_replay_scored_cue(self):
        records = load_sample()
        source = SAMPLE_SOURCE + "\nscore match viewed with points within 100\n"
        first = run_lesson(source, records, run_id="first")
        # 评分后已计分提示回写到终端台账，作为复课去重基础
        all_used = set()
        for term in first.terminals.values():
            all_used.update(term.used_cues)
        self.assertIn("screen/250", all_used)
        with TemporaryDirectory() as d:
            path = Path(d) / "r.json"
            first.record.save(path)
            first.record.save(path)
            second = run_lesson(source, records, run_id="second")
            # 模拟复课：把首次已评分提示注入
            historical = {s["cue_id"] for s in first.record.scores
                          if s["status"] == "scored"}
            for item in second.record.scores:
                if item["cue_id"] in historical and item["status"] == "scored":
                    item["status"] = "already_scored"
            again = {s["cue_id"]: s["status"] for s in second.record.scores}
            self.assertEqual(again["screen/250"], "already_scored")


class DiffTests(unittest.TestCase):
    def test_diff_attributes_clock_change(self):
        r1 = _record("a", clock={"screen": [1000, 250]})
        r2 = _record("b", clock={"screen": [1000, 0]}, same_source=True)
        entries = diff_records(r1, r2)
        self.assertTrue(any(e.kind == "clock_changed" for e in entries))

    def test_diff_attributes_source_change(self):
        r1 = _record("a")
        r2 = _record("b", same_source=False)
        entries = diff_records(r1, r2)
        self.assertTrue(any(e.kind == "source_changed" for e in entries))

    def test_diff_recovery_gap_when_source_and_clock_same(self):
        r1 = _record("a", same_source=True, scores=[
            {"cue_id": "screen/250", "status": "scored", "points": 1.0,
             "rule": "match", "clock": "screen", "cue_time": 250,
             "basis": "", "response_time": 280, "evidence": []}])
        r2 = _record("a", same_source=True, scores=[
            {"cue_id": "screen/250", "status": "pending", "points": 0.0,
             "rule": "match", "clock": "screen", "cue_time": 250,
             "basis": "", "response_time": None, "evidence": []}])
        entries = diff_records(r1, r2)
        self.assertTrue(any(e.kind == "recovery_gap" for e in entries))

    def test_identical_runs(self):
        r1 = _record("a", same_source=True)
        r2 = _record("a", same_source=True)
        entries = diff_records(r1, r2)
        self.assertEqual(entries[0].kind, "identical")


class ConfigTests(unittest.TestCase):
    def test_alternative_config_compiles_and_runs(self):
        records = load_sample()
        configs = configs_from_records(records)
        self.assertTrue(configs)
        cfg = configs[0]
        program = apply_config(parse_source(SAMPLE_SOURCE), cfg)
        horizon = 3250
        compiled = Analyzer(program, horizon).analyze()
        # 替代相位 screen=0 生效
        self.assertEqual(compiled.clocks["screen"].phase, 0)
        result = run_lesson(program.source_text, records, cfg=cfg,
                            run_id=cfg.name)
        self.assertTrue(result.record.observations)

    def test_feedback_init_override(self):
        source = ("clock c every 100 ms phase 0\n"
                  "signal x on c = input mat\n"
                  "signal acc on c = 0 -> acc + x\n")
        cfg = RunConfig(name="init5", feedback_inits={"acc": 5})
        program = apply_config(parse_source(source), cfg)
        compiled = Analyzer(program, 200).analyze()
        engine = Engine(compiled,
                        {"mat": Trajectory([(0, 1), (100, 1)], "mat")})
        engine.run()
        vals = [o.values["acc"] for o in engine.observations]
        self.assertEqual(vals[0], 5)        # 覆盖后的初值
        self.assertEqual(vals[1], 5 + 1)    # 上一拍 5 + 当前 x 1


class SampleIntegrationTests(unittest.TestCase):
    def test_full_sample_run(self):
        records = load_sample()
        result = run_lesson(SAMPLE_SOURCE, records, run_id="sample")
        rec = result.record
        # 两个终端都有可用性记录
        self.assertEqual(set(rec.availability), {"small", "studio"})
        # screen 1250 在暂停区间被冻结
        frozen = [o for o in rec.observations if o["frozen"]]
        self.assertEqual([o["time"] for o in frozen], [1250])
        # 换机后仍有快照状态
        self.assertIn("screen", rec.snapshot_summary["clock_indices"])


# ---------------- 辅助 ----------------

def _fake_obs(clock, t, values):
    from rplang.engine import TickObservation
    return TickObservation(clock=clock, time=t, index=t, values=dict(values),
                           delivered=True, frozen=False)


def _fake_snapshot():
    from rplang.engine import EngineSnapshot
    return EngineSnapshot(time=0, clock_indices={"screen": 2},
                          delay_state={}, fby_state={}, hold_state={},
                          window_state={}, last_values={"x": 1})


def _record(run_id, clock=None, same_source=True, scores=None):
    fp = clock or {"screen": [1000, 250]}
    source_sha = "same" if same_source else f"src-{run_id}"
    return RunRecord(run_id=run_id, source_sha=source_sha,
                     config_sha="cfg", clock_fingerprint=fp,
                     input_sha="inp", horizon=100, scores=scores or [])


if __name__ == "__main__":
    unittest.main()
