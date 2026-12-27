"""Summaries and charts from results.csv (Member 3).

Incident-level metrics use individual CSV rows.

Run-level metrics group rows by run_id:
  - success: every recorded incident has confirmed recovery
  - escalation: at least one incident escalated

Failed and undetected incidents remain in the denominators.
Hold-out scenarios are reported separately.
"""

from __future__ import annotations

import csv
import statistics
from pathlib import Path

from chaos.scenarios import SCENARIOS


TIME_METRICS = (
    "detection_time",
    "diagnosis_time",
    "total_recovery_time",
    "recovery_time_excl_approval",
    "approval_wait_time",
)

COUNT_METRICS = (
    "tool_call_count",
    "retry_count",
)

APPROACH_ORDER = ("Manual", "Baseline", "SentinelOps")


def _scenario_set(scenario_ids) -> str:
    ids = (
        scenario_ids
        if isinstance(scenario_ids, (list, tuple))
        else [scenario_ids]
    )

    return (
        "holdout"
        if any(
            SCENARIOS[i].scenario_set == "holdout"
            for i in ids
            if i in SCENARIOS
        )
        else "known"
    )


def _numbers(rows, field):
    return [
        r[field]
        for r in rows
        if isinstance(r.get(field), (int, float))
        and not isinstance(r.get(field), bool)
    ]


def _mean_median(values):
    return (
        (
            round(statistics.fmean(values), 2),
            round(statistics.median(values), 2),
        )
        if values
        else (None, None)
    )


def _run_rates(items: list[dict]) -> tuple[float, float]:
    """Calculate success and escalation rates by unique run ID."""

    runs: dict[str, list[dict]] = {}

    for row in items:
        runs.setdefault(row["run_id"], []).append(row)

    if not runs:
        return 0.0, 0.0

    successful = sum(
        all(
            row.get("recovery_success") is True
            for row in incidents
        )
        for incidents in runs.values()
    )

    escalated = sum(
        any(
            row.get("escalated") is True
            for row in incidents
        )
        for incidents in runs.values()
    )

    return (
        round(successful / len(runs), 3),
        round(escalated / len(runs), 3),
    )


def summarise(rows: list[dict]) -> list[dict]:
    groups: dict = {}

    for row in rows:
        ids = row["scenario_ids"] or []

        groups.setdefault(
            ("+".join(ids), row["approach"]),
            [],
        ).append(row)

    out = []

    for (scenarios, approach), items in sorted(
        groups.items(),
        key=lambda kv: (
            kv[0][0],
            APPROACH_ORDER.index(kv[0][1])
            if kv[0][1] in APPROACH_ORDER
            else 9,
        ),
    ):
        run_success, run_escalation = _run_rates(items)

        entry = {
            "scenarios": scenarios,
            "set": _scenario_set(items[0]["scenario_ids"]),
            "approach": approach,
            "incident_rows": len(items),
            "runs": len({r["run_id"] for r in items}),

            # Existing incident-level metrics.
            "recovery_success_rate": round(
                sum(
                    1 for r in items
                    if r["recovery_success"] is True
                ) / len(items),
                3,
            ),

            "escalation_rate": round(
                sum(
                    1 for r in items
                    if r["escalated"] is True
                ) / len(items),
                3,
            ),

            # New run-level metrics.
            "run_success_rate": run_success,
            "run_escalation_rate": run_escalation,
        }

        for metric in TIME_METRICS + COUNT_METRICS:
            values = _numbers(items, metric)

            (
                entry[f"{metric}_mean"],
                entry[f"{metric}_median"],
            ) = _mean_median(values)

            entry[f"{metric}_n"] = len(values)

        graded = [
            r for r in items
            if r["root_cause_predicted"] is not None
            and r["root_cause_actual"] is not None
        ]

        entry["diagnosis_accuracy"] = (
            round(
                sum(
                    1 for r in graded
                    if r["root_cause_predicted"]
                    == r["root_cause_actual"]
                ) / len(graded),
                3,
            )
            if graded
            else None
        )

        entry["diagnosis_graded_n"] = len(graded)

        out.append(entry)

    return out


def _fmt(value, digits=1):
    return (
        "n/a"
        if value is None
        else (
            f"{value:.{digits}f}"
            if isinstance(value, float)
            else str(value)
        )
    )


def markdown(summary: list[dict]) -> str:
    lines = [
        "# Experiment summary",
        "",
        "Incident-level rates use individual recorded rows.",
        "",
        "A fully successful run requires confirmed recovery "
        "for every recorded incident in that run.",
        "",
        "A run is escalated if any of its incidents escalated. "
        "Success and escalation are independent.",
        "",
        "Means use rows with available values (n shown). "
        "Null values are excluded from means, not estimated. "
        "Failed and escalated runs remain in the rates. "
        "Hold-out scenarios are reported separately.",
        "",
    ]

    for section, title in (
        ("known", "Known scenarios"),
        ("holdout", "Hold-out scenarios"),
    ):
        rows = [
            r for r in summary
            if r["set"] == section
        ]

        if not rows:
            continue

        lines += [
            f"## {title}",
            "",
            "| Scenario | Approach | Runs | "
            "Run success | Run escalated | "
            "Incident success | Incident escalated | "
            "Detect s (n) | Total recovery s (n) | "
            "Excl. approval s (n) | Diagnosis acc. (n) | "
            "Tool calls | Retries |",

            "|---|---|---|---|---|---|---|"
            "---|---|---|---|---|---|",
        ]

        for r in rows:
            lines.append(
                f"| {r['scenarios']} "
                f"| {r['approach']} "
                f"| {r['runs']} "
                f"| {r['run_success_rate']:.0%} "
                f"| {r['run_escalation_rate']:.0%} "
                f"| {r['recovery_success_rate']:.0%} "
                f"| {r['escalation_rate']:.0%} "
                f"| {_fmt(r['detection_time_mean'])} "
                f"({r['detection_time_n']}) "
                f"| {_fmt(r['total_recovery_time_mean'])} "
                f"({r['total_recovery_time_n']}) "
                f"| {_fmt(r['recovery_time_excl_approval_mean'])} "
                f"({r['recovery_time_excl_approval_n']}) "
                f"| {'n/a' if r['diagnosis_accuracy'] is None else format(r['diagnosis_accuracy'], '.0%')} "
                f"({r['diagnosis_graded_n']}) "
                f"| {_fmt(r['tool_call_count_mean'])} "
                f"| {_fmt(r['retry_count_mean'])} |"
            )

        lines.append("")

    return "\n".join(lines)


def write_outputs(
    summary: list[dict],
    directory: str | Path = "experiments",
) -> list[Path]:

    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)

    written = []

    if summary:
        csv_path = folder / "summary.csv"

        with open(
            csv_path,
            "w",
            newline="",
            encoding="utf-8",
        ) as fh:
            writer = csv.DictWriter(
                fh,
                fieldnames=list(summary[0]),
            )

            writer.writeheader()

            for row in summary:
                writer.writerow({
                    k: ("null" if v is None else v)
                    for k, v in row.items()
                })

        written.append(csv_path)

    md_path = folder / "summary.md"

    md_path.write_text(
        markdown(summary),
        encoding="utf-8",
    )

    written.append(md_path)

    return written


def write_charts(
    summary: list[dict],
    directory: str | Path = "experiments/charts",
) -> list[Path]:
    """Bar charts per metric for known scenarios."""

    try:
        import matplotlib

        matplotlib.use("Agg")

        import matplotlib.pyplot as plt

    except ImportError:
        return []

    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)

    known = [
        r for r in summary
        if r["set"] == "known"
    ]

    scenarios = sorted({
        r["scenarios"] for r in known
    })

    approaches = [
        a for a in APPROACH_ORDER
        if any(r["approach"] == a for r in known)
    ]

    written = []

    for field, label in (
        (
            "total_recovery_time_mean",
            "Mean total recovery time (s)",
        ),
        (
            "recovery_success_rate",
            "Incident recovery success rate",
        ),
        (
            "run_success_rate",
            "Full run success rate",
        ),
        (
            "run_escalation_rate",
            "Run escalation rate",
        ),
        (
            "detection_time_mean",
            "Mean detection time (s)",
        ),
    ):
        fig, ax = plt.subplots(figsize=(9, 4.5))

        width = 0.8 / max(1, len(approaches))

        for i, approach in enumerate(approaches):
            values = []

            for s in scenarios:
                match = [
                    r for r in known
                    if r["scenarios"] == s
                    and r["approach"] == approach
                ]

                value = match[0][field] if match else None

                # Missing values are not measured zeroes.
                values.append(
                    float("nan") if value is None else value
                )

            ax.bar(
                [
                    x + i * width
                    for x in range(len(scenarios))
                ],
                values,
                width,
                label=approach,
            )

        ax.set_xticks([
            x + width * (len(approaches) - 1) / 2
            for x in range(len(scenarios))
        ], scenarios)

        ax.set_ylabel(label)
        ax.legend()
        fig.tight_layout()

        path = folder / f"{field}.png"

        fig.savefig(path, dpi=150)
        plt.close(fig)

        written.append(path)

    return written