import csv
from pathlib import Path

import streamlit as st


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SUMMARY_FILE = PROJECT_ROOT / "experiments" / "summary.csv"

SUPPORTED_APPROACHES = ("Baseline", "SentinelOps")


def _number(value):
    """Convert CSV numbers to floats; treat missing and 'null' as unavailable."""
    if value is None or str(value).strip().lower() in ("", "null", "none"):
        return None

    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _percent(value):
    number = _number(value)
    return "--" if number is None else f"{number * 100:.1f}%"


def _seconds(value):
    number = _number(value)
    return "--" if number is None else f"{number:.1f} s"


def _load_results():
    if not SUMMARY_FILE.exists():
        return []

    with SUMMARY_FILE.open("r", newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def render():
    st.title("Experiment Results")
    st.caption(
        "Results from the Baseline and SentinelOps experiment runs. "
        "This page does not execute experiments."
    )

    rows = [
        row for row in _load_results()
        if row.get("approach") in SUPPORTED_APPROACHES
    ]

    if not rows:
        st.warning(
            "Experiment results were not found. Run the experiment report command "
            "to generate experiments/summary.csv."
        )
        return

    scenario_set = st.radio(
        "Scenario group",
        ["All", "Known (S1-S7)", "Holdout (S8-S9)"],
        horizontal=True,
    )

    if scenario_set == "Known (S1-S7)":
        selected_rows = [row for row in rows if row.get("set") == "known"]
    elif scenario_set == "Holdout (S8-S9)":
        selected_rows = [row for row in rows if row.get("set") == "holdout"]
    else:
        selected_rows = rows

    scenarios = sorted(
        {row["scenarios"] for row in selected_rows},
        key=lambda value: (
            int(value[1:])
            if value.startswith("S") and value[1:].isdigit()
            else 999
        ),
    )

    if not selected_rows:
        st.info("No results are available for this scenario group.")
        return

    total_runs = sum(
        int(_number(row.get("runs")) or 0)
        for row in selected_rows
    )

    metric_columns = st.columns(2)
    metric_columns[0].metric("Scenarios", len(scenarios))
    metric_columns[1].metric("Recorded runs", total_runs)

    st.divider()
    st.subheader("Baseline vs SentinelOps")

    comparison_rows = selected_rows

    chart_scenarios = sorted(
        {row["scenarios"] for row in comparison_rows},
        key=lambda value: (
            int(value[1:])
            if value.startswith("S") and value[1:].isdigit()
            else 999
        ),
    )

    if chart_scenarios:
        baseline_values = []
        sentinel_values = []

        for scenario in chart_scenarios:
            baseline = next(
                (
                    row for row in comparison_rows
                    if row["scenarios"] == scenario
                    and row["approach"] == "Baseline"
                ),
                None,
            )
            sentinel = next(
                (
                    row for row in comparison_rows
                    if row["scenarios"] == scenario
                    and row["approach"] == "SentinelOps"
                ),
                None,
            )

            baseline_values.append(
                (
                    _number(baseline.get("recovery_success_rate")) or 0
                ) * 100 if baseline else 0
            )
            sentinel_values.append(
                (
                    _number(sentinel.get("recovery_success_rate")) or 0
                ) * 100 if sentinel else 0
            )

        st.caption("Recovery success rate by scenario (%)")
        st.bar_chart(
            {
                "Baseline": baseline_values,
                "SentinelOps": sentinel_values,
            }
        )
        st.caption(
            "Chart positions follow scenario order: "
            + ", ".join(chart_scenarios)
            + ". See the table below for exact values."
        )

    st.subheader("Detailed results")

    display_rows = []

    for row in selected_rows:
        display_rows.append({
            "Scenario": row.get("scenarios"),
            "Group": row.get("set"),
            "Approach": row.get("approach"),
            "Runs": row.get("runs"),
            "Recovery success": _percent(row.get("recovery_success_rate")),
            "Incident escalation": _percent(row.get("escalation_rate")),
            "Run success": _percent(row.get("run_success_rate")),
            "Run escalation": _percent(row.get("run_escalation_rate")),
            "Detection time": _seconds(row.get("detection_time_mean")),
            "Total recovery time": _seconds(
                row.get("total_recovery_time_mean")
            ),
            "Diagnosis accuracy": _percent(row.get("diagnosis_accuracy")),
            "Tool calls (mean)": (
                "--" if _number(row.get("tool_call_count_mean")) is None
                else f"{_number(row.get('tool_call_count_mean')):.1f}"
            ),
        })

    st.dataframe(
        display_rows,
        use_container_width=True,
        hide_index=True,
    )

    st.info(
        "Interpretation note: escalation and recovery success are different "
        "metrics. A 0% escalation rate does not prove that a service recovered "
        "successfully. Check the recovery success rate and recovery time as well."
    )

    st.caption(f"Report source: {SUMMARY_FILE}")
