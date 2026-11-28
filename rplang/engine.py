"""离线回放执行引擎。

确定性保证：
* 全局事件按 (时刻, 时钟声明顺序) 合并，同一拍读哪一个值由时钟语义决定，
  与进程内消息处理先后无关；
* delay/fby 读上一拍、hold 读最近已发布的源值、when 只在共同拍取值；
* 暂停时被 freeze 的时钟不出拍，源时钟可继续走，恢复后不补拍、不重放。
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from . import astnodes as ast
from .analyze import CompiledProgram
from .clocks import merge_tick_streams
from .errors import RuntimeRplError
from .records import Unknown, Trajectory, in_pause, is_unknown

_BUILTINS = {
    "abs": abs,
    "min": min,
    "max": max,
    # 教学响应函数：把示范信号映射为响应时段信号，评分阶段据此比对
    "response": lambda v: v,
}


@dataclass
class TickObservation:
    clock: str
    time: int
    index: int
    values: Dict[str, Any]
    frozen: bool = False
    delivered: bool = True
    segment: Optional[str] = None


@dataclass
class EngineSnapshot:
    """换机/复课用的完整状态：相位、延迟初值与历史、保持值全部在内。"""
    time: int
    clock_indices: Dict[str, int]
    delay_state: Dict[str, Any]
    fby_state: Dict[str, Any]
    hold_state: Dict[str, Any]
    window_state: Dict[str, List[Any]]
    last_values: Dict[str, Any]


class Engine:
    def __init__(self, compiled: CompiledProgram,
                 trajectories: Dict[str, Trajectory],
                 pause_intervals: Optional[List[tuple]] = None,
                 snapshot: Optional[EngineSnapshot] = None):
        self.comp = compiled
        self.trajectories = trajectories
        self.pause_intervals = pause_intervals or []
        self.frozen_clocks = set(compiled.freezes)
        self.horizon = compiled.horizon

        self.clock_index: Dict[str, int] = {c: 0 for c in compiled.clock_order}
        # 状态键为分析器分配的稳定 state_key（字符串），可跨 parse 接续
        self.delay_state: Dict[str, Any] = {}
        self.fby_state: Dict[str, Any] = {}
        self.hold_state: Dict[str, Any] = {}
        self.window_state: Dict[str, List[Any]] = {}
        self.last_values: Dict[str, Any] = {}

        # 当前事件上下文
        self._memo: Dict[int, Any] = {}
        self._tick_values: Dict[str, Any] = {}
        self._current_clock: Optional[str] = None
        self._current_time: int = 0
        self._current_index: int = 0
        self._fby_stack: List[tuple] = []   # (fby节点id, 信号名, 上一拍值)
        self.observations: List[TickObservation] = []
        if snapshot is not None:
            self.restore(snapshot)

    # ---------- 快照 ----------

    def snapshot_state(self) -> EngineSnapshot:
        return EngineSnapshot(
            time=self._current_time,
            clock_indices=dict(self.clock_index),
            delay_state=dict(self.delay_state),
            fby_state=dict(self.fby_state),
            hold_state=dict(self.hold_state),
            window_state={k: list(v) for k, v in self.window_state.items()},
            last_values=dict(self.last_values))

    def restore(self, snap: EngineSnapshot):
        self._current_time = snap.time
        self.clock_index = dict(snap.clock_indices)
        self.delay_state = dict(snap.delay_state)
        self.fby_state = dict(snap.fby_state)
        self.hold_state = dict(snap.hold_state)
        self.window_state = {k: list(v) for k, v in snap.window_state.items()}
        self.last_values = dict(snap.last_values)

    # ---------- 主循环 ----------

    def run(self, until: Optional[int] = None) -> List[TickObservation]:
        horizon = self.horizon if until is None else min(until, self.horizon)
        streams = []
        for cname in self.comp.clock_order:
            clock = self.comp.clocks[cname]
            ticks = [t for t in clock.ticks_until(horizon)
                     if clock.index_of(t) >= self.clock_index.get(cname, 0)]
            streams.append((clock, ticks))
        events = merge_tick_streams(streams)
        for t, clock in events:
            self._process_tick(t, clock)
        return self.observations

    def _process_tick(self, t: int, clock):
        cname = clock.name
        k = clock.index_of(t)
        self.clock_index[cname] = k + 1
        frozen = cname in self.frozen_clocks and in_pause(t, self.pause_intervals)
        self._current_clock = cname
        self._current_time = t
        self._current_index = k
        self._memo = {}
        self._tick_values = {}
        self._fby_stack = []

        active_segment = self._active_segment(cname, t)
        values: Dict[str, Any] = {}
        if frozen:
            for name in self._signals_of(cname, active_segment):
                values[name] = Unknown
            self.observations.append(TickObservation(
                clock=cname, time=t, index=k, values=values,
                frozen=True, delivered=False, segment=active_segment))
            return

        # 输入先取（合成轨迹；缺值 Unknown）
        for name, info in self.comp.signals.items():
            if info.is_input and info.clock.name == cname:
                traj = self.trajectories.get(info.decl.series)
                value = traj.at(t) if traj else Unknown
                values[name] = value
                self._tick_values[name] = value
                self.last_values[name] = value

        # 全局信号按拓扑序
        for name in self.comp.eval_order.get(cname, []):
            info = self.comp.signals[name]
            if info.scope != "global":
                continue
            value = self._eval(info.decl.expr)
            values[name] = value
            self._tick_values[name] = value
            self.last_values[name] = value

        # 活动课段的私有信号
        for seg in self.comp.segments:
            if seg.clock != cname or seg.name != active_segment:
                continue
            for decl in seg.signals:
                value = self._eval(decl.expr)
                values[decl.name] = value
                self._tick_values[decl.name] = value
                self.last_values[decl.name] = value

        self.observations.append(TickObservation(
            clock=cname, time=t, index=k, values=values,
            frozen=False, delivered=True, segment=active_segment))

    def _signals_of(self, cname, active_segment):
        return [name for name, info in self.comp.signals.items()
                if info.clock.name == cname
                and (info.scope == "global"
                     or info.scope == active_segment)]

    def _active_segment(self, cname, t):
        for seg in self.comp.segments:
            if seg.clock != cname:
                continue
            if t >= seg.start and (seg.end is None or t < seg.end):
                return seg.name
        return None

    # ---------- 表达式求值 ----------

    def _eval(self, node):
        # fby 节点同拍只求值一次：结果进普通 memo，但右部在压栈期间完成，
        # 右部内对 owner 的引用始终解析为上一拍值
        if isinstance(node, ast.Fby):
            key = node.state_key
            if key in self._memo:
                return self._memo[key]
            value = self._eval_fby(node)
            self._memo[key] = value
            return value
        # fby 右部完全不使用 memo：右部每次都重新求值，其中对 owner 的
        # 引用由 _fby_stack 统一解析为上一拍值
        if self._fby_stack:
            method = self._DISPATCH.get(type(node))
            if method is None:
                raise RuntimeRplError(f"未实现的求值节点 {type(node).__name__}")
            return method(self, node)
        key = id(node)
        if key in self._memo:
            return self._memo[key]
        method = self._DISPATCH.get(type(node))
        if method is None:
            raise RuntimeRplError(f"未实现的求值节点 {type(node).__name__}")
        value = method(self, node)
        self._memo[key] = value
        return value

    def _eval_number(self, node: ast.NumberLit):
        return node.value

    def _eval_bool(self, node: ast.BoolLit):
        return node.value

    def _eval_unknown(self, node):
        return Unknown

    def _eval_var(self, node: ast.VarRef):
        # fby 右部的自引用：读上一拍值（反馈语义），必须先于同拍环境判断
        for _key, owner, prev in self._fby_stack:
            if node.name == owner:
                return prev
        info = self.comp.signals.get(node.name)
        if info is None:
            raise RuntimeRplError(f"未知信号 {node.name}")
        if info.is_input:
            traj = self.trajectories.get(info.decl.series)
            return traj.at(self._current_time) if traj else Unknown
        # 同拍已求值 -> 即时值；否则 -> 上一拍保持值
        if node.name in self._tick_values:
            return self._tick_values[node.name]
        return self.last_values.get(node.name, Unknown)

    def _eval_unary(self, node: ast.UnaryOp):
        v = self._eval(node.operand)
        if is_unknown(v):
            return Unknown
        if node.op == "-":
            return -v
        if node.op == "not":
            return not v
        raise RuntimeRplError(f"未知一元运算符 {node.op}")

    def _eval_binop(self, node: ast.BinOp):
        op = node.op
        if op == "and":
            l = self._eval(node.left)
            if l is False:
                return False
            r = self._eval(node.right)
            if is_unknown(l) or is_unknown(r):
                return Unknown
            return bool(l and r)
        if op == "or":
            l = self._eval(node.left)
            if l is True:
                return True
            r = self._eval(node.right)
            if is_unknown(l) or is_unknown(r):
                return Unknown
            return bool(l or r)
        l = self._eval(node.left)
        r = self._eval(node.right)
        if is_unknown(l) or is_unknown(r):
            return Unknown
        return _apply_arith(op, l, r)

    def _eval_if(self, node: ast.IfExpr):
        cond = self._eval(node.cond)
        if is_unknown(cond):
            # 两支都求值以维持 delay/window 副作用一致，结果未知
            self._eval(node.then_expr)
            self._eval(node.else_expr)
            return Unknown
        return self._eval(node.then_expr) if cond else self._eval(node.else_expr)

    def _eval_call(self, node: ast.Call):
        if node.name == "input":
            series = node.args[0].name
            traj = self.trajectories.get(series)
            return traj.at(self._current_time) if traj else Unknown
        args = [self._eval(a) for a in node.args]
        if any(is_unknown(a) for a in args):
            return Unknown
        fn = _BUILTINS.get(node.name)
        if fn is None:
            raise RuntimeRplError(f"未知函数 {node.name}")
        return fn(*args)

    def _eval_delay(self, node: ast.Delay):
        key = node.state_key
        if key not in self.delay_state:
            self.delay_state[key] = self._eval(node.init)  # 明示初值
        current = self._eval(node.expr)
        previous = self.delay_state[key]
        self.delay_state[key] = current
        return previous

    def _eval_fby(self, node: ast.Fby):
        key = node.state_key
        owner = self._find_owner(node)
        if key not in self.fby_state:
            # 首拍：使用明示初值，右部不求值
            init = self._eval(node.init)
            self.fby_state[key] = init
            return init
        # 后续拍：先压栈（右部内对 owner 的引用读上一拍值），
        # 全部右部求值完成后才更新状态，避免同拍污染
        prev = self.fby_state[key]
        self._fby_stack.append((key, owner, prev))
        try:
            value = self._eval(node.rest)
        finally:
            self._fby_stack.pop()
        self.fby_state[key] = value
        return value

    def _find_owner(self, node):
        for name, info in self.comp.signals.items():
            if info.is_input:
                continue
            if info.decl.expr is node:
                return name
        for seg in self.comp.segments:
            for decl in seg.signals:
                if decl.expr is node:
                    return decl.name
        raise RuntimeRplError("无法确定反馈信号归属")

    def _eval_when(self, node: ast.SampleWhen):
        t = self._current_time
        target = self.comp.clocks[node.target_clock]
        if not target.is_tick(t):
            raise RuntimeRplError("when 表达式在非目标拍被求值")
        src_name = self._expr_source_clock(node.expr)
        src = self.comp.clocks[src_name]
        # 只在共同拍取源值；分析器已保证会相遇，中间拍不会发生
        if not src.is_tick(t):
            return Unknown
        return self._eval(node.expr)

    def _eval_hold(self, node: ast.HoldExpr):
        key = node.state_key
        t = self._current_time
        src_name = self._expr_source_clock(node.expr)
        src = self.comp.clocks[src_name]
        if src.is_tick(t):
            value = self._eval(node.expr)
            if not is_unknown(value):
                self.hold_state[key] = value
        return self.hold_state.get(key, Unknown)

    def _eval_window(self, node: ast.WindowExpr):
        key = node.state_key
        buf = self.window_state.setdefault(key, [])
        current = self._eval(node.expr)
        buf.append(current)
        if len(buf) > node.size:
            buf.pop(0)
        # 固定长度窗口：不足的历史拍以 Unknown 标明
        return [Unknown] * (node.size - len(buf)) + list(buf)

    def _expr_source_clock(self, expr_node) -> str:
        if isinstance(expr_node, ast.VarRef):
            return self.comp.signals[expr_node.name].clock.name
        if isinstance(expr_node, ast.SampleWhen):
            return expr_node.target_clock
        if isinstance(expr_node, ast.HoldExpr):
            return self._expr_source_clock(expr_node.expr)
        # 复合表达式：找其中第一个变量引用的时钟（分析器已保证同时钟）
        found = []

        def walk(n):
            if found:
                return
            if isinstance(n, ast.VarRef):
                found.append(n.name)
                return
            for child in _children(n):
                walk(child)

        walk(expr_node)
        if found:
            return self.comp.signals[found[0]].clock.name
        return self._current_clock


def _apply_arith(op, l, r):
    if op == "+":
        return l + r
    if op == "-":
        return l - r
    if op == "*":
        return l * r
    if op == "/":
        return Unknown if r == 0 else l / r
    if op == "%":
        return Unknown if r == 0 else l % r
    if op == "==":
        return l == r
    if op == "!=":
        return l != r
    if op == "<":
        return l < r
    if op == "<=":
        return l <= r
    if op == ">":
        return l > r
    if op == ">=":
        return l >= r
    raise RuntimeRplError(f"未知运算符 {op}")


def _children(node):
    for field_name in getattr(node, "__dataclass_fields__", {}):
        value = getattr(node, field_name)
        if isinstance(value, ast.Node):
            yield value
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, ast.Node):
                    yield item


Engine._DISPATCH = {
    ast.NumberLit: Engine._eval_number,
    ast.BoolLit: Engine._eval_bool,
    ast.UnknownLit: Engine._eval_unknown,
    ast.VarRef: Engine._eval_var,
    ast.UnaryOp: Engine._eval_unary,
    ast.BinOp: Engine._eval_binop,
    ast.IfExpr: Engine._eval_if,
    ast.Call: Engine._eval_call,
    ast.Delay: Engine._eval_delay,
    ast.Fby: Engine._eval_fby,
    ast.SampleWhen: Engine._eval_when,
    ast.HoldExpr: Engine._eval_hold,
    ast.WindowExpr: Engine._eval_window,
}
