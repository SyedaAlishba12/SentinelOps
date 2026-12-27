"""Tests for experiment summary reporting."""

from experiments.report import summarise, markdown, write_outputs


def row(
    run_id,
    recovered,
    escalated=False,
    scenario="S5",
    approach="Baseline",
    **extra,
):
    return {
        "run_id": run_id,
        "scenario_ids": [scenario],
        "approach": approach,
        "recovery_success": recovered,
        "escalated": escalated,
        "root_cause_predicted": None,
        "root_cause_actual": None,
        **extra,
    }


def test_single_incident_runs():
    rows = [
        row("r1", True),
        row("r2", False, True),
    ]

    result = summarise(rows)[0]

    assert result["runs"] == 2
    assert result["incident_rows"] == 2

    assert result["recovery_success_rate"] == 0.5
    assert result["escalation_rate"] == 0.5

    assert result["run_success_rate"] == 0.5
    assert result["run_escalation_rate"] == 0.5


def test_multiple_incidents_in_one_run():
    rows = [
        row("r1", True),
        row("r1", False, True),
        row("r1", False, True),
        row("r2", True),
        row("r2", True),
    ]

    result = summarise(rows)[0]

    assert result["runs"] == 2
    assert result["incident_rows"] == 5

    assert result["recovery_success_rate"] == 0.6
    assert result["escalation_rate"] == 0.4

    assert result["run_success_rate"] == 0.5
    assert result["run_escalation_rate"] == 0.5


def test_s5_baseline_example():
    rows = []

    for i in range(5):
        run_id = f"baseline-s5-{i + 1:02}"

        rows.extend([
            row(run_id, False),
            row(run_id, False, True),
            row(run_id, i == 0, True),
        ])

    result = summarise(rows)[0]

    assert result["runs"] == 5
    assert result["incident_rows"] == 15

    assert result["recovery_success_rate"] == 0.067
    assert result["run_success_rate"] == 0.0
    assert result["run_escalation_rate"] == 1.0


def test_recovery_and_escalation_are_independent():
    rows = [
        row("r1", True, True),
        row("r1", True, False),
    ]

    result = summarise(rows)[0]

    assert result["run_success_rate"] == 1.0
    assert result["run_escalation_rate"] == 1.0


def test_undetected_incident_prevents_full_success():
    rows = [
        row("r1", True),
        row("r1", False, incident_ids=None),
    ]

    result = summarise(rows)[0]

    assert result["run_success_rate"] == 0.0
    assert result["recovery_success_rate"] == 0.5


def test_approaches_are_grouped_separately():
    rows = [
        row("r1", True, approach="Baseline"),
        row("r2", False, approach="SentinelOps"),
    ]

    result = summarise(rows)

    assert len(result) == 2

    by_approach = {
        r["approach"]: r
        for r in result
    }

    assert by_approach["Baseline"]["run_success_rate"] == 1.0
    assert by_approach["SentinelOps"]["run_success_rate"] == 0.0


def test_missing_times_are_not_treated_as_zero():
    rows = [
        row("r1", True, detection_time=10.0),
        row("r2", False, detection_time=None),
    ]

    result = summarise(rows)[0]

    assert result["detection_time_mean"] == 10.0
    assert result["detection_time_n"] == 1
    assert result["run_success_rate"] == 0.5


def test_markdown_has_explicit_metric_labels():
    result = summarise([
        row("r1", True),
        row("r2", False, True),
    ])

    output = markdown(result)

    assert "Run success" in output
    assert "Run escalated" in output
    assert "Incident success" in output
    assert "Incident escalated" in output


def test_summary_outputs_use_temporary_directory(tmp_path):
    result = summarise([
        row("r1", True),
        row("r2", False, True),
    ])

    paths = write_outputs(result, tmp_path)

    assert (tmp_path / "summary.csv").exists()
    assert (tmp_path / "summary.md").exists()

    csv_text = (tmp_path / "summary.csv").read_text(
        encoding="utf-8"
    )

    assert "run_success_rate" in csv_text
    assert "run_escalation_rate" in csv_text
    assert len(paths) == 2


def test_empty_results():
    assert summarise([]) == []