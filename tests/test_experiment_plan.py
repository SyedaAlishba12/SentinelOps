import json

import pytest

from chaos.scenarios import SCENARIOS
from experiments import frozen_config as fc
from experiments import plan
from experiments.runner import RunSettings
from monitor.alerts import AlertType, Thresholds


def test_full_plan_matches_the_document_90_automated_and_27_manual():
    p = plan.build_plan(include_holdout=True)
    assert plan.totals(p) == {"automated": 90, "manual": 27, "total": 117}
    per = {}
    for run in p:
        per.setdefault((run.scenario_ids, run.approach), 0)
        per[(run.scenario_ids, run.approach)] += 1
    assert all(per[((s,), a)] == (3 if a == "Manual" else 5) for s in plan.ALL_SCENARIOS for a in plan.APPROACHES)


def test_holdout_scenarios_are_excluded_unless_asked_for():
    default = plan.build_plan()
    assert {s for r in default for s in r.scenario_ids} == set(plan.KNOWN)
    with pytest.raises(ValueError, match="hold-out"):
        plan.build_plan(["S8"])
    with pytest.raises(ValueError, match="hold-out"):
        plan.build_plan([["S3", "S9"]])
    assert plan.build_plan(["S8"], include_holdout=True)


def test_plan_is_interleaved_so_approaches_share_conditions():
    p = plan.build_plan(["S1", "S2"], ["Baseline", "SentinelOps"], {"Baseline": 2, "SentinelOps": 2})
    assert [(r.scenario_ids[0], r.approach, r.repetition) for r in p[:4]] == [
        ("S1", "Baseline", 1), ("S1", "SentinelOps", 1), ("S2", "Baseline", 1), ("S2", "SentinelOps", 1)]
    assert p[4].repetition == 2


def test_run_ids_are_unique_stable_and_readable():
    p = plan.build_plan(include_holdout=True)
    assert len({r.run_id for r in p}) == len(p)
    assert plan.run_id_for("SentinelOps", ("S3", "S4"), 2) == "sentinelops-s3+s4-02"
    assert plan.build_plan(["S1"], ["Baseline"])[0].run_id == "baseline-s1-01"


def test_combined_run_is_one_planned_run_with_several_scenarios():
    p = plan.build_plan([["S3", "S4"]], ["SentinelOps"], {"SentinelOps": 2})
    assert [(r.scenario_ids, r.repetition) for r in p] == [(("S3", "S4"), 1), (("S3", "S4"), 2)]


@pytest.mark.parametrize("bad", [["S0"], [[]], ["S1", "S1x"], [["S1", "S1"]]])
def test_bad_selections_are_refused(bad):
    with pytest.raises(ValueError):
        plan.build_plan(bad, include_holdout=True)


def test_unknown_approach_is_refused():
    with pytest.raises(ValueError):
        plan.build_plan(["S1"], ["Human"])


def test_remaining_and_progress_report_real_numbers():
    p = plan.build_plan(["S1"], ["Baseline"], {"Baseline": 5})
    rows = [{"run_id": "baseline-s1-01"}, {"run_id": "baseline-s1-02"}, {"run_id": "baseline-s1-02"}]
    assert [r.repetition for r in plan.remaining(p, rows)] == [3, 4, 5]
    assert plan.progress_table(p, rows) == [{"scenarios": "S1", "approach": "Baseline", "planned": 5, "done": 2}]


def test_cli_plan_and_status_print_the_totals(capsys, tmp_path, monkeypatch):
    from experiments import __main__ as cli
    monkeypatch.chdir(tmp_path)
    assert cli.main(["plan", "--include-holdout"]) == 0
    assert "117 runs (90 automated, 27 manual)" in capsys.readouterr().out
    assert cli.main(["plan", "--scenarios", "S8"]) == 2
    assert "hold-out" in capsys.readouterr().out
    assert cli.main(["status", "--approaches", "Manual", "--repeat", "3"]) == 0
    assert "21 runs" in capsys.readouterr().out


# ---------------------------------------------------------------- frozen configuration
def config(**changes):
    thresholds = Thresholds(**changes.pop("thresholds", {}))
    return fc.current_config(thresholds, RunSettings(**changes), 5.0, SCENARIOS)


def test_fingerprint_is_stable_and_changes_with_any_setting():
    assert fc.fingerprint(config()) == fc.fingerprint(config())
    assert fc.fingerprint(config(thresholds={"cpu_percent": 70.0})) != fc.fingerprint(config())
    assert fc.fingerprint(config(poll_interval=2.0)) != fc.fingerprint(config())


def test_config_is_plain_json_with_enum_keys_converted():
    text = json.dumps(config())
    assert AlertType.SERVICE_DOWN.value in text


def test_nothing_frozen_yet_is_reported_as_none(tmp_path):
    assert fc.differences(config(), tmp_path / "f.json") is None


def test_unchanged_config_has_no_differences(tmp_path):
    path = tmp_path / "f.json"
    fc.freeze(config(), path)
    assert fc.differences(config(), path) == []


def test_changed_threshold_is_named(tmp_path):
    path = tmp_path / "f.json"
    fc.freeze(config(), path)
    diffs = fc.differences(config(thresholds={"latency_ms": 500.0}), path)
    assert len(diffs) == 1 and "latency_ms" in diffs[0] and "1000" in diffs[0] and "500" in diffs[0]


def test_changed_scenario_parameter_is_detected(tmp_path):
    path = tmp_path / "f.json"
    fc.freeze(config(), path)
    changed = config()
    changed["scenario_parameters"]["S5"]["threads"] = 12
    assert any("S5" in d for d in fc.differences(changed, path))


def test_run_command_refuses_without_a_freeze_or_after_a_change(tmp_path, monkeypatch, capsys):
    from experiments import __main__ as cli, wiring
    monkeypatch.chdir(tmp_path)
    assert cli.main(["run", "--approach", "Baseline", "--scenarios", "S1"]) == 2
    assert "freeze" in capsys.readouterr().out
    fc.freeze(wiring.frozen_config_for("SentinelOps"))
    monkeypatch.setattr(wiring, "frozen_config_for", lambda a: {**wiring.frozen_config_for.__wrapped__(a)}
                        if hasattr(wiring.frozen_config_for, "__wrapped__") else {"x": 1})
    assert cli.main(["run", "--approach", "Baseline", "--scenarios", "S1"]) == 2
    assert "changed since" in capsys.readouterr().out.lower()


# ---------------------------------------------------------------- wiring preflight and frozen traffic settings
def test_probe_preflight_explains_a_missing_demo_user(monkeypatch):
    from experiments import wiring
    monkeypatch.delenv("API_PROBE_USER", raising=False)
    monkeypatch.delenv("API_PROBE_PASSWORD", raising=False)
    assert "API_PROBE_USER" in wiring.probe_user_can_log_in()


def test_probe_preflight_passes_only_when_the_flow_works(monkeypatch):
    from experiments import wiring
    monkeypatch.setenv("API_PROBE_USER", "ali")
    monkeypatch.setenv("API_PROBE_PASSWORD", "pw")
    monkeypatch.setattr(wiring.api_probe, "run_configured", lambda: {"ok": True, "status": "ok"})
    assert wiring.probe_user_can_log_in() is None
    monkeypatch.setattr(wiring.api_probe, "run_configured", lambda: {"ok": False, "status": "login_failed"})
    assert "login_failed" in wiring.probe_user_can_log_in()


def test_frozen_config_includes_the_traffic_settings(monkeypatch):
    from experiments import wiring
    monkeypatch.setenv("TRAFFIC_CLIENTS", "10")
    first = fc.fingerprint(wiring.frozen_config_for("SentinelOps"))
    monkeypatch.setenv("TRAFFIC_CLIENTS", "20")
    assert fc.fingerprint(wiring.frozen_config_for("SentinelOps")) != first


def test_frozen_config_includes_the_supervisors_approval_timeout(monkeypatch):
    from experiments import wiring
    monkeypatch.setenv("APPROVAL_TIMEOUT_SECONDS", "300")
    first = fc.fingerprint(wiring.frozen_config_for("SentinelOps"))
    monkeypatch.setenv("APPROVAL_TIMEOUT_SECONDS", "120")
    assert fc.fingerprint(wiring.frozen_config_for("SentinelOps")) != first


# ---------------------------------------------------------------- reserved run IDs

def test_reserved_run_id_gets_a_retry_id():
    p = plan.build_plan(
        ["S2"], ["Baseline"], {"Baseline": 1},
        rows=[],
        reserved_ids={"baseline-s2-01"},
    )

    assert p[0].run_id == "baseline-s2-01-retry-01"
    assert len(plan.remaining(p, [])) == 1


def test_reserved_retry_id_gets_next_retry_id():
    p = plan.build_plan(
        ["S2"], ["Baseline"], {"Baseline": 1},
        rows=[],
        reserved_ids={
            "baseline-s2-01",
            "baseline-s2-01-retry-01",
        },
    )

    assert p[0].run_id == "baseline-s2-01-retry-02"


def test_completed_retry_is_not_scheduled_again():
    rows = [{"run_id": "baseline-s2-01-retry-01"}]

    p = plan.build_plan(
        ["S2"], ["Baseline"], {"Baseline": 1},
        rows=rows,
        reserved_ids={
            "baseline-s2-01",
            "baseline-s2-01-retry-01",
        },
    )

    assert p[0].run_id == "baseline-s2-01-retry-01"
    assert plan.remaining(p, rows) == []


def test_reserved_id_without_csv_row_is_not_completed():
    rows = []

    p = plan.build_plan(
        ["S2"], ["Baseline"], {"Baseline": 1},
        rows=rows,
        reserved_ids={"baseline-s2-01"},
    )

    assert plan.progress_table(p, rows)[0]["done"] == 0
    assert len(plan.remaining(p, rows)) == 1
