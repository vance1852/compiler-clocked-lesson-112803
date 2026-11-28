"""替代配置：另一组时钟周期/相位与反馈初值覆盖。

配置来自 records.json 的 alternatives 或独立 JSON。配置只改“参数”，
不改程序结构；应用后仍走完整编译，因此重采样约定、代数环会重新检查。
"""

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import astnodes as ast
from .errors import SemanticError


@dataclass
class RunConfig:
    name: str = "default"
    clock_overrides: Dict[str, tuple] = field(default_factory=dict)
    # 信号名 -> 新初值（针对 delay 的第二参数 / fby 首参数为字面量的情况）
    feedback_inits: Dict[str, Any] = field(default_factory=dict)
    horizon: Optional[int] = None

    def canonical(self) -> str:
        payload = {
            "clock_overrides": {k: list(v) for k, v in
                                sorted(self.clock_overrides.items())},
            "feedback_inits": dict(sorted(self.feedback_inits.items(),
                                          key=lambda kv: kv[0])),
            "horizon": self.horizon}
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def configs_from_records(records) -> List[RunConfig]:
    """把 records 的 alternatives 翻译成 RunConfig。

    支持字段：screen_phase / reader_period（配合时钟名映射）、
    clock_overrides、feedback_inits。
    """
    configs = []
    for idx, alt in enumerate(records.get("alternatives", [])):
        cfg = RunConfig(name=alt.get("channel", f"alt-{idx}"))
        overrides = alt.get("clock_overrides")
        if overrides:
            for clock, pair in overrides.items():
                cfg.clock_overrides[clock] = (int(pair[0]), int(pair[1]))
        else:
            # 样本式简写
            if "screen_phase" in alt:
                cfg.clock_overrides["screen"] = (
                    _period_of(records, "screen"), int(alt["screen_phase"]))
            if "reader_period" in alt:
                cfg.clock_overrides["pad"] = (
                    int(alt["reader_period"]),
                    _phase_of(records, "pad"))
        if "feedback_inits" in alt:
            cfg.feedback_inits = dict(alt["feedback_inits"])
        if "horizon" in alt:
            cfg.horizon = int(alt["horizon"])
        configs.append(cfg)
    return configs


def _period_of(records, clock):
    return int(records["clocks"][clock][0])


def _phase_of(records, clock):
    return int(records["clocks"][clock][1])


def load_config_file(path) -> RunConfig:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    cfg = RunConfig(name=data.get("name", "custom"))
    for clock, pair in data.get("clock_overrides", {}).items():
        cfg.clock_overrides[clock] = (int(pair[0]), int(pair[1]))
    cfg.feedback_inits = data.get("feedback_inits", {})
    cfg.horizon = data.get("horizon")
    return cfg


def apply_config(program: ast.Program, cfg: RunConfig) -> ast.Program:
    """返回应用配置后的新 Program（不修改原对象）。"""
    import copy
    new = copy.deepcopy(program)
    for decl in new.clocks:
        if decl.name in cfg.clock_overrides:
            period, phase = cfg.clock_overrides[decl.name]
            if period <= 0:
                raise SemanticError(f"配置中时钟 {decl.name} 周期必须为正",
                                    decl.line, decl.column, None)
            decl.period, decl.phase = period, phase
    if cfg.feedback_inits:
        _override_inits(new.signals, cfg.feedback_inits)
        for seg in new.segments:
            _override_inits(seg.signals, cfg.feedback_inits)
    return new


def _override_inits(signals, inits):
    for decl in signals:
        if decl.name not in inits:
            continue
        value = inits[decl.name]
        expr = decl.expr
        if isinstance(expr, ast.Delay):
            expr.init = _literal(value, expr.init)
        elif isinstance(expr, ast.Fby):
            expr.init = _literal(value, expr.init)
        else:
            raise SemanticError(
                f"信号 {decl.name} 不是 delay/fby 反馈，无法覆盖初值",
                decl.line, decl.column, None)


def _literal(value, template):
    if isinstance(value, bool):
        return ast.BoolLit(line=template.line, column=template.column, value=value)
    if isinstance(value, (int, float)):
        return ast.NumberLit(line=template.line, column=template.column,
                             value=float(value))
    raise SemanticError(f"不支持的初值类型 {type(value).__name__}",
                        template.line, template.column, None)
