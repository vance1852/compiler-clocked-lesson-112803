"""评分：按实际呈现的示范与对应响应时段比较。

证据规则：
* 只有 presented 中 kind='once' 的拍才算实际呈现的新示范；
  'cached' 是此前保留界面的再次读到，不能重复计分；
* 冻结拍（暂停区间内被 freeze 的时钟）没有呈现，不能作为依据；
* dwell 停留证据要求连续时钟上的连续有效拍，中断（冻结/未知/cached）
  即打破连续性，证据不足时该部分记 pending（待核）；
* 同一提示标识只评一次，回看/恢复时重复出现记 already_scored。
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .engine import TickObservation
from .records import is_unknown


@dataclass
class ScoreItem:
    cue_id: str
    rule: str
    clock: str
    cue_time: int
    status: str                 # scored | pending | already_scored | no_response
    points: float = 0.0
    basis: str = ""
    response_time: Optional[int] = None
    evidence: List[int] = field(default_factory=list)

    def to_dict(self):
        return {
            "cue_id": self.cue_id, "rule": self.rule, "clock": self.clock,
            "cue_time": self.cue_time, "status": self.status,
            "points": self.points, "basis": self.basis,
            "response_time": self.response_time, "evidence": self.evidence}


class Scorer:
    def __init__(self, presented: Dict[str, Dict[int, str]],
                 responses: List[tuple], rules: List,
                 used_cues: Optional[set] = None):
        self.presented = presented
        self.responses = responses
        self.rules = rules
        self.used_cues = used_cues if used_cues is not None else set()
        self.items: List[ScoreItem] = []

    def score_run(self, observations: List[TickObservation]) -> List[ScoreItem]:
        by_clock: Dict[str, List[TickObservation]] = {}
        for obs in observations:
            by_clock.setdefault(obs.clock, []).append(obs)

        for rule in self.rules:
            clock = self._rule_clock(rule)
            ticks = by_clock.get(clock, [])
            if rule.kind == "match":
                self._score_match(rule, clock, ticks)
            else:
                self._score_dwell(rule, clock, ticks)
        return self.items

    def _rule_clock(self, rule):
        return rule.clock

    # ---------- match ----------

    def _score_match(self, rule, clock, ticks):
        receipts = self.presented.get(clock, {})
        for obs in ticks:
            cue_id = f"{clock}/{obs.time}"
            kind = receipts.get(obs.time)
            if kind is None:
                continue                      # 没有呈现回执，无依据
            if kind == "cached":
                self._append_cached(rule, clock, obs, cue_id)
                continue
            if obs.frozen or not obs.delivered:
                self.items.append(ScoreItem(
                    cue_id, rule.kind, clock, obs.time, "pending",
                    basis="暂停冻结拍，示范未实际呈现，待核"))
                continue
            if cue_id in self.used_cues:
                self.items.append(ScoreItem(
                    cue_id, rule.kind, clock, obs.time, "already_scored",
                    basis="该提示此前已用于评分，回看不重复计分"))
                continue
            resp_t = self._find_response(cue_id, rule, obs.time)
            if resp_t is None:
                self.items.append(ScoreItem(
                    cue_id, rule.kind, clock, obs.time, "no_response",
                    basis="时限内没有对应响应"))
                continue
            ok = self._values_match(rule, obs)
            self.used_cues.add(cue_id)
            self.items.append(ScoreItem(
                cue_id, rule.kind, clock, obs.time,
                "scored" if ok else "pending",
                points=1.0 if ok else 0.0,
                basis=("示范与响应时段一致" if ok
                       else "响应时段对应但数值证据不足，待核"),
                response_time=resp_t))

    def _find_response(self, cue_id, rule, cue_time):
        deadline = cue_time + (rule.within if rule.within else 10 ** 9)
        for t, ref in self.responses:
            if ref == cue_id and cue_time <= t <= deadline:
                return t
        return None

    def _values_match(self, rule, obs: TickObservation):
        cue_val = obs.values.get(rule.cue)
        if is_unknown(cue_val):
            return False
        if rule.response and rule.response in obs.values:
            resp_val = obs.values[rule.response]
            if is_unknown(resp_val):
                return False
            return cue_val == resp_val or bool(cue_val) and bool(resp_val)
        # 没有响应信号可比时，有响应即成立
        return True

    # ---------- dwell ----------

    def _score_dwell(self, rule, clock, ticks):
        receipts = self.presented.get(clock, {})
        run: List[TickObservation] = []

        def flush(seq):
            if not seq:
                return
            first = seq[0]
            cue_id = f"{clock}/{first.time}"
            if cue_id in self.used_cues:
                self.items.append(ScoreItem(
                    cue_id, rule.kind, clock, first.time, "already_scored",
                    basis="停留段此前已评分，恢复后不重复计分",
                    evidence=[o.time for o in seq]))
                return
            continuous = self._continuous_evidence(seq, receipts)
            if continuous and len(seq) >= rule.min_ticks:
                self.used_cues.add(cue_id)
                self.items.append(ScoreItem(
                    cue_id, rule.kind, clock, first.time, "scored",
                    points=float(len(seq)),
                    basis=f"连续时钟 {len(seq)} 拍保持在阈值 {rule.threshold} 之上",
                    evidence=[o.time for o in seq]))
            else:
                # 证据不连续（冻结/cached/未知打断）或拍数不足：待核
                reason = ("缺少按连续时钟成立的停留证据（冻结/未知/cached 打断）"
                          if not continuous
                          else f"停留拍数 {len(seq)} 不足要求的 {rule.min_ticks} 拍")
                self.items.append(ScoreItem(
                    cue_id, rule.kind, clock, first.time, "pending",
                    basis=reason + "，待核",
                    evidence=[o.time for o in seq]))

        for obs in ticks:
            cue_val = obs.values.get(rule.cue)
            holds = (not is_unknown(cue_val)
                     and self._above_threshold(cue_val, rule.threshold))
            if holds and obs.delivered and not obs.frozen:
                run.append(obs)
            else:
                flush(run)
                run = []
        flush(run)

    def _continuous_evidence(self, seq, receipts):
        """每一拍都必须是实际呈现的新画面（once）且值非未知。"""
        for obs in seq:
            if receipts.get(obs.time) != "once":
                return False
            for value in obs.values.values():
                if is_unknown(value):
                    return False
        return True

    def _above_threshold(self, value, threshold):
        try:
            return float(value) >= threshold
        except (TypeError, ValueError):
            return bool(value)

    def _append_cached(self, rule, clock, obs, cue_id):
        if cue_id in self.used_cues:
            self.items.append(ScoreItem(
                cue_id, rule.kind, clock, obs.time, "already_scored",
                basis="cached 界面来自此前保留的提示，不重复计分"))
        else:
            self.items.append(ScoreItem(
                cue_id, rule.kind, clock, obs.time, "pending",
                basis="只有 cached 回执，没有新的实际呈现，待核"))


def collect_rules(compiled):
    rules = list(compiled.program.scores)
    for seg in compiled.segments:
        if seg.score is not None:
            rules.append(seg.score)
    return rules


def build_scorer(compiled, records):
    from .records import parse_presented, parse_responses
    rules = collect_rules(compiled)
    return Scorer(parse_presented(records), parse_responses(records), rules)
