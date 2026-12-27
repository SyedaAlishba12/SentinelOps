"""calibrate, doctor and report."""
import csv
import json
import types

import pytest

from experiments import calibrate, doctor, report
from experiments.calibrate import RecordingCollector
from monitor.alerts import Thresholds


def obs(cpu=10.0, mem=20.0, mb=100.0, latency=50.0, err=0.0, healthy=True, status="running"):
    return {"banking-api": {"container_status": status, "cpu_percent": cpu, "memory_percent": mem, "memory_mb": mb,
                            "health": {"healthy": healthy}, "api": {"latency_ms": latency, "error_rate": err, "samples": 5}},
            "redis": {"container_status": "running", "cpu_percent": 1.0, "memory_percent": 2.0, "memory_mb": 5.0,
                      "health": {"healthy": True}, "api": None}}


class Feed:
    def __init__(self, items):
        self.items = list(items)

    def collect(self):
        return self.items.pop(0) if len(self.items) > 1 else self.items[0]


# ---------------------------------------------------------------- idle
def test_idle_summary_reports_mean_and_max_per_service():
    rec = RecordingCollector(Feed([obs(cpu=10), obs(cpu=30)]))
    result = calibrate.idle_check(rec, Thresholds(), polls=2, sleep=lambda s: None)
    api = result["summary"]["banking-api"]
    assert api["cpu_percent"] == {"mean": 20.0, "max": 30.0} and api["latency_ms"]["max"] == 50.0
    assert result["summary"]["redis"].get("latency_ms") is None and result["warnings"] == []


def test_idle_warns_when_a_healthy_peak_is_close_to_a_threshold():
    rec = RecordingCollector(Feed([obs(cpu=70), obs(err=0.18)]))
    warnings = calibrate.idle_check(rec, Thresholds(), polls=2, sleep=lambda s: None)["warnings"]
    assert any("CPU" in w for w in warnings) and any("error rate" in w for w in warnings)


def test_idle_warns_about_a_service_that_is_not_healthy():
    rec = RecordingCollector(Feed([obs(healthy=False)]))
    assert any("unhealthy" in w for w in calibrate.idle_check(rec, Thresholds(), polls=1)["warnings"])


def test_idle_sleeps_between_polls_only():
    pauses = []
    calibrate.idle_check(RecordingCollector(Feed([obs()])), Thresholds(), polls=3, interval=5, sleep=pauses.append)
    assert pauses == [5, 5]


# ---------------------------------------------------------------- scenario
class FakeInjector:
    def __init__(self, active=False, ok=True):
        self.calls, self.active, self.ok = [], active, ok

    def status(self):
        return {"active": self.active}

    def inject(self, ids, run_id):
        self.calls.append(("inject", ids))
        return {"ok": self.ok, "error_code": "X"}

    def reset(self, run_id):
        self.calls.append(("reset",))
        return {"ok": True, "reset": True}


class FakeMonitor:
    def __init__(self, recorder, alert_at):
        self.recorder, self.alert_at, self.polls = recorder, alert_at, 0
        self.on_alert = self.on_update = None

    def poll_once(self):
        self.polls += 1
        self.recorder.collect()
        if self.polls == self.alert_at:
            alert = {"alert_type": "HIGH_CPU", "service": "banking-api"}
            self.on_alert(alert)
            return [alert]
        return []


class Clock:
    def __init__(self):
        self.t = 0.0

    def sleep(self, s):
        self.t += s

    def mono(self):
        return self.t


def run_scenario(sid="S5", alert_at=3, **kw):
    clock, rec = Clock(), RecordingCollector(Feed([obs(cpu=95)]))
    injector = FakeInjector(**kw.pop("injector", {}))
    monitor = FakeMonitor(rec, alert_at)
    result = calibrate.scenario_check(injector, monitor, rec, sid, timeout=60, poll_interval=5, sleep=clock.sleep,
                                      monotonic=clock.mono, **kw)
    return result, injector


def test_scenario_reports_detection_time_and_always_resets():
    result, injector = run_scenario()
    assert result["seconds_to_first_alert"] == 10.0 and result["expected_symptom_seen"] is True
    assert result["alerts"] == [{"alert_type": "HIGH_CPU", "service": "banking-api", "seconds_after_injection": 10.0}]
    assert injector.calls == [("inject", ["S5"]), ("reset",)] and result["reset_ok"] is True
    assert result["peak"]["banking-api"]["cpu_percent"]["max"] == 95.0


def test_scenario_that_never_alerts_times_out_and_still_resets():
    result, injector = run_scenario(alert_at=999)
    assert result["timed_out"] is True and result["alerts"] == [] and result["expected_symptom_seen"] is False
    assert injector.calls[-1] == ("reset",)


def test_holdout_scenarios_are_refused_unless_asked_for():
    with pytest.raises(ValueError, match="hold-out"):
        run_scenario("S8")
    result, _ = run_scenario("S8", include_holdout=True)
    assert result["scenario_id"] == "S8"


def test_scenario_refuses_when_a_failure_is_already_active_or_injection_is_refused():
    with pytest.raises(ValueError, match="already"):
        run_scenario(injector={"active": True})
    with pytest.raises(ValueError, match="refused"):
        run_scenario(injector={"ok": False})
    with pytest.raises(ValueError, match="Unknown"):
        run_scenario("S99")


def test_a_broken_monitor_still_resets():
    class Broken(FakeMonitor):
        def poll_once(self):
            raise RuntimeError("x")
    clock, rec, injector = Clock(), RecordingCollector(Feed([obs()])), FakeInjector()
    with pytest.raises(RuntimeError):
        calibrate.scenario_check(injector, Broken(rec, 1), rec, "S5", sleep=clock.sleep, monotonic=clock.mono)
    assert injector.calls[-1] == ("reset",)


def test_save_report_writes_json(tmp_path):
    path = calibrate.save_report({"kind": "scenario", "scenario_id": "S5", "x": 1}, tmp_path)
    assert json.loads(path.read_text())["x"] == 1 and "scenario-s5" in path.name


# ---------------------------------------------------------------- doctor
def test_doctor_lists_passes_failures_and_notes():
    lines = []
    code = doctor.run_checks([("a", lambda: None), ("b", lambda: "fix it"), ("c", lambda: "NOTE: later")], lines.append)
    text = "\n".join(lines)
    assert code == 1 and "[ OK ] a" in text and "[FAIL] b" in text and "fix it" in text and "[NOTE] c" in text
    assert "2 of 3 checks passed" in text


def test_doctor_passes_when_every_check_passes():
    assert doctor.run_checks([("a", lambda: None)], lambda s: None) == 0


def test_doctor_reports_an_unexpected_error_by_type_only():
    def boom():
        raise RuntimeError("password=hunter2")
    lines = []
    assert doctor.run_checks([("x", boom)], lines.append) == 1
    assert "RuntimeError" in "\n".join(lines) and "hunter2" not in "\n".join(lines)


def test_approval_service_check_needs_a_local_address(monkeypatch):
    monkeypatch.delenv("APPROVAL_SERVICE_URL", raising=False)
    assert "APPROVAL_SERVICE_URL" in doctor._approval_service_up()
    monkeypatch.setenv("APPROVAL_SERVICE_URL", "http://example.com")
    assert "this machine" in doctor._approval_service_up()
    monkeypatch.setenv("APPROVAL_SERVICE_URL", "http://127.0.0.1:9")
    assert "not answering" in doctor._approval_service_up()


def test_the_real_check_list_is_built_without_touching_anything():
    names = [n for n, _ in doctor.default_checks()]
    assert len(names) == 12 and "approval API answering (Member 1)" in names


# ---------------------------------------------------------------- report
def row(run, ids, approach, **over):
    base = {"run_id": run, "scenario_ids": ids, "approach": approach, "detection_time": 5.0, "diagnosis_time": None,
            "total_recovery_time": 30.0, "recovery_time_excl_approval": 25.0, "approval_wait_time": 5.0,
            "tool_call_count": None, "retry_count": 0, "recovery_success": True, "escalated": False,
            "root_cause_predicted": None, "root_cause_actual": "WORKER_STOPPED"}
    base.update(over)
    return base


def test_summary_uses_only_rows_that_have_a_value_and_keeps_failures_in_rates():
    rows = [row("a", ["S4"], "Baseline"),
            row("b", ["S4"], "Baseline", total_recovery_time=None, recovery_success=False, escalated=True,
                recovery_time_excl_approval=None)]
    s = report.summarise(rows)[0]
    assert s["runs"] == 2 and s["recovery_success_rate"] == 0.5 and s["escalation_rate"] == 0.5
    assert s["total_recovery_time_mean"] == 30.0 and s["total_recovery_time_n"] == 1
    assert s["diagnosis_time_mean"] is None and s["diagnosis_accuracy"] is None


def test_diagnosis_accuracy_counts_graded_rows_only():
    rows = [row("a", ["S4"], "SentinelOps", root_cause_predicted="WORKER_STOPPED"),
            row("b", ["S4"], "SentinelOps", root_cause_predicted="UNKNOWN"),
            row("c", ["S4"], "SentinelOps", root_cause_predicted=None)]
    s = report.summarise(rows)[0]
    assert s["diagnosis_accuracy"] == 0.5 and s["diagnosis_graded_n"] == 2


def test_holdout_scenarios_are_reported_apart_and_combined_runs_keep_their_own_group():
    rows = [row("a", ["S1"], "Baseline"), row("b", ["S8"], "Baseline"), row("c", ["S3", "S4"], "Baseline")]
    summary = report.summarise(rows)
    assert {(r["scenarios"], r["set"]) for r in summary} == {("S1", "known"), ("S8", "holdout"), ("S3+S4", "known")}
    text = report.markdown(summary)
    assert text.index("## Known scenarios") < text.index("## Hold-out scenarios")
    assert "| S8 |" in text.split("## Hold-out scenarios")[1] and "| S8 |" not in text.split("## Hold-out scenarios")[0]


def test_markdown_shows_n_and_never_invents_numbers():
    text = report.markdown(report.summarise([row("a", ["S4"], "Baseline")]))
    assert "n/a" in text and "30.0 (1)" in text and "None" not in text


def test_outputs_are_written_with_null_not_blank(tmp_path):
    paths = report.write_outputs(report.summarise([row("a", ["S4"], "Baseline")]), tmp_path)
    with open(tmp_path / "summary.csv", newline="") as fh:
        first = next(csv.DictReader(fh))
    assert first["diagnosis_time_mean"] == "null" and {p.name for p in paths} == {"summary.csv", "summary.md"}


def test_approach_order_is_manual_baseline_sentinelops():
    rows = [row("a", ["S1"], "SentinelOps"), row("b", ["S1"], "Manual"), row("c", ["S1"], "Baseline")]
    assert [r["approach"] for r in report.summarise(rows)] == ["Manual", "Baseline", "SentinelOps"]


def test_charts_are_skipped_without_matplotlib(monkeypatch, tmp_path):
    import builtins
    real = builtins.__import__
    monkeypatch.setattr(builtins, "__import__", lambda n, *a, **k: (_ for _ in ()).throw(ImportError()) if n.startswith("matplotlib") else real(n, *a, **k))
    assert report.write_charts(report.summarise([row("a", ["S1"], "Baseline")]), tmp_path) == []


# ---------------------------------------------------------------- command line
def test_cli_report_with_no_rows_says_so(tmp_path, monkeypatch, capsys):
    from experiments import __main__ as cli
    monkeypatch.chdir(tmp_path)
    assert cli.main(["report"]) == 0
    assert "no rows" in capsys.readouterr().out


def test_cli_report_writes_files_from_results_csv(tmp_path, monkeypatch, capsys):
    from experiments import __main__ as cli
    from experiments.experiment_logger import ExperimentLogger
    monkeypatch.chdir(tmp_path)
    ExperimentLogger().append_row({"run_id": "baseline-s4-01", "scenario_ids": ["S4"], "approach": "Baseline",
                                   "incident_ids": ["i1"], "injection_timestamp": "2026-12-19T10:00:00.000Z",
                                   "target": "payment-worker", "recovery_success": True})
    assert cli.main(["report"]) == 0
    assert (tmp_path / "experiments" / "summary.md").exists() and "summary.csv" in capsys.readouterr().out


def test_cli_check_runs_the_doctor(monkeypatch):
    from experiments import __main__ as cli
    monkeypatch.setattr(doctor, "default_checks", lambda: [("x", lambda: None)])
    assert cli.main(["check"]) == 0
    monkeypatch.setattr(doctor, "default_checks", lambda: [("x", lambda: "broken")])
    assert cli.main(["check"]) == 1


def test_cli_calibrate_needs_a_scenario_name_and_refuses_when_not_ready(monkeypatch, capsys):
    from experiments import __main__ as cli, wiring
    monkeypatch.setattr(wiring, "probe_user_can_log_in", lambda: "Set API_PROBE_USER")
    assert cli.main(["calibrate", "idle"]) == 2
    assert "Not ready" in capsys.readouterr().out
