"""高层运行器：把编译、引擎、终端、换机、评分与记录串成一次回放。"""

from dataclasses import dataclass
from typing import Dict, Optional

from .analyze import Analyzer, CompiledProgram
from .config import RunConfig, apply_config
from .engine import Engine, EngineSnapshot
from .parser import parse_source
from .records import build_trajectories, parse_pause_intervals
from .records_diff import (RunRecord, availability_from_published,
                           build_clock_fingerprint, observations_to_json,
                           sha256_bytes, sha256_json, sha256_text)
from .scoring import build_scorer
from .terminal import (LocalInterpreter, Terminal, TerminalCap,
                       needed_window_sizes, transfer_state)


@dataclass
class RunResult:
    compiled: CompiledProgram
    engine: Engine
    terminals: Dict[str, Terminal]
    record: RunRecord
    local_interpreter: Optional[LocalInterpreter] = None


def compile_source(source_text: str, horizon: int,
                   source_path: Optional[str] = None) -> CompiledProgram:
    program = parse_source(source_text, source_path)
    return Analyzer(program, horizon).analyze()


def _determine_horizon(records, cfg: Optional[RunConfig]):
    if cfg and cfg.horizon is not None:
        return cfg.horizon
    times = [int(t) for t, _ in records.get("samples", [])]
    ctrl = [int(ev[-1]) for ev in records.get("control", [])]
    present = [int(t) for _, t, _ in records.get("presented", [])]
    return max(times + ctrl + present + [0])


def run_lesson(source_text: str, records: dict,
               cfg: Optional[RunConfig] = None,
               source_bytes: Optional[bytes] = None,
               run_id: str = "run") -> RunResult:
    horizon = _determine_horizon(records, cfg)
    # 替代配置在编译前应用到程序参数（结构不变），随后走完整编译
    program = parse_source(source_text)
    if cfg is not None and (cfg.clock_overrides or cfg.feedback_inits):
        program = apply_config(program, cfg)
    compiled = Analyzer(program, horizon).analyze()
    trajectories = build_trajectories(records)
    pause_intervals, moves = parse_pause_intervals(records["control"], horizon)

    engine = Engine(compiled, trajectories, pause_intervals)
    window_specs = needed_window_sizes(compiled)

    # 终端能力
    caps = {name: TerminalCap(name, spec["history"])
            for name, spec in records.get("caps", {}).items()}
    terminals = {name: Terminal(cap) for name, cap in caps.items()}
    default_term = next(iter(terminals)) if terminals else None

    # 本地解释器（容量不足时兜底），与首个终端共享提示台账
    local = None
    if default_term:
        local = LocalInterpreter(engine, terminals[default_term], window_specs)

    published_by_term: Dict[str, list] = {name: [] for name in terminals}
    current_term = default_term

    # 分段执行，使换机事件能在准确时刻切换并迁移快照
    breakpoints = sorted({m["time"] for m in moves} | {horizon})
    cursor = 0
    for bp in breakpoints:
        observations = engine.run(until=bp)
        new_obs = observations[cursor:]
        cursor = len(observations)
        for obs in new_obs:
            if current_term is not None:
                term = terminals[current_term]
                pub = term.accept(obs, window_specs)
                published_by_term[current_term].append(pub)
                if local is not None:
                    local.explain(obs)
        # 处理该时刻的换机
        for move in moves:
            if move["time"] == bp and move["to"] in terminals:
                snap = engine.snapshot_state()
                sig = {c: [cl.period, cl.phase]
                       for c, cl in compiled.clocks.items()}
                transfer_state(terminals[current_term],
                               terminals[move["to"]], snap, sig)
                # 本地解释器改挂到新终端，沿用同一引擎与提示语义
                if local is not None:
                    local.terminal = terminals[move["to"]]
                current_term = move["to"]

    # 评分：跨终端合并的提示台账（换机时已迁移）
    scorer = build_scorer(compiled, records)
    used = set()
    for term in terminals.values():
        used.update(term.used_cues)
    scorer.used_cues = used
    score_items = scorer.score_run(engine.observations)
    # 把本次新计分的提示回写到终端台账，换机/复课链路据此去重
    for term in terminals.values():
        term.used_cues.update(scorer.used_cues)

    source_sha = sha256_bytes(source_bytes) if source_bytes else \
        sha256_text(source_text)
    record = RunRecord(
        run_id=run_id,
        source_sha=source_sha,
        config_sha=sha256_json(cfg.canonical() if cfg else {}),
        clock_fingerprint=build_clock_fingerprint(compiled),
        input_sha=sha256_json(records.get("samples", [])),
        horizon=horizon,
        availability=availability_from_published(published_by_term),
        observations=observations_to_json(engine.observations),
        scores=[item.to_dict() for item in score_items],
        pause_intervals=[list(iv) for iv in pause_intervals],
        warnings=list(compiled.warnings),
        terminal_caps={name: cap.history for name, cap in caps.items()},
        snapshot_summary=_snapshot_summary(engine.snapshot_state()))
    return RunResult(compiled=compiled, engine=engine, terminals=terminals,
                     record=record, local_interpreter=local)


def _snapshot_summary(snap: EngineSnapshot):
    return {
        "time": snap.time,
        "clock_indices": dict(snap.clock_indices),
        "signals_carried": sorted(snap.last_values),
        "delay_nodes": len(snap.delay_state),
        "fby_nodes": len(snap.fby_state),
        "hold_nodes": len(snap.hold_state),
        "window_nodes": len(snap.window_state),
    }
