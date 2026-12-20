import json

import pytest

from chaos import injector as inj
from chaos.injector import ChaosInjector, DockerController, RestrictedStore
from chaos.scenarios import SCENARIOS
from experiments.experiment_logger import ExperimentLogger

ALL = ("banking-api", "postgres", "redis", "payment-worker")


class FakeDocker:
    """Records every call. Only stop / start / status exist - nothing else can be called."""
    def __init__(self):
        self.running = {s: True for s in ALL}
        self.calls = []
        self.fail_stop_on = None

    def stop(self, name):
        self.calls.append(("stop", name))
        if name == self.fail_stop_on:
            raise RuntimeError("docker exploded")
        self.running[name] = False

    def start(self, name):
        self.calls.append(("start", name))
        self.running[name] = True

    def status(self, name):
        return "running" if self.running[name] else "exited"


class Clock:
    def __init__(self):
        self.t = 0.0

    def mono(self):
        return self.t

    def sleep(self, s):
        self.t += s


@pytest.fixture
def world(tmp_path):
    docker, clock = FakeDocker(), Clock()
    state = {"healthy": True, "unhealthy_polls": 0}

    def state_provider(name):
        return {"status": "running" if docker.running[name] else "exited", "health": "healthy"}

    def health_provider():
        if state["unhealthy_polls"] > 0:
            state["unhealthy_polls"] -= 1
            return {"all_healthy": False}
        return {"all_healthy": all(docker.running.values())}

    chaos = ChaosInjector(docker=docker, restricted_dir=tmp_path / "restricted", state_provider=state_provider,
                          health_provider=health_provider, reset_timeout=30, poll_seconds=2,
                          sleep=clock.sleep, monotonic=clock.mono)
    return chaos, docker, state, tmp_path


# ---------------------------------------------------------------- catalogue
def test_nine_scenarios_with_two_holdouts():
    assert list(SCENARIOS) == [f"S{i}" for i in range(1, 10)]
    assert [s.scenario_id for s in SCENARIOS.values() if s.scenario_set == "holdout"] == ["S8", "S9"]
    assert {s.expected_root_cause for s in SCENARIOS.values()} == {
        "API_STOPPED", "DATABASE_UNAVAILABLE", "REDIS_UNAVAILABLE", "WORKER_STOPPED", "HIGH_CPU",
        "MEMORY_LEAK", "BAD_DEPLOYMENT", "SLOW_DATABASE_QUERY", "WRONG_CONFIGURATION"}


def test_expected_symptoms_match_the_document():
    sym = {i: s.expected_symptom for i, s in SCENARIOS.items()}
    assert [sym[f"S{i}"] for i in (1, 2, 3, 4)] == ["SERVICE_DOWN"] * 4
    assert (sym["S5"], sym["S6"], sym["S7"], sym["S8"]) == ("HIGH_CPU", "HIGH_MEMORY", "ERROR_RATE_HIGH", "HIGH_LATENCY")


def test_root_causes_are_valid_enum_values_when_contracts_exist():
    enums = pytest.importorskip("contracts.enums")
    valid = {m.value for m in enums.RootCause}
    assert {s.expected_root_cause for s in SCENARIOS.values()} <= valid


def test_list_scenarios_exposes_only_ids_and_titles(world):
    chaos, *_ = world
    result = chaos.list_scenarios()
    assert all(set(s) == {"scenario_id", "title"} for s in result["scenarios"])
    assert "API_STOPPED" not in json.dumps(result)


# ---------------------------------------------------------------- inject
def test_inject_worker_stopped_stops_only_the_worker(world):
    chaos, docker, *_ = world
    result = chaos.inject("S4", run_id="run-001")
    assert result["ok"] is True and result["run_id"] == "run-001"
    assert result["injection_timestamp"].endswith("Z")
    assert docker.calls == [("stop", "payment-worker")]


def test_inject_result_and_docker_calls_contain_no_ground_truth(world):
    chaos, docker, *_ = world
    result = chaos.inject("S4", run_id="run-001")
    visible = json.dumps(result) + json.dumps(docker.calls) + json.dumps(chaos.status()) + json.dumps(chaos.list_scenarios())
    for s in SCENARIOS.values():
        for secret in (s.expected_root_cause, s.description):
            assert secret not in visible
    assert "WORKER_STOPPED" not in visible and "Payment worker stopped" not in json.dumps(result)


@pytest.mark.parametrize("sid,container", [("S1", "banking-api"), ("S2", "postgres"),
                                           ("S3", "redis"), ("S4", "payment-worker")])
def test_each_stop_scenario_stops_its_container(world, sid, container):
    chaos, docker, *_ = world
    assert chaos.inject(sid)["ok"]
    assert docker.calls == [("stop", container)]


def test_combined_failure_worker_plus_redis(world):
    chaos, docker, *_ = world
    assert chaos.inject(["S3", "S4"], run_id="run-combo")["ok"]
    assert sorted(docker.calls) == [("stop", "payment-worker"), ("stop", "redis")]


def test_unknown_scenario_changes_nothing(world):
    chaos, docker, *_ = world
    r = chaos.inject("S99")
    assert (r["ok"], r["error_code"]) == (False, "UNKNOWN_SCENARIO") and docker.calls == []


@pytest.mark.parametrize("sid", ["S5", "S6", "S7", "S8", "S9"])
def test_not_yet_implemented_scenarios_refuse_cleanly(world, sid):
    chaos, docker, *_ = world
    assert chaos.inject(sid)["error_code"] == "NOT_IMPLEMENTED" and docker.calls == []


def test_bad_inputs(world):
    chaos, docker, *_ = world
    assert chaos.inject([])["error_code"] == "NO_SCENARIO"
    assert chaos.inject(["S4", "S4"])["error_code"] == "DUPLICATE_SCENARIO"
    assert chaos.inject("S4", run_id="../../evil")["error_code"] == "INVALID_RUN_ID"
    assert docker.calls == []


def test_refuses_to_start_from_an_unhealthy_system(world):
    chaos, docker, *_ = world
    docker.running["payment-worker"] = False
    r = chaos.inject("S4")
    assert r["error_code"] == "TARGET_NOT_HEALTHY" and docker.calls == []


def test_only_one_active_run_at_a_time(world):
    chaos, docker, *_ = world
    chaos.inject("S4", run_id="run-001")
    assert chaos.inject("S3", run_id="run-002")["error_code"] == "RUN_ACTIVE"
    assert docker.calls == [("stop", "payment-worker")]


def test_run_id_cannot_be_reused(world):
    chaos, *_ = world
    chaos.inject("S4", run_id="run-001")
    chaos.reset()
    assert chaos.inject("S4", run_id="run-001")["error_code"] == "RUN_EXISTS"


def test_half_done_combined_injection_is_rolled_back(world):
    chaos, docker, *_ = world
    docker.fail_stop_on = "payment-worker"          # S3 (redis) is stopped first, then S4 fails
    r = chaos.inject(["S3", "S4"], run_id="run-x")
    assert r["error_code"] == "INJECTION_FAILED"
    assert all(docker.running.values())             # redis was started again
    assert chaos.status()["active"] is False
    assert chaos.store.load_run("run-x")["status"] == "aborted"


# ---------------------------------------------------------------- reset
def test_reset_restarts_and_waits_until_healthy(world):
    chaos, docker, state, _ = world
    chaos.inject("S4", run_id="run-001")
    state["unhealthy_polls"] = 3                    # still warming up for 3 polls
    r = chaos.reset()
    assert r["ok"] and r["reset"] and r["run_id"] == "run-001"
    assert r["seconds_to_healthy"] == 6.0           # 3 polls x 2 s
    assert docker.running["payment-worker"] is True
    assert chaos.status() == {"ok": True, "active": False, "run_id": None}


def test_reset_timeout_keeps_run_active_so_it_can_be_retried(world):
    chaos, docker, state, _ = world
    chaos.inject("S4", run_id="run-001")
    state["unhealthy_polls"] = 999
    r = chaos.reset()
    assert r["error_code"] == "RESET_TIMEOUT"
    assert chaos.status()["active"] is True
    state["unhealthy_polls"] = 0
    assert chaos.reset()["reset"] is True


def test_reset_with_nothing_active_is_harmless(world):
    chaos, docker, *_ = world
    assert chaos.reset() == {"ok": True, "reset": False, "message": "Nothing to reset."}
    assert docker.calls == []


def test_reset_is_idempotent(world):
    chaos, *_ = world
    chaos.inject("S4", run_id="run-001")
    chaos.reset()
    assert chaos.reset("run-001")["message"] == "Already reset."


def test_active_run_survives_a_restart_of_the_process(world):
    chaos, docker, state, tmp = world
    chaos.inject("S4", run_id="run-001")
    again = ChaosInjector(docker=docker, restricted_dir=tmp / "restricted", state_provider=chaos.state_provider,
                          health_provider=chaos.health_provider, sleep=lambda s: None, monotonic=Clock().mono)
    assert again.status()["run_id"] == "run-001"
    assert again.reset()["reset"] is True and docker.running["payment-worker"]


# ---------------------------------------------------------------- restricted record
def test_injection_is_logged_in_the_restricted_record_only(world):
    chaos, docker, state, tmp = world
    chaos.inject("S4", run_id="run-001")
    chaos.reset()
    events = [json.loads(l) for l in (tmp / "restricted" / "injection_log.jsonl").read_text().splitlines()]
    assert [e["event"] for e in events] == ["inject_started", "injected", "reset"]
    assert events[0]["scenario_ids"] == ["S4"]
    assert not any("expected" in json.dumps(e) or "WORKER_STOPPED" in json.dumps(e) for e in events)


# ---------------------------------------------------------------- ground truth -> results.csv
def _row(run_id, target, **over):
    row = {"run_id": run_id, "scenario_ids": ["S3", "S4"], "approach": "SentinelOps", "incident_ids": [f"i-{target}"],
           "injection_timestamp": "2026-12-19T10:00:00.000Z", "target": target}
    row.update(over)
    return row


def test_ground_truth_refused_while_run_is_not_finished(world, tmp_path):
    chaos, *_ = world
    log = ExperimentLogger(tmp_path / "results.csv")
    chaos.inject("S4", run_id="run-001")
    log.append_row(_row("run-001", "payment-worker", scenario_ids=["S4"]))
    assert chaos.record_ground_truth("run-001", log)["error_code"] == "RUN_NOT_COMPLETE"
    assert log.read_rows()[0]["root_cause_actual"] is None


def test_ground_truth_written_after_reset_for_combined_run(world, tmp_path):
    chaos, *_ = world
    log = ExperimentLogger(tmp_path / "results.csv")
    chaos.inject(["S3", "S4"], run_id="run-combo")
    log.append_row(_row("run-combo", "redis"))
    log.append_row(_row("run-combo", "payment-worker"))
    chaos.reset()
    r = chaos.record_ground_truth("run-combo", log)
    assert r == {"ok": True, "rows_updated": 2, "scenarios_without_rows": []}
    got = {x["target"]: x["root_cause_actual"] for x in log.read_rows()}
    assert got == {"redis": "REDIS_UNAVAILABLE", "payment-worker": "WORKER_STOPPED"}


def test_ground_truth_never_overwritten(world, tmp_path):
    chaos, *_ = world
    log = ExperimentLogger(tmp_path / "results.csv")
    chaos.inject("S4", run_id="run-001")
    log.append_row(_row("run-001", "payment-worker", scenario_ids=["S4"]))
    chaos.reset()
    assert chaos.record_ground_truth("run-001", log)["ok"]
    assert chaos.record_ground_truth("run-001", log)["error_code"] == "GROUND_TRUTH_ALREADY_SET"


def test_scenario_without_a_logged_incident_is_reported(world, tmp_path):
    chaos, *_ = world
    log = ExperimentLogger(tmp_path / "results.csv")
    chaos.inject("S4", run_id="run-001")
    chaos.reset()
    r = chaos.record_ground_truth("run-001", log)
    assert r["rows_updated"] == 0 and r["scenarios_without_rows"] == ["S4"]


def test_ground_truth_unknown_run(world, tmp_path):
    chaos, *_ = world
    assert chaos.record_ground_truth("nope", ExperimentLogger(tmp_path / "r.csv"))["error_code"] == "RUN_NOT_FOUND"


# ---------------------------------------------------------------- the real Docker controller is stop/start only
def test_docker_controller_rejects_unknown_containers_before_touching_docker():
    with pytest.raises(inj.ChaosError) as exc:
        DockerController().stop("some-other-container")
    assert exc.value.code == "INVALID_TARGET"


def test_injector_source_never_removes_kills_execs_or_touches_volumes():
    import re
    from pathlib import Path
    code = Path(inj.__file__).read_text()
    code = "\n".join(l for l in code.splitlines() if not l.strip().startswith("#"))
    for pat in (r"\.remove\(", r"\.kill\(", r"\.exec_run\(", r"\.prune\(", r"volumes", r"\.pause\(", r"\.restart\("):
        assert not re.search(pat, code.split('"""', 2)[2]), pat
