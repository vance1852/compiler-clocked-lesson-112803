"""演练记录加载与 Unknown 三值逻辑。

记录文件（如 samples/records.json）只包含合成轨迹与教学控制信息。
所有读取都做结构校验；缺失输入按 Unknown 处理而不是静默取零。
"""

import json
from pathlib import Path
from typing import Any, Dict, List, Tuple


class UnknownType:
    """未知标记：窗口缺值、暂停未呈现拍、不可达分支统一用此单例。"""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self):
        return "Unknown"

    def __bool__(self):
        raise ValueError("Unknown 不能当作布尔值，请先显式判空")

    def __eq__(self, other):
        return isinstance(other, UnknownType)

    def __hash__(self):
        return hash("Unknown")


Unknown = UnknownType()


def is_unknown(v):
    return isinstance(v, UnknownType)


class Trajectory:
    """按时间戳索引的合成输入序列。"""

    def __init__(self, samples: List[Tuple[int, Any]], series_name: str = "mat"):
        self.series_name = series_name
        self._map: Dict[int, Any] = {}
        for t, v in samples:
            self._map[int(t)] = v

    def at(self, t: int):
        if t in self._map:
            return self._map[t]
        return Unknown

    @property
    def last_time(self):
        return max(self._map) if self._map else 0


def load_records(path) -> Dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("记录文件顶层须为对象")
    data.setdefault("clocks", {})
    data.setdefault("caps", {})
    data.setdefault("samples", [])
    data.setdefault("control", [])
    data.setdefault("presented", [])
    data.setdefault("responses", [])
    data.setdefault("pause_mode",
                    "keep_source_clock_suspend_screen_delivery")
    return data


def build_trajectories(records) -> Dict[str, Trajectory]:
    """默认只有一个输入序列 mat；多序列由输入名映射扩展。"""
    return {"mat": Trajectory(records.get("samples", []), "mat")}


def parse_pause_intervals(control: List[list], horizon: int):
    """从控制事件提取暂停区间 [(pause_t, resume_t)]。

    resume 缺失时用 horizon 闭合。move（换机）事件单独返回。
    """
    intervals = []
    moves = []
    paused_since = None
    for event in control:
        kind = event[0]
        t = int(event[-1])
        if kind == "pause":
            if paused_since is None:
                paused_since = t
        elif kind == "resume":
            if paused_since is not None:
                intervals.append((paused_since, t))
                paused_since = None
        elif kind == "move":
            # ["move", from_term, to_term, t]
            moves.append({"time": t, "from": event[1], "to": event[2]})
    if paused_since is not None:
        intervals.append((paused_since, horizon))
    return intervals, moves


def in_pause(t: int, intervals) -> bool:
    return any(lo <= t < hi for lo, hi in intervals)


def parse_presented(records):
    """画面回执 -> {时钟: {拍时刻: 'once'|'cached'}}。"""
    out: Dict[str, Dict[int, str]] = {}
    for clock, t, kind in records.get("presented", []):
        out.setdefault(clock, {})[int(t)] = kind
    return out


def parse_responses(records):
    """学员响应 -> [(时间, 对应提示标识 clock/tick_time)]。"""
    return [(int(t), ref) for t, ref in records.get("responses", [])]
