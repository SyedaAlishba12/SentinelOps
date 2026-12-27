
"""Command line for the experiment harness (Member 3).

    python -m experiments plan   [--approaches Baseline SentinelOps Manual] [--include-holdout] [--combo S3,S4]
    python -m experiments status [--include-holdout]
    python -m experiments check                        (is everything in place?)
    python -m experiments calibrate idle [--polls 24]
    python -m experiments calibrate scenario S5 [--timeout 300] [--include-holdout]
    python -m experiments freeze                       (once, before the first run)
    python -m experiments report [--charts]            (summary.csv / summary.md from results.csv)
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
        p.add_argument(
            "--combo",
            action="append",
            default=[],
            help="a combined run, e.g. S3,S4 (repeatable)",
        )
        p.add_argument("--include-holdout", action="store_true")
        p.add_argument(
            "--repeat",
            type=int,
            help="runs per scenario per approach (default 5/5/3)",
        )

    common(sub.add_parser("plan"))
    common(sub.add_parser("status"))

    sub.add_parser("freeze")
    sub.add_parser("check")

    rep = sub.add_parser("report")
    rep.add_argument("--charts", action="store_true")

    cal = sub.add_parser("calibrate")
    cal.add_argument("what", choices=["idle", "scenario"])
    cal.add_argument("scenario", nargs="?")
    cal.add_argument("--polls", type=int, default=24)
    cal.add_argument("--timeout", type=float, default=300.0)
    cal.add_argument("--include-holdout", action="store_true")

    run = sub.add_parser("run")
    common(run)
    run.add_argument("--approach", required=True, choices=planning.APPROACHES)
    run.add_argument("--limit", type=int, help="stop after this many runs")

    return parser.parse_args(argv)


def selected_plan(args, rows=None):
    scenarios = list(args.scenarios) if args.scenarios else None
    combos = [c.split(",") for c in args.combo]

    if combos:
        scenarios = (scenarios or []) + combos

    runs = (
        {a: args.repeat for a in planning.APPROACHES}
        if args.repeat
        else None
    )

    approaches = (
        [args.approach]
        if getattr(args, "approach", None)
        else args.approaches
    )

    return planning.build_plan(
        scenarios,
        approaches,
        runs,
        args.include_holdout,
        rows=rows,
        reserved_ids=planning._reserved_run_ids(),
    )


def _print_progress(plan, rows) -> None:
    for line in planning.progress_table(plan, rows):
        print(
            f"  {line['scenarios']:<10} "
            f"{line['approach']:<12} "
            f"{line['done']}/{line['planned']}"
        )

    totals = planning.totals(plan)
    done = len(plan) - len(planning.remaining(plan, rows))

    print(
        f"Planned: {totals['total']} runs "
        f"({totals['automated']} automated, "
        f"{totals['manual']} manual); done: {done}."
    )


def _calibrate(args) -> int:
    from experiments import calibrate, wiring
    from monitor.alerts import Thresholds
    from monitor.runner import Monitor, ObservationCollector

    recorder = calibrate.RecordingCollector(ObservationCollector())
    traffic = wiring.TrafficController(wiring.Path("data") / "runs")
    state = None

    try:
        problem = wiring.probe_user_can_log_in()

        if problem:
            print("Not ready:", problem)
            return 2

        state = traffic.start("calibration")
        print("Background traffic started.")

        if args.what == "idle":
            report = calibrate.idle_check(
                recorder,
                Thresholds(),
                polls=args.polls,
            )
        else:
            if not args.scenario:
                print("Name a scenario, e.g. calibrate scenario S5")
                return 2

            from chaos.injector import ChaosInjector

            monitor = Monitor(
                lambda a: None,
                collector=recorder,
                state_file="data/calibration/monitor_state.json",
            )

            wiring.seed_deployment_state(
                wiring.Path("data/calibration/monitor_state.json")
            )

            report = calibrate.scenario_check(
                ChaosInjector(),
                monitor,
                recorder,
                args.scenario,
                timeout=args.timeout,
                include_holdout=args.include_holdout,
            )

    except ValueError as exc:
        print("Error:", exc)
        return 2

    finally:
        if state:
            traffic.stop(state)

    path = calibrate.save_report(report)
    print(calibrate_summary(report))
    print("Saved", path)

    return 0


def calibrate_summary(report: dict) -> str:
    if report["kind"] == "idle":
        lines = [f"Idle check over {report['polls']} polls."]

        for service, entry in report["summary"].items():
            cpu = entry["cpu_percent"]
            mem = entry["memory_percent"]

            lines.append(
                f"  {service:<15} "
                f"cpu max {cpu and cpu['max']}  "
                f"memory max {mem and mem['max']} %"
            )

            if "latency_ms" in entry:
                lines.append(
                    f"  {'':<15} "
                    f"latency max {entry['latency_ms'] and entry['latency_ms']['max']} ms  "
                    f"error rate max {entry['error_rate'] and entry['error_rate']['max']}"
                )

        lines += (
            ["WARNING: " + warning for warning in report["warnings"]]
            or ["No warnings: the healthy system stays clear of the thresholds."]
        )

        return "\n".join(lines)

    alerts = ", ".join(
        f"{alert['alert_type']} on {alert['service']} "
        f"at {alert['seconds_after_injection']} s"
        for alert in report["alerts"]
    )

    return (
        f"{report['scenario_id']}: " + (alerts or "no alert")
        + f"\nexpected symptom seen: {report['expected_symptom_seen']}; "
        f"timed out: {report['timed_out']}; "
        f"reset ok: {report['reset_ok']}"
    )


def main(argv=None) -> int:
    args = _parse(argv)

    if args.cmd == "freeze":
        from experiments import wiring

        print(
            "Frozen. Fingerprint:",
            frozen_config.freeze(wiring.frozen_config_for("SentinelOps")),
        )
        return 0

    if args.cmd == "check":
        from experiments import doctor

        return doctor.run_checks(doctor.default_checks())

    if args.cmd == "report":
        from experiments import report

        rows = ExperimentLogger().read_rows()

        if not rows:
            print("results.csv has no rows yet.")
            return 0

        summary = report.summarise(rows)
        charts = report.write_charts(summary) if args.charts else []

        if args.charts and not charts:
            print("No charts written: install matplotlib (pip install matplotlib).")

        for path in report.write_outputs(summary) + charts:
            print("wrote", path)

        return 0

    if args.cmd == "calibrate":
        return _calibrate(args)

    # Read completed runs before planning.
    # The planner also checks reserved IDs in data/restricted/runs.
    rows = ExperimentLogger().read_rows()

    try:
        plan = selected_plan(args, rows)
    except ValueError as exc:
        print("Error:", exc)
        return 2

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
        print(
            "Settings changed since they were frozen:\n  "
            + "\n  ".join(changed)
        )
        return 2

    todo = planning.remaining(plan, rows)

    if args.limit:
        todo = todo[:args.limit]

    print(f"{len(todo)} run(s) to do for {args.approach}.")

    try:
        runner = wiring.build_real_runner(
            args.approach,
            frozen_config.fingerprint(config),
        )

        for item in todo:
            print(f"-> {item.run_id}", flush=True)

            result = runner.run(
                list(item.scenario_ids),
                item.run_id,
            )

            print(
                f"   done: {result['rows']} row(s), "
                f"incidents: {len(result['incidents'])}"
                f"{', hit the time limit' if result['timed_out'] else ''}",
                flush=True,
            )

    except (ApproachUnavailable, HarnessError) as exc:
        print("Stopped:", exc)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
