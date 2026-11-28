"""命令行入口：编译、运行、复课、差异诊断。

子命令：
  compile   仅编译，打印时钟、求值顺序、告警与代数环结论
  run       编译并离线回放，输出观察、评分与运行记录 JSON
  resume    从运行记录的快照接续复课（暂停恢复不重放已用提示）
  diff      对比两份运行记录，归因源课段/时钟/恢复缺证
  configs   列出资料中的替代配置并逐组编译运行
"""

import argparse
import json
import sys
from pathlib import Path

from .config import RunConfig, configs_from_records, load_config_file
from .errors import CompileError, RplError
from .records import load_records
from .records_diff import RunRecord, diff_records
from .runner import compile_source, run_lesson


def _read_source(path: Path):
    raw = path.read_bytes()
    return raw.decode("utf-8"), raw


def _load_bundle(source: Path, records: Path):
    source_text, source_bytes = _read_source(source)
    records_data = load_records(records)
    return source_text, source_bytes, records_data


def cmd_compile(args):
    source_text, _ = _read_source(Path(args.source))
    horizon = args.horizon if args.horizon is not None else 10_000
    try:
        compiled = compile_source(source_text, horizon, args.source)
    except CompileError as exc:
        print(f"编译失败：{exc.format()}", file=sys.stderr)
        return 2
    out = {
        "clocks": {name: [c.period, c.phase]
                   for name, c in compiled.clocks.items()},
        "eval_order": compiled.eval_order,
        "signals": {name: {"clock": info.clock.name, "scope": info.scope,
                           "input": info.is_input}
                    for name, info in compiled.signals.items()},
        "freezes": compiled.freezes,
        "warnings": compiled.warnings,
        "status": "ok"}
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_run(args):
    source = Path(args.source)
    source_text, source_bytes, records_data = _load_bundle(
        source, Path(args.records))
    cfg = load_config_file(Path(args.config)) if args.config else None
    result = run_lesson(source_text, records_data, cfg=cfg,
                        source_bytes=source_bytes, run_id=args.run_id)
    if args.out:
        result.record.save(args.out)
    summary = {
        "run_id": result.record.run_id,
        "ticks": len(result.record.observations),
        "scores": result.record.scores,
        "warnings": result.record.warnings,
        "availability_terminals":
            list(result.record.availability.keys()),
        "record_path": args.out}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def cmd_resume(args):
    record = RunRecord.load(args.record)
    source_text, source_bytes, records_data = _load_bundle(
        Path(args.source), Path(args.records))
    # 复课：以记录里的时钟指纹重建配置，保证相位/初值一致
    cfg = RunConfig(name=f"resume-{record.run_id}",
                    clock_overrides={c: tuple(v) for c, v in
                                     record.clock_fingerprint.items()},
                    horizon=record.horizon)
    result = run_lesson(source_text, records_data, cfg=cfg,
                        source_bytes=source_bytes,
                        run_id=f"resume-{record.run_id}")
    # 恢复后已用提示不重放：把历史台账注入新评分
    historical = {s["cue_id"] for s in record.scores
                  if s["status"] in ("scored",)}
    for item in result.record.scores:
        if item["cue_id"] in historical and item["status"] == "scored":
            item["status"] = "already_scored"
            item["basis"] = "复课接续：该提示在原课段已评分，不重复计分"
    if args.out:
        result.record.save(args.out)
    print(json.dumps({"resumed_from": record.run_id,
                      "scores": result.record.scores,
                      "warnings": result.record.warnings},
                     ensure_ascii=False, indent=2))
    return 0


def cmd_diff(args):
    base = RunRecord.load(args.base)
    other = RunRecord.load(args.other)
    entries = [e.to_dict() for e in diff_records(base, other)]
    print(json.dumps({"base": base.run_id, "other": other.run_id,
                      "differences": entries}, ensure_ascii=False, indent=2))
    return 0


def cmd_configs(args):
    source_text, source_bytes, records_data = _load_bundle(
        Path(args.source), Path(args.records))
    configs = configs_from_records(records_data)
    if not configs:
        print(json.dumps({"configs": [], "note": "资料中没有 alternatives"},
                         ensure_ascii=False, indent=2))
        return 0
    reports = []
    for cfg in configs:
        # runner 内部统一应用配置并完整编译，重采样约定会重新检查
        result = run_lesson(source_text, records_data, cfg=cfg,
                            source_bytes=source_bytes, run_id=cfg.name)
        compiled = result.compiled
        reports.append({
            "name": cfg.name,
            "clock_fingerprint": result.record.clock_fingerprint,
            "compile": "ok",
            "ticks": len(result.record.observations),
            "score_status": [s["status"] for s in result.record.scores],
            "warnings": compiled.warnings})
    print(json.dumps({"configs": reports}, ensure_ascii=False, indent=2))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="rplang", description="离线教学回放语言及执行工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("compile", help="编译源课段")
    p.add_argument("source")
    p.add_argument("--horizon", type=int, default=None)
    p.set_defaults(func=cmd_compile)

    p = sub.add_parser("run", help="编译并回放")
    p.add_argument("source")
    p.add_argument("records")
    p.add_argument("--config", default=None)
    p.add_argument("--out", default=None)
    p.add_argument("--run-id", default="run")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("resume", help="从运行记录接续复课")
    p.add_argument("source")
    p.add_argument("records")
    p.add_argument("record")
    p.add_argument("--out", default=None)
    p.set_defaults(func=cmd_resume)

    p = sub.add_parser("diff", help="对比两份运行记录")
    p.add_argument("base")
    p.add_argument("other")
    p.set_defaults(func=cmd_diff)

    p = sub.add_parser("configs", help="替代配置逐组编译运行")
    p.add_argument("source")
    p.add_argument("records")
    p.set_defaults(func=cmd_configs)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except RplError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
