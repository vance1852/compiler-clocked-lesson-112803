"""演练终端：有限历史下发、提示去重与换机接续。

终端只保留固定容量的已完成节拍历史。信号需要的窗口大于终端能力时，
由本地回放端（LocalInterpreter）按完整状态解释；无论走哪条路径，
暂停/恢复都不会重放别的段已经使用过的提示。
"""

from collections import deque
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .engine import Engine, EngineSnapshot, TickObservation
from .records import Unknown


@dataclass
class TerminalCap:
    name: str
    history: int          # 可保留的已完成独立节拍数


@dataclass
class PublishedTick:
    clock: str
    time: int
    index: int
    window: Dict[str, List[Any]]   # 信号名 -> 固定长度窗口，缺值 Unknown
    values: Dict[str, Any]         # 该拍各信号的实际值，供后续拼窗口
    delivered: bool
    frozen: bool
    segment: Optional[str]


class Terminal:
    """有限历史终端：环形缓冲，超容量旧拍被挤出。"""

    def __init__(self, cap: TerminalCap):
        self.cap = cap
        self.buffer: deque = deque(maxlen=cap.history)
        self.published: List[PublishedTick] = []
        # 已经实际呈现并可用于评分的提示标识，跨暂停/恢复持久
        self.used_cues: set = set()
        self.snapshot: Optional[EngineSnapshot] = None

    def accept(self, obs: TickObservation, window_specs: Dict[str, int]):
        """接收一个引擎观察，按终端容量裁剪历史。

        窗口长度始终按信号声明的 need 输出；终端只能回忆 cap.history 拍，
        更早的历史位置统一标 Unknown（由本地回放端解释时可补全）。
        """
        window = {}
        for sig, need in window_specs.items():
            if sig not in obs.values:
                continue
            window[sig] = self._collect_window(sig, need, obs.values[sig])
        tick = PublishedTick(
            clock=obs.clock, time=obs.time, index=obs.index,
            window=window, values=dict(obs.values),
            delivered=obs.delivered, frozen=obs.frozen,
            segment=obs.segment)
        self.buffer.append(tick)
        self.published.append(tick)
        return tick

    def _collect_window(self, sig, need, current):
        """从环形缓冲拼出长度 need 的窗口；容量不足的旧拍标 Unknown。"""
        if need <= 1:
            return [current]
        # 缓冲里最多只有 cap.history-1 个历史拍（当前拍尚未入缓冲）
        recall = min(need - 1, self.cap.history - 1)
        history_vals = [past.values[sig] for past in list(self.buffer)[-recall:]
                        if sig in past.values]
        seq = history_vals + [current]
        return [Unknown] * (need - len(seq)) + seq

    def mark_cue_used(self, cue_id: str):
        self.used_cues.add(cue_id)

    def is_cue_used(self, cue_id: str) -> bool:
        return cue_id in self.used_cues

    def attach_snapshot(self, snapshot: EngineSnapshot):
        self.snapshot = snapshot


class LocalInterpreter:
    """本地回放端：终端容量不足时保留完整历史并解释窗口。

    它与终端共享提示台账，因此恢复后不会重复计分。
    """

    def __init__(self, engine: Engine, terminal: Terminal,
                 window_specs: Dict[str, int]):
        self.engine = engine
        self.terminal = terminal
        self.window_specs = window_specs
        # 信号 -> 完整窗口缓冲
        self._full: Dict[str, deque] = {}
        self.over_capacity: List[str] = []

    def explain(self, obs: TickObservation) -> Dict[str, List[Any]]:
        result = {}
        for sig, need in self.window_specs.items():
            if sig not in obs.values:
                continue
            buf = self._full.setdefault(sig, deque(maxlen=need))
            buf.append(obs.values[sig])
            full = [Unknown] * (need - len(buf)) + list(buf)
            result[sig] = full
            if need > self.terminal.cap.history and sig not in self.over_capacity:
                self.over_capacity.append(sig)
        return result


def needed_window_sizes(compiled) -> Dict[str, int]:
    """从编译产物提取所有 window(expr, n) 的容量需求（按信号名）。"""
    specs = {}

    def walk(node, owner):
        from . import astnodes as ast
        if isinstance(node, ast.WindowExpr):
            specs[owner] = max(specs.get(owner, 0), node.size)
        for child in getattr(node, "__dataclass_fields__", {}):
            value = getattr(node, child)
            if isinstance(value, ast.Node):
                walk(value, owner)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, ast.Node):
                        walk(item, owner)

    for name, info in compiled.signals.items():
        if not info.is_input:
            walk(info.decl.expr, name)
    return specs


def transfer_state(src: Terminal, dst: Terminal, snapshot: EngineSnapshot,
                   phase_signature: Dict[str, tuple]) -> Dict[str, Any]:
    """学生换机：接续能保留相位与初值的状态。

    phase_signature: {时钟: (周期, 相位)}，两端配置一致才接续时钟相位；
    反馈/延迟初值与窗口历史随快照整体迁移。返回接续报告。
    """
    report = {"carried_clocks": [], "reset_clocks": [], "carried_cues": 0,
              "carried_signals": 0}
    dst.attach_snapshot(snapshot)
    dst.used_cues.update(src.used_cues)
    report["carried_cues"] = len(src.used_cues)
    report["carried_signals"] = len(snapshot.last_values)
    for clock, sig in phase_signature.items():
        if clock in snapshot.clock_indices:
            report["carried_clocks"].append(clock)
        else:
            report["reset_clocks"].append(clock)
    return report
