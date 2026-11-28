"""运行记录与两次演练的差异诊断。

RunRecord 固化一次回放中两端实际可用的信号、成绩依据和哈希指纹。
diff 两个记录时把每段差异归因为：
* source_changed   —— 源课段字节不同；
* clock_changed    —— 时钟周期/相位配置不同；
* recovery_gap     —— 源与时钟都相同，差异来自暂停/恢复处缺少连续证据；
* input_changed    —— 合成轨迹不同；
* identical        —— 无差异。
"""

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .records import Unknown, is_unknown


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_json(obj: Any) -> str:
    return sha256_text(json.dumps(obj, ensure_ascii=False, sort_keys=True,
                                  separators=(",", ":")))


def _json_default(obj):
    if is_unknown(obj):
        return "Unknown"
    if isinstance(obj, set):
        return sorted(obj)
    raise TypeError(f"不可序列化的对象 {type(obj).__name__}")


@dataclass
class RunRecord:
    run_id: str
    source_sha: str
    config_sha: str
    clock_fingerprint: Dict[str, list]
    input_sha: str
    horizon: int
    # 两端实际可用信号：终端名 -> [ {clock,time,available:[...],unknown:[...]} ]
    availability: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    observations: List[Dict[str, Any]] = field(default_factory=list)
    scores: List[Dict[str, Any]] = field(default_factory=list)
    pause_intervals: List[list] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    terminal_caps: Dict[str, int] = field(default_factory=dict)
    snapshot_summary: Optional[Dict[str, Any]] = None

    def to_json(self, indent=2) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False, indent=indent,
                          default=_json_default)

    def save(self, path):
        Path(path).write_text(self.to_json(), encoding="utf-8")

    @classmethod
    def load(cls, path) -> "RunRecord":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(**data)


def build_clock_fingerprint(compiled) -> Dict[str, list]:
    return {name: [clock.period, clock.phase]
            for name, clock in compiled.clocks.items()}


def observations_to_json(observations) -> List[Dict[str, Any]]:
    out = []
    for obs in observations:
        out.append({
            "clock": obs.clock, "time": obs.time, "index": obs.index,
            "frozen": obs.frozen, "delivered": obs.delivered,
            "segment": obs.segment,
            "values": {k: ("Unknown" if is_unknown(v) else v)
                       for k, v in obs.values.items()}})
    return out


def availability_from_published(published_by_terminal) -> Dict[str, list]:
    result = {}
    for term, ticks in published_by_terminal.items():
        rows = []
        for tick in ticks:
            available, unknown = [], []
            for sig, window in tick.window.items():
                if any(is_unknown(v) for v in window):
                    unknown.append(sig)
                else:
                    available.append(sig)
            rows.append({"clock": tick.clock, "time": tick.time,
                         "delivered": tick.delivered, "frozen": tick.frozen,
                         "available": available, "unknown": unknown,
                         "segment": tick.segment})
        result[term] = rows
    return result


# ---------------- 差异诊断 ----------------

@dataclass
class DiffEntry:
    scope: str               # 课段/时钟名
    kind: str                # 归因
    detail: str

    def to_dict(self):
        return {"scope": self.scope, "kind": self.kind, "detail": self.detail}


def diff_records(base: RunRecord, other: RunRecord) -> List[DiffEntry]:
    entries: List[DiffEntry] = []
    if base.source_sha != other.source_sha:
        entries.append(DiffEntry(
            "program", "source_changed",
            f"源课段字节不同 {base.source_sha[:10]} vs {other.source_sha[:10]}"))
    if base.clock_fingerprint != other.clock_fingerprint:
        for clock in sorted(set(base.clock_fingerprint)
                            | set(other.clock_fingerprint)):
            if base.clock_fingerprint.get(clock) != \
                    other.clock_fingerprint.get(clock):
                entries.append(DiffEntry(
                    clock, "clock_changed",
                    f"时钟 {clock} 周期/相位变更："
                    f"{base.clock_fingerprint.get(clock)} -> "
                    f"{other.clock_fingerprint.get(clock)}"))
    if base.input_sha != other.input_sha:
        entries.append(DiffEntry("inputs", "input_changed",
                                 "合成轨迹输入不同"))
    # 源与时钟一致时，逐段比较评分状态，差异归因恢复缺证
    if not any(e.kind in ("source_changed", "clock_changed") for e in entries):
        entries.extend(_diff_scores(base, other))
    if not entries:
        entries.append(DiffEntry("program", "identical", "两次演练完全一致"))
    return entries


def _diff_scores(base: RunRecord, other: RunRecord) -> List[DiffEntry]:
    out = []
    base_map = {s["cue_id"]: s for s in base.scores}
    other_map = {s["cue_id"]: s for s in other.scores}
    for cue_id in sorted(set(base_map) | set(other_map)):
        b = base_map.get(cue_id)
        o = other_map.get(cue_id)
        if b is None or o is None:
            out.append(DiffEntry(cue_id, "recovery_gap",
                                 "提示仅在一次演练中出现，恢复后缺证"))
            continue
        if b["status"] != o["status"] or b["points"] != o["points"]:
            kind = "recovery_gap"
            if o["status"] == "pending" or b["status"] == "pending":
                detail = ("恢复时缺少连续时钟的停留证据，该部分待核："
                          f"{b['status']}({b['points']}) -> "
                          f"{o['status']}({o['points']})")
            else:
                detail = (f"成绩依据不同：{b['status']}({b['points']}) -> "
                          f"{o['status']}({o['points']})")
            out.append(DiffEntry(cue_id, kind, detail))
    return out
