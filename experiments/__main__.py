"""Command line for the experiment harness (Member 3).

    python -m experiments plan   [--approaches Baseline SentinelOps Manual] [--include-holdout] [--combo S3,S4]
    python -m experiments status [--include-holdout]
    python -m experiments freeze                       (once, before the first run)
    python -m experiments run --approach SentinelOps [--scenarios S1 S2 ...] [--repeat 5] [--combo S3,S4]
                              [--include-holdout] [--limit N]

`run` skips runs already in experiments/results.csv, so it can be stopped and started again.
Stop the standalone `python -m monitor` before running: the harness runs its own Monitor.
"""
from __future__ import annotations

import argparse
import sys

from chaos.scenarios import SCENARIOS
from experiments import frozen_config, plan as planning
from experiments.experiment_logger import ExperimentLogger


def _parse(argv):
    parser = argparse.ArgumentParser(prog="python -m experiments")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--approaches", nargs="+", default=list(planning.APPROACHES))
        p.add_argument("--scenarios", nargs="+")
        p.add_argument("--combo", action="append", default=[], help="a combined run, e.g. S3,S4 (repeatable)")
        p.add_argument("--include-holdout", action="store_true")
        p.add_argument("--repeat", type=int, help="runs per scenario per approach (default 5/5/3)")

    common(sub.add_parser("plan"))
    common(sub.add_parser("status"))
    sub.add_parser("freeze")
    run = sub.add_parser("run")
    common(run)
    run.add_argument("--approach", required=True, choices=planning.APPROACHES)
    run.add_argument("--limit", type=int, help="stop after this many runs")
    return parser.parse_args(argv)


def selected_plan(args):
    scenarios = list(args.scenarios) if args.scenarios else None
    combos = [c.split(",") for c in args.combo]
    if combos:
        scenarios = (scenarios or []) + combos
    runs = {a: args.repeat for a in planning.APPROACHES} if args.repeat else None
    approaches = [args.approach] if getattr(args, "approach", None) else args.approaches
    return planning.build_plan(scenarios, approaches, runs, args.include_holdout)


def _print_progress(plan, rows) -> None:
    for line in planning.progress_table(plan, rows):
        print(f"  {line['scenarios']:<10} {line['approach']:<12} {line['done']}/{line['planned']}")
    t = planning.totals(plan)
    done = len(plan) - len(planning.remaining(plan, rows))
    print(f"Planned: {t['total']} runs ({t['automated']} automated, {t['manual']} manual); done: {done}.")


def main(argv=None) -> int:
    args = _parse(argv)
    if args.cmd == "freeze":
        from experiments import wiring
        print("Frozen. Fingerprint:", frozen_config.freeze(wiring.frozen_config_for("SentinelOps")))
        return 0
    try:
        plan = selected_plan(args)
    except ValueError as exc:
        print("Error:", exc)
        return 2
    rows = ExperimentLogger().read_rows()
    if args.cmd in ("plan", "status"):
        _print_progress(plan, rows)
        return 0

    from experiments import wiring
    from experiments.approaches import ApproachUnavailable
    from experiments.runner import HarnessError

    config = wiring.frozen_config_for(args.approach)
    changed = frozen_config.differences(config)
    if changed is None:
        print("Nothing is frozen yet. Run `python -m experiments freeze` first.")
        return 2
    if changed:
        print("Settings changed since they were frozen:\n  " + "\n  ".join(changed))
        return 2
    todo = planning.remaining(plan, rows)
    if args.limit:
        todo = todo[: args.limit]
    print(f"{len(todo)} run(s) to do for {args.approach}.")
    try:
        runner = wiring.build_real_runner(args.approach, frozen_config.fingerprint(config))
        for item in todo:
            print(f"-> {item.run_id}", flush=True)
            result = runner.run(list(item.scenario_ids), item.run_id)
            print(f"   done: {result['rows']} row(s), incidents: {len(result['incidents'])}"
                  f"{', hit the time limit' if result['timed_out'] else ''}", flush=True)
    except (ApproachUnavailable, HarnessError) as exc:
        print("Stopped:", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
