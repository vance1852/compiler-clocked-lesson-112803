"""抽象语法树节点定义。

每个表达式节点带源位置（line/column），语义检查报错时用于指出源头。
"""

from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class Node:
    line: int = 0
    column: int = 0


@dataclass
class ClockDecl(Node):
    name: str = ""
    period: int = 0          # 统一换算为虚拟毫秒，整数
    phase: int = 0


@dataclass
class SignalDecl(Node):
    name: str = ""
    clock: str = ""
    expr: Node = None
    # 语义分析阶段填入：该信号在所属时钟上的求值序号
    order: int = -1


@dataclass
class InputDecl(Node):
    name: str = ""
    clock: str = ""
    series: str = ""


@dataclass
class SegmentDecl(Node):
    name: str = ""
    clock: str = ""
    start: int = 0
    end: Optional[int] = None   # None 表示开放终点
    signals: List[SignalDecl] = field(default_factory=list)
    score: Optional[Node] = None


@dataclass
class FreezeDecl(Node):
    clock: str = ""


@dataclass
class ScoreRule(Node):
    kind: str = ""             # "dwell" | "match"
    cue: str = ""              # 示范信号名
    response: str = ""         # 响应信号名
    clock: str = ""            # 显式 on 时钟；缺省由 cue 信号推断
    within: Optional[int] = None  # match 规则的响应时限（毫秒）
    threshold: float = 0.5     # dwell 判定阈值
    min_ticks: int = 1         # dwell 至少需要的连续有效拍


# ---------- 表达式 ----------

@dataclass
class NumberLit(Node):
    value: float = 0.0


@dataclass
class BoolLit(Node):
    value: bool = False


@dataclass
class UnknownLit(Node):
    pass


@dataclass
class VarRef(Node):
    name: str = ""


@dataclass
class UnaryOp(Node):
    op: str = ""
    operand: Node = None


@dataclass
class BinOp(Node):
    op: str = ""
    left: Node = None
    right: Node = None


@dataclass
class Fby(Node):
    """init -> rest：反馈专用，初值明示。"""
    init: Node = None
    rest: Node = None
    state_key: str = ""


@dataclass
class Delay(Node):
    """delay(x, init)：同时钟单位延迟，初值明示。"""
    expr: Node = None
    init: Node = None
    state_key: str = ""


@dataclass
class SampleWhen(Node):
    """expr when clock：跨时钟下采样（源时钟须快于/等于目标时钟）。"""
    expr: Node = None
    target_clock: str = ""


@dataclass
class HoldExpr(Node):
    """hold expr：零阶保持到当前（较慢）时钟。"""
    expr: Node = None
    state_key: str = ""


@dataclass
class WindowExpr(Node):
    """window(expr, n)：最多回看 n 个历史节拍，缺值为 Unknown。"""
    expr: Node = None
    size: int = 0
    state_key: str = ""


@dataclass
class IfExpr(Node):
    cond: Node = None
    then_expr: Node = None
    else_expr: Node = None


@dataclass
class Call(Node):
    name: str = ""
    args: List[Node] = field(default_factory=list)


@dataclass
class Program:
    clocks: List[ClockDecl] = field(default_factory=list)
    inputs: List[InputDecl] = field(default_factory=list)
    signals: List[SignalDecl] = field(default_factory=list)
    segments: List[SegmentDecl] = field(default_factory=list)
    scores: List[ScoreRule] = field(default_factory=list)
    freezes: List[FreezeDecl] = field(default_factory=list)
    source_text: str = ""
    source_path: Optional[str] = None
