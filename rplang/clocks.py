"""时钟模型与多时钟节拍数学。

时间用整数虚拟毫秒表示。时钟 c 的拍集合::

    ticks(c) = { phase + k * period | k 为非负整数, phase + k*period >= 0 }

节拍是否“确实可能相遇”用整数算术精确判定，不使用浮点。
"""

from dataclasses import dataclass
from math import gcd
from typing import List, Optional

from .errors import SemanticError


@dataclass(frozen=True)
class Clock:
    name: str
    period: int
    phase: int
    line: int = 0
    column: int = 0

    def tick_at(self, k: int) -> int:
        return self.phase + k * self.period

    def is_tick(self, t: int) -> bool:
        if t < self.phase:
            return False
        return (t - self.phase) % self.period == 0

    def index_of(self, t: int) -> Optional[int]:
        """t 是本时钟拍时返回拍序号 k，否则 None。"""
        if not self.is_tick(t):
            return None
        return (t - self.phase) // self.period

    def ticks_until(self, horizon: int) -> List[int]:
        if horizon < self.phase:
            return []
        count = (horizon - self.phase) // self.period + 1
        return [self.phase + k * self.period for k in range(count)]


def lcm(a: int, b: int) -> int:
    return abs(a * b) // gcd(a, b)


def first_meeting(c1: Clock, c2: Clock, horizon: Optional[int] = None):
    """返回两个时钟第一次共同有拍的时刻；在 horizon（含）内不相遇返回 None。

    解同余方程::

        phase1 + k*p1 = phase2 + j*p2  (k,j >= 0)
    """
    p1, p2 = c1.period, c2.period
    g = gcd(p1, p2)
    delta = c2.phase - c1.phase
    if delta % g != 0:
        return None
    # 在最小公倍数周期内求一个解
    period_lcm = lcm(p1, p2)
    # 枚举 c1 在一个 LCM 窗口内的拍（数量 = period_lcm/p1，通常很小）
    for k in range(period_lcm // p1):
        t = c1.phase + k * p1
        if t >= c2.phase and (t - c2.phase) % p2 == 0:
            if horizon is not None and t > horizon:
                return None
            return t
    return None


def ever_meet(c1: Clock, c2: Clock, horizon: Optional[int] = None) -> bool:
    return first_meeting(c1, c2, horizon) is not None


def meetings(c1: Clock, c2: Clock, horizon: int) -> List[int]:
    """返回 horizon（含）以内所有共同拍时刻。"""
    first = first_meeting(c1, c2, horizon)
    if first is None:
        return []
    step = lcm(c1.period, c2.period)
    out = []
    t = first
    while t <= horizon:
        out.append(t)
        t += step
    return out


def assert_compatible(c1: Clock, c2, node, horizon):
    """跨时钟算子（when/hold）的可重采样检查。

    - when（下采样）：源时钟与目标时钟必须在 horizon 内确实相遇，
      且目标周期为源周期的整数倍（对齐约定）。
    - 不满足约定时抛 SemanticError 并指出源位置。
    """
    if c1.name == c2.name:
        return
    if c2.period % c1.period != 0:
        raise SemanticError(
            f"跨时钟引用没有适用的重采样约定：目标时钟 {c2.name}（周期 "
            f"{c2.period}ms）不是源时钟 {c1.name}（周期 {c1.period}ms）"
            f"的整数倍，无法在源拍上确定性取值",
            node.line, node.column, None)
    if not ever_meet(c1, c2, horizon):
        raise SemanticError(
            f"跨时钟引用没有适用的重采样约定：时钟 {c1.name} 与 {c2.name} "
            f"在课程时长 {horizon}ms 内没有共同拍，源值永远不可达",
            node.line, node.column, None)


def merge_tick_streams(clock_ticks):
    """把多个时钟的拍序列合并成确定性的全局事件顺序。

    输入：[(clock, [t,...]), ...]；输出 [(t, clock), ...]，
    按 (时刻, 时钟声明序号) 排序——同一时刻的处理次序固定，
    但语言语义（delay/fby 读上一拍、hold 读已发布值）不依赖该次序。
    """
    events = []
    for order, (clock, ticks) in enumerate(clock_ticks):
        for t in ticks:
            events.append((t, order, clock))
    events.sort(key=lambda e: (e[0], e[1]))
    return [(t, clock) for t, _o, clock in events]
