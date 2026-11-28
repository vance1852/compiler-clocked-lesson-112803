"""语义分析与编译。

职责：
1. 名字解析与每表达式时钟推断；
2. 跨时钟引用的重采样约定检查（指出源位置）；
3. 代数环检查——只在同一时钟、确实可能同拍相遇的即时依赖上做；
4. 展示时钟不可达分支只告警不拒绝；
5. 生成求值顺序与编译产物。
"""

from dataclasses import dataclass, field
from typing import Dict, List

from . import astnodes as ast
from .clocks import Clock, ever_meet
from .errors import SemanticError


@dataclass
class SignalInfo:
    decl: object                       # SignalDecl / InputDecl
    clock: Clock
    scope: str                         # "global" 或课段名
    is_input: bool = False
    order: int = -1


@dataclass
class CompiledProgram:
    program: ast.Program
    clocks: Dict[str, Clock]
    clock_order: List[str]
    signals: Dict[str, SignalInfo]
    # 每个时钟上的求值顺序（信号名，输入不在内）
    eval_order: Dict[str, List[str]]
    freezes: List[str]
    horizon: int
    warnings: List[str] = field(default_factory=list)
    segments: List[ast.SegmentDecl] = field(default_factory=list)


class Analyzer:
    def __init__(self, program: ast.Program, horizon: int):
        self.prog = program
        self.horizon = horizon
        self.clocks: Dict[str, Clock] = {}
        self.clock_order: List[str] = []
        self.signals: Dict[str, SignalInfo] = {}
        self.warnings: List[str] = []
        # 节点 -> 推断出的时钟名
        self.node_clock: Dict[int, str] = {}
        # 即时依赖边：信号名 -> 它在同一拍即时依赖的信号名
        self.instant_edges: Dict[str, List[str]] = {}
        # 位于 delay/fby 内部时屏蔽即时边登记
        self._edge_suppressed = False

    # ---------- 主流程 ----------

    def analyze(self) -> CompiledProgram:
        self._check_clocks()
        self._bind_inputs()
        self._bind_signals(self.prog.signals, "global")
        for seg in self.prog.segments:
            self._check_segment(seg)
            self._bind_signals(seg.signals, seg.name)
        self._check_freeze()
        self._check_scores()
        self._assign_state_keys()
        self._infer_all()
        self._check_algebraic_loops()
        eval_order = self._topological_order()
        return CompiledProgram(
            program=self.prog, clocks=self.clocks, clock_order=self.clock_order,
            signals=self.signals, eval_order=eval_order,
            freezes=[f.clock for f in self.prog.freezes],
            horizon=self.horizon, warnings=self.warnings,
            segments=self.prog.segments)

    # ---------- 声明检查 ----------

    def _check_clocks(self):
        seen = set()
        for decl in self.prog.clocks:
            if decl.name in seen:
                raise SemanticError(f"时钟 {decl.name} 重复定义",
                                    decl.line, decl.column, None)
            seen.add(decl.name)
            if decl.period <= 0:
                raise SemanticError(f"时钟 {decl.name} 周期必须为正",
                                    decl.line, decl.column, None)
            if decl.phase < 0:
                raise SemanticError(f"时钟 {decl.name} 相位不能为负",
                                    decl.line, decl.column, None)
            self.clocks[decl.name] = Clock(decl.name, decl.period, decl.phase,
                                           decl.line, decl.column)
            self.clock_order.append(decl.name)

    def _bind_inputs(self):
        for decl in self.prog.inputs:
            self._require_clock(decl.clock, decl)
            if decl.name in self.signals:
                raise SemanticError(f"信号 {decl.name} 重复定义",
                                    decl.line, decl.column, None)
            self.signals[decl.name] = SignalInfo(
                decl=decl, clock=self.clocks[decl.clock],
                scope="global", is_input=True)

    def _bind_signals(self, sigs, scope):
        for decl in sigs:
            self._require_clock(decl.clock, decl)
            if decl.name in self.signals and self.signals[decl.name].scope == scope:
                raise SemanticError(f"信号 {decl.name} 重复定义",
                                    decl.line, decl.column, None)
            if decl.name in self.clocks:
                raise SemanticError(f"信号名 {decl.name} 与时钟同名",
                                    decl.line, decl.column, None)
            self.signals[decl.name] = SignalInfo(
                decl=decl, clock=self.clocks[decl.clock], scope=scope)

    def _check_segment(self, seg: ast.SegmentDecl):
        self._require_clock(seg.clock, seg)
        if seg.end is not None and seg.end <= seg.start:
            raise SemanticError(f"课段 {seg.name} 结束时刻须晚于开始时刻",
                                seg.line, seg.column, None)
        ticks = self.clocks[seg.clock].ticks_until(self.horizon)
        active = [t for t in ticks if t >= seg.start
                  and (seg.end is None or t < seg.end)]
        if not active:
            self.warnings.append(
                f"课段 {seg.name} 的展示时钟 {seg.clock} 在活动区间 "
                f"[{seg.start}, {seg.end}) 内没有任何拍：该分支不可达，"
                f"不因此拒绝整课，输出标记为未知")

    def _check_freeze(self):
        for f in self.prog.freezes:
            self._require_clock(f.clock, f)

    def _assign_state_keys(self):
        """为 delay/fby/hold/window 节点分配跨 parse 稳定的状态键。

        键基于作用域、属主信号名与节点在表达式中的出现序号，使换机快照
        能在重新解析的新 AST 上找回同一状态，而不是依赖易失的 id()。
        """
        groups = [("global", s) for s in self.prog.signals]
        for seg in self.prog.segments:
            groups.extend((seg.name, s) for s in seg.signals)
        for scope, decl in groups:
            counters = {"delay": 0, "fby": 0, "hold": 0, "window": 0}

            def walk(node):
                if isinstance(node, ast.Delay):
                    node.state_key = f"{scope}/{decl.name}/delay/{counters['delay']}"
                    counters["delay"] += 1
                elif isinstance(node, ast.Fby):
                    node.state_key = f"{scope}/{decl.name}/fby/{counters['fby']}"
                    counters["fby"] += 1
                elif isinstance(node, ast.HoldExpr):
                    node.state_key = f"{scope}/{decl.name}/hold/{counters['hold']}"
                    counters["hold"] += 1
                elif isinstance(node, ast.WindowExpr):
                    node.state_key = f"{scope}/{decl.name}/window/{counters['window']}"
                    counters["window"] += 1
                for child in self._expr_children(node):
                    walk(child)

            walk(decl.expr)

    def _check_scores(self):
        rules = list(self.prog.scores)
        for seg in self.prog.segments:
            if seg.score is not None:
                rules.append(seg.score)
        for rule in rules:
            cue_info = self.signals.get(rule.cue)
            if cue_info is None:
                raise SemanticError(f"评分规则引用未知信号 {rule.cue}",
                                    rule.line, rule.column, None)
            inferred = cue_info.clock.name
            if rule.clock:
                self._require_clock(rule.clock, rule)
                if rule.clock != inferred:
                    raise SemanticError(
                        f"评分规则时钟 {rule.clock} 与示范信号 {rule.cue} 所在 "
                        f"时钟 {inferred} 不一致", rule.line, rule.column, None)
            else:
                rule.clock = inferred
            if rule.response:
                resp_info = self.signals.get(rule.response)
                if resp_info is None:
                    raise SemanticError(
                        f"评分规则引用未知响应信号 {rule.response}",
                        rule.line, rule.column, None)

    def _require_clock(self, name, node):
        if name not in self.clocks:
            raise SemanticError(f"未知时钟 {name}", node.line, node.column, None)

    # ---------- 时钟推断与跨时钟约定 ----------

    def _infer_all(self):
        for name, info in self.signals.items():
            if info.is_input:
                self.node_clock[id(info.decl)] = info.clock.name
                continue
            self._infer(info.decl.expr, info.clock.name, info.scope, name)

    def _resolve(self, node, scope, owner):
        if not isinstance(node, ast.VarRef):
            return None
        name = node.name
        info = self.signals.get(name)
        if info is None:
            raise SemanticError(f"未知信号 {name}", node.line, node.column, None)
        if info.scope not in ("global", scope):
            raise SemanticError(
                f"信号 {name} 属于课段 {info.scope}，不能在课段 {scope} 外引用",
                node.line, node.column, None)
        return info

    def _infer(self, node, clock_name, scope, owner):
        """推断表达式节点的时钟，并登记即时依赖。返回时钟名。"""
        c = self.clocks[clock_name]
        if isinstance(node, (ast.NumberLit, ast.BoolLit, ast.UnknownLit)):
            self.node_clock[id(node)] = clock_name
            return clock_name
        if isinstance(node, ast.VarRef):
            info = self._resolve(node, scope, owner)
            self.node_clock[id(node)] = info.clock.name
            if info.clock.name != clock_name:
                raise SemanticError(
                    f"跨时钟引用没有适用的重采样约定：信号 {node.name} 位于时钟 "
                    f"{info.clock.name}，不能在时钟 {clock_name} 上直接引用；"
                    f"请用 sample/hold/when 明示重采样约定",
                    node.line, node.column, None)
            if not info.is_input:
                self._add_instant_edge(owner, node.name, node,
                                       info.clock.name, clock_name)
            return info.clock.name
        if isinstance(node, ast.BinOp):
            lc = self._infer(node.left, clock_name, scope, owner)
            rc = self._infer(node.right, clock_name, scope, owner)
            self._same_clock(lc, rc, node)
            self.node_clock[id(node)] = lc
            return lc
        if isinstance(node, ast.UnaryOp):
            self.node_clock[id(node)] = self._infer(node.operand, clock_name,
                                                    scope, owner)
            return clock_name
        if isinstance(node, ast.IfExpr):
            cc = self._infer(node.cond, clock_name, scope, owner)
            tc = self._infer(node.then_expr, clock_name, scope, owner)
            ec = self._infer(node.else_expr, clock_name, scope, owner)
            self._same_clock(cc, tc, node)
            self._same_clock(tc, ec, node)
            self.node_clock[id(node)] = cc
            return cc
        if isinstance(node, ast.Call):
            arg_clocks = [self._infer(a, clock_name, scope, owner) for a in node.args]
            for ac in arg_clocks[1:]:
                self._same_clock(arg_clocks[0], ac, node)
            self.node_clock[id(node)] = arg_clocks[0] if arg_clocks else clock_name
            return self.node_clock[id(node)]
        if isinstance(node, ast.WindowExpr):
            inner = self._infer(node.expr, clock_name, scope, owner)
            if inner != clock_name:
                raise SemanticError(
                    "window 的操作数必须与所属信号同时钟（历史按本时钟节拍计）",
                    node.line, node.column, None)
            self.node_clock[id(node)] = clock_name
            return clock_name
        if isinstance(node, ast.Delay):
            self._edge_suppressed = True
            try:
                ec = self._infer(node.expr, clock_name, scope, owner)
                ic = self._infer(node.init, clock_name, scope, owner)
            finally:
                self._edge_suppressed = False
            self._same_clock(ec, ic, node)
            self.node_clock[id(node)] = ec
            # delay 切断即时环：不登记即时边
            return ec
        if isinstance(node, ast.Fby):
            self._edge_suppressed = True
            try:
                ic = self._infer(node.init, clock_name, scope, owner)
                # rest 中的自引用读上一拍，不构成即时依赖
                rc = self._infer_fby_rest(node.rest, clock_name, scope, owner)
            finally:
                self._edge_suppressed = False
            self._same_clock(ic, rc, node)
            self.node_clock[id(node)] = rc
            return rc
        if isinstance(node, ast.SampleWhen):
            return self._infer_when(node, clock_name, scope, owner)
        if isinstance(node, ast.HoldExpr):
            return self._infer_hold(node, clock_name, scope, owner)
        raise SemanticError("未实现的表达式类型", getattr(node, "line", 0),
                            getattr(node, "column", 0), None)

    def _infer_fby_rest(self, node, clock_name, scope, owner):
        """fby 右部：自引用合法且不产生即时边；其余照常推断。"""
        if isinstance(node, ast.VarRef):
            info = self._resolve(node, scope, owner)
            if info.clock.name != clock_name:
                raise SemanticError(
                    f"反馈信号 {node.name} 必须与 {owner} 同时钟",
                    node.line, node.column, None)
            if node.name != owner:
                self._add_instant_edge(owner, node.name, node,
                                       info.clock.name, clock_name)
            self.node_clock[id(node)] = clock_name
            return clock_name
        return self._infer(node, clock_name, scope, owner)

    def _infer_when(self, node, clock_name, scope, owner):
        target = self.clocks.get(node.target_clock)
        if target is None:
            raise SemanticError(f"when 引用未知时钟 {node.target_clock}",
                                node.line, node.column, None)
        # 源表达式按它自己的时钟推断，不能用目标时钟直接推断变量
        src_clock_name = self._infer_source_expr(node.expr, scope, owner)
        src = self.clocks[src_clock_name]
        if target.name != clock_name:
            raise SemanticError(
                f"when 的目标时钟 {target.name} 与信号所属时钟 {clock_name} 不一致",
                node.line, node.column, None)
        # 重采样约定：目标周期须为源周期整数倍，且 horizon 内确实相遇
        if target.period % src.period != 0:
            raise SemanticError(
                f"跨时钟引用没有适用的重采样约定：目标时钟 {target.name}（周期 "
                f"{target.period}ms）不是源时钟 {src.name}（周期 {src.period}ms）"
                f"的整数倍，源位置在此 when 表达式",
                node.line, node.column, None)
        if not ever_meet(src, target, self.horizon):
            raise SemanticError(
                f"跨时钟引用没有适用的重采样约定：{src.name} 与 {target.name} "
                f"在课程时长内没有共同拍，源位置在此 when 表达式",
                node.line, node.column, None)
        self.node_clock[id(node)] = target.name
        return target.name

    def _infer_hold(self, node, clock_name, scope, owner):
        # 源表达式按它自己的时钟推断（变量引用即其声明时钟）
        src_clock_name = self._infer_source_expr(node.expr, scope, owner)
        src = self.clocks[src_clock_name]
        target = self.clocks[clock_name]
        if src.name == target.name:
            self.node_clock[id(node)] = clock_name
            return clock_name
        if target.period % src.period != 0:
            raise SemanticError(
                f"跨时钟引用没有适用的重采样约定：hold 的目标时钟 {target.name}"
                f"（周期 {target.period}ms）不是源时钟 {src.name}（周期 "
                f"{src.period}ms）的整数倍，源位置在此 hold 表达式",
                node.line, node.column, None)
        if not ever_meet(src, target, self.horizon):
            self.warnings.append(
                f"hold 表达式（第 {node.line} 行）的源时钟 {src.name} 与目标 "
                f"时钟 {target.name} 在课程时长内不相遇，保持值始终为未知")
        self.node_clock[id(node)] = clock_name
        return clock_name

    def _infer_source_expr(self, node, scope, owner):
        """源表达式按各变量自身时钟推断，要求整体同时钟。"""
        if isinstance(node, ast.VarRef):
            info = self._resolve(node, scope, owner)
            self.node_clock[id(node)] = info.clock.name
            return info.clock.name
        if isinstance(node, ast.Call):
            clocks = [self._infer_source_expr(a, scope, owner) for a in node.args]
            name = clocks[0] if clocks else self._current_target(owner)
            self.node_clock[id(node)] = name
            return name
        if isinstance(node, (ast.BinOp, ast.UnaryOp, ast.IfExpr, ast.Delay,
                             ast.WindowExpr, ast.Fby)):
            children_clocks = [
                self._infer_source_expr(c, scope, owner)
                for c in self._expr_children(node)]
            name = children_clocks[0] if children_clocks else \
                self._current_target(owner)
            if any(c != name for c in children_clocks):
                raise SemanticError("hold 源表达式内部时钟不一致",
                                    node.line, node.column, None)
            self.node_clock[id(node)] = name
            return name
        if isinstance(node, (ast.NumberLit, ast.BoolLit, ast.UnknownLit)):
            name = self._current_target(owner)
            self.node_clock[id(node)] = name
            return name
        if isinstance(node, ast.HoldExpr):
            return self._infer_hold(node, self._current_target(owner),
                                    scope, owner)
        if isinstance(node, ast.SampleWhen):
            return self._infer_when(node, node.target_clock, scope, owner)
        raise SemanticError("hold 中存在不支持的表达式",
                            getattr(node, "line", 0), getattr(node, "column", 0),
                            None)

    def _current_target(self, owner):
        return self.signals[owner].clock.name

    @staticmethod
    def _expr_children(node):
        out = []
        for field_name in getattr(node, "__dataclass_fields__", {}):
            value = getattr(node, field_name)
            if isinstance(value, ast.Node):
                out.append(value)
            elif isinstance(value, list):
                out.extend(x for x in value if isinstance(x, ast.Node))
        return out

    def _add_instant_edge(self, owner, dep_name, node, dep_clock, owner_clock):
        """登记即时依赖；只有确实可能同拍相遇的边才参与代数环分析。"""
        if getattr(self, "_edge_suppressed", False):
            return
        self.instant_edges.setdefault(owner, [])
        c1 = self.clocks[dep_clock]
        c2 = self.clocks[owner_clock]
        if dep_clock == owner_clock or ever_meet(c1, c2, self.horizon):
            if dep_name not in self.instant_edges[owner]:
                self.instant_edges[owner].append(dep_name)

    def _same_clock(self, a, b, node):
        if a != b:
            raise SemanticError(
                f"运算两侧时钟不一致：{a} 与 {b}", node.line, node.column, None)

    # ---------- 代数环 ----------

    def _check_algebraic_loops(self):
        """在即时依赖图上找环；只考虑能在同一拍相遇的边。"""
        WHITE, GRAY, BLACK = 0, 1, 2
        color = {name: WHITE for name in self.signals if not
                 self.signals[name].is_input}
        stack = []

        def visit(name):
            color[name] = GRAY
            stack.append(name)
            for dep in self.instant_edges.get(name, []):
                if self.signals[dep].is_input or dep not in color:
                    continue
                if color[dep] == GRAY:
                    cycle = stack[stack.index(dep):] + [dep]
                    node = self.signals[name].decl
                    raise SemanticError(
                        "检测到代数环（同一拍内的即时依赖循环）：" + " -> ".join(cycle)
                        + "。请用 delay(x, 初值) 或 初值 -> 反馈 切断",
                        node.line, node.column, None)
                if color[dep] == WHITE:
                    visit(dep)
            stack.pop()
            color[name] = BLACK

        for name in list(color):
            if color[name] == WHITE:
                visit(name)

    # ---------- 求值顺序 ----------

    def _topological_order(self):
        order: Dict[str, List[str]] = {c: [] for c in self.clock_order}
        for clock_name in self.clock_order:
            members = [name for name, info in self.signals.items()
                       if not info.is_input and info.clock.name == clock_name]
            visited = set()
            temp = set()

            def visit(name):
                if name in visited:
                    return
                if name in temp:
                    # 理论上已被代数环检查拦截，防御性处理
                    raise SemanticError("求值顺序存在循环", 0, 0, None)
                temp.add(name)
                for dep in self.instant_edges.get(name, []):
                    if dep in self.signals and not self.signals[dep].is_input \
                            and self.signals[dep].clock.name == clock_name:
                        visit(dep)
                temp.discard(name)
                visited.add(name)
                order[clock_name].append(name)

            for m in members:
                visit(m)
            for idx, name in enumerate(order[clock_name]):
                self.signals[name].order = idx
        return order
