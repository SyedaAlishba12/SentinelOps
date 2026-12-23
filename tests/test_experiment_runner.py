"""The run loop with fakes for the Monitor, the approach, the injector and time."""
import json
import types
from datetime import datetime, timedelta, timezone

import pytest

from experiments.experiment_logger import ExperimentLogger
from experiments.runner import ExperimentRunner, HarnessError, RunSettings
from experiments.timeline import Approval

T0 = datetime(2026, 12, 21, 10, 0, 0, tzinfo=timezone.utc)


def iso(dt):
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class World:
    """Fake time: sleeping advances both the monotonic and the wall clock."""

    def __init__(self):
        self.t = 0.0

    def now(self):
        return T0 + timedelta(seconds=self.t)

    def mono(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


class FakeInjector:
    def __init__(self, world, rows_logger=None):
        self.world, self.calls, self.active = world, [], False
        self.inject_result = None
        self.reset_result = {"ok": True, "reset": True, "seconds_to_healthy": 4.0}
        self.truth_result = {"ok": True, "rows_updated": 1}
        self.rows_at_truth = None
        self.logger = rows_logger

    def status(self):
        return {"ok": True, "active": self.active}

    def inject(self, ids, run_id):
        self.calls.append(("inject", list(ids), run_id))
        if self.inject_result:
            return self.inject_result
        self.active = True
        return {"ok": True, "run_id": run_id, "injection_timestamp": iso(self.world.now())}

    def reset(self, run_id):
        self.calls.append(("reset", run_id))
        if self.reset_result.get("ok"):
            self.active = False
        return self.reset_result

    def record_ground_truth(self, run_id, logger):
        self.calls.append(("truth", run_id))
        self.rows_at_truth = len(logger.read_rows())
        return self.truth_result


class FakeManager:
    def __init__(self):
        self.closed = []


class FakeMonitor:
    """script: {poll_number: [callables(monitor)]}. Poll numbers start at 1."""

    def __init__(self, world, on_alert, on_update, script):
        self.world, self.on_alert, self.on_update, self.script = world, on_alert, on_update, script
        self.manager, self.polls = FakeManager(), 0

    def poll_once(self, now=None):
        self.polls += 1
        for action in self.script.get(self.polls, []):
            action(self)
        return []

    def alert(self, incident_id, service, alert_type="SERVICE_DOWN"):
        return lambda m: m.on_alert({"incident_id": incident_id, "service": service, "alert_type": alert_type,
                                     "timestamp": iso(m.world.now()), "related_to_incident_id": None})

    def attach(self, incident_id, service):
        return lambda m: m.on_update({"incident_id": incident_id, "related_to_incident_id": incident_id,
                                      "service": service, "alert_type": "HIGH_LATENCY"})

    def close(self, incident_id, service):
        return lambda m: m.manager.closed.append(
            {"incident_id": incident_id, "service": service, "closed_at": iso(m.world.now())})


class FakeAdapter:
    approach = "SentinelOps"

    def __init__(self):
        self.started, self.updates, self.statuses, self.partial = [], [], {}, {}
        self.is_busy, self.shut, self.fail_start = False, False, False

    def start_incident(self, alert):
        if self.fail_start:
            raise RuntimeError("boom")
        self.started.append(alert)

    def note_update(self, alert):
        self.updates.append(alert)

    def status(self, incident_id):
        return self.statuses.get(incident_id, "finished")

    def collect(self, incident_id):
        return dict(self.partial.get(incident_id, {}))

    def busy(self):
        return self.is_busy

    def shutdown(self):
        self.shut = True


class FakeApprover:
    def __init__(self, belongs):
        self.belongs, self.started, self.stopped, self.decisions, self.delay = belongs, False, False, [], 5.0

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


@pytest.fixture
def env(tmp_path):
    world = World()
    ctx = types.SimpleNamespace(world=world, injector=FakeInjector(world), adapter=FakeAdapter(),
                                logger=ExperimentLogger(tmp_path / "results.csv"),
                                health={"all_healthy": True, "services": {}}, script={}, approvers=[],
                                audit=tmp_path / "audit.jsonl", monitors=[])
    ctx.injector.logger = ctx.logger

    def monitor_factory(on_alert, on_update, run_id):
        m = FakeMonitor(world, on_alert, on_update, ctx.script)
        ctx.monitors.append(m)
        return m

    def approver_factory(belongs):
        a = FakeApprover(belongs)
        ctx.approvers.append(a)
        return a

    def build(**settings):
        s = RunSettings(poll_interval=5.0, warmup_polls=2, run_timeout=300, settle_grace=10,
                        post_finish_wait=20, busy_wait=3, **settings)
        return ExperimentRunner(ctx.injector, monitor_factory, ctx.adapter, ctx.logger,
                                lambda: ctx.health, approver_factory, s, audit_path=ctx.audit,
                                now=world.now, sleep=world.sleep, monotonic=world.mono)

    ctx.build = build
    return ctx


def happy_script(ctx, incident="inc-1", service="payment-worker", alert_poll=4, close_poll=8):
    m = FakeMonitor  # for readability of the lambdas below
    ctx.script[alert_poll] = [lambda mon: m.alert(mon, incident, service)(mon)]
    ctx.script[close_poll] = [lambda mon: m.close(mon, incident, service)(mon)]


# ---------------------------------------------------------------- the happy path
def test_one_incident_from_injection_to_confirmed_recovery(env):
    happy_script(env)
    result = env.build().run(["S4"], "r1")
    row = env.logger.read_rows()[0]
    assert result["rows"] == 1 and not result["timed_out"]
    assert row["incident_ids"] == ["inc-1"] and row["scenario_ids"] == ["S4"] and row["approach"] == "SentinelOps"
    assert row["target"] == "payment-worker" and row["alert_type"] == "SERVICE_DOWN"
    assert row["recovery_success"] is True
    # warm-up = polls 1-2 (t=0,5), inject at t=10; poll 3 at t=10, poll 4 (alert) at t=15, poll 8 (close) at t=35
    assert row["detection_time"] == 5.0 and row["total_recovery_time"] == 25.0
    assert row["recovery_time_excl_approval"] == 25.0 and row["approval_wait_time"] == 0.0


def test_ground_truth_is_written_after_reset_and_after_the_rows(env):
    happy_script(env)
    env.build().run(["S4"], "r1")
    assert [c[0] for c in env.injector.calls] == ["inject", "reset", "truth"]
    assert env.injector.rows_at_truth == 1                    # the row existed before ground truth was asked for


def test_the_approach_never_receives_scenario_information(env):
    happy_script(env)
    env.build().run(["S4"], "r1")
    text = json.dumps(env.adapter.started).lower()
    for word in ("s4", "scenario", "chaos", "worker_stopped", "root_cause", "r1"):
        assert word not in text


def test_approver_is_started_stopped_and_scoped_to_the_runs_incidents(env):
    happy_script(env)
    env.build().run(["S4"], "r1")
    approver = env.approvers[0]
    assert approver.started and approver.stopped
    assert approver.belongs("inc-1") is True and approver.belongs("someone-elses") is False


def test_adapter_is_shut_down_before_the_reset(env):
    happy_script(env)
    env.build().run(["S4"], "r1")
    assert env.adapter.shut is True


def test_fingerprint_is_written_into_the_notes(env):
    happy_script(env)
    env.build(fingerprint="abc123def456").run(["S4"], "r1")
    assert "cfg=abc123def456" in env.logger.read_rows()[0]["notes"]


def test_diagnosis_and_approval_facts_flow_into_the_row(env):
    happy_script(env)
    env.adapter.partial["inc-1"] = {
        "diagnosis_completed_timestamp": iso(T0 + timedelta(seconds=19)), "root_cause_predicted": "WORKER_STOPPED",
        "action_proposed": "restart_container", "retry_count": 0, "tool_call_count": 3,
        "approvals": [{"approval_id": "a1", "requested_at": iso(T0 + timedelta(seconds=21)),
                       "decided_at": iso(T0 + timedelta(seconds=26)), "status": "APPROVED"}]}
    env.build().run(["S4"], "r1")
    row = env.logger.read_rows()[0]
    assert row["diagnosis_time"] == 4.0 and row["root_cause_predicted"] == "WORKER_STOPPED"
    assert row["approval_wait_time"] == 5.0 and row["recovery_time_excl_approval"] == 20.0
    assert row["tool_call_count"] == 3 and row["approval_status"] == "APPROVED"


def test_action_executed_comes_from_the_executor_audit(env):
    happy_script(env)
    env.audit.write_text("\n".join(json.dumps(e) for e in [
        {"incident_id": "inc-1", "action": "restart_container", "target": "payment-worker", "outcome": "executed"},
        {"incident_id": "other", "action": "restart_container", "target": "redis", "outcome": "executed"}]) + "\n")
    env.build().run(["S4"], "r1")
    row = env.logger.read_rows()[0]
    assert row["action_executed"] == "restart_container" and "recovered without" not in (row["notes"] or "")


def test_recovery_without_any_executed_action_is_flagged(env):
    happy_script(env)
    env.build().run(["S4"], "r1")
    assert "recovered without any executed action" in env.logger.read_rows()[0]["notes"]


def test_wrong_target_remediation_stays_visible(env):
    happy_script(env)
    env.audit.write_text(json.dumps({"incident_id": "inc-1", "action": "restart_container",
                                     "target": "postgres", "outcome": "executed"}) + "\n")
    env.build().run(["S4"], "r1")
    assert env.logger.read_rows()[0]["action_executed"] == "restart_container(postgres)"


# ---------------------------------------------------------------- when things go wrong
def test_run_that_is_still_busy_at_the_limit_hits_the_time_limit_and_is_kept(env):
    env.script[4] = [lambda mon: FakeMonitor.alert(mon, "inc-1", "payment-worker")(mon)]
    env.adapter.statuses["inc-1"] = "running"               # the approach never finishes
    result = env.build().run(["S4"], "r1")
    row = env.logger.read_rows()[0]
    assert result["timed_out"] is True and env.world.t >= 300
    assert row["recovery_success"] is False and row["total_recovery_time"] is None
    assert "limit" in row["notes"]
    assert [c[0] for c in env.injector.calls] == ["inject", "reset", "truth"]       # still reset, still recorded


def test_finished_but_never_closed_incident_ends_after_post_finish_wait_not_the_full_limit(env):
    env.script[4] = [lambda mon: FakeMonitor.alert(mon, "inc-1", "payment-worker")(mon)]
    result = env.build().run(["S4"], "r1")               # status "finished", but the Monitor never closes it
    row = env.logger.read_rows()[0]
    assert result["timed_out"] is False and env.world.t < 100
    assert row["recovery_success"] is False and row["total_recovery_time"] is None


def test_escalated_incident_settles_without_closure(env):
    env.script[4] = [lambda mon: FakeMonitor.alert(mon, "inc-1", "payment-worker")(mon)]
    env.adapter.statuses["inc-1"] = "escalated"
    env.adapter.partial["inc-1"] = {"escalated": True, "escalation_timestamp": iso(T0 + timedelta(seconds=30))}
    result = env.build().run(["S4"], "r1")
    row = env.logger.read_rows()[0]
    assert result["timed_out"] is False
    assert row["escalated"] is True and row["recovery_success"] is False and row["escalation_timestamp"]


def test_running_approach_keeps_the_run_open_until_it_finishes(env):
    happy_script(env, close_poll=6)
    env.adapter.statuses["inc-1"] = "running"
    runner = env.build()
    original = env.adapter.status
    calls = {"n": 0}

    def status(incident_id):
        calls["n"] += 1
        return "running" if calls["n"] < 6 else "finished"
    env.adapter.status = status
    result = runner.run(["S4"], "r1")
    assert calls["n"] >= 6 and result["timed_out"] is False


def test_monitor_closing_while_health_still_fails_is_not_recovery(env):
    happy_script(env)
    env.health = {"all_healthy": False, "services": {"payment-worker": {"healthy": False}}}

    def preflight_ok_then_bad(runner_health=env):
        return None
    runner = env.build()
    # healthy for the preflight, unhealthy afterwards
    state = {"first": True}

    def health():
        if state["first"]:
            state["first"] = False
            return {"all_healthy": True, "services": {}}
        return env.health
    runner.health_provider = health
    runner.run(["S4"], "r1")
    row = env.logger.read_rows()[0]
    assert row["recovery_success"] is False and "health check still failed" in row["notes"]


def test_no_incident_at_all_still_writes_a_row_per_scenario_and_ground_truth(env):
    env.build().run(["S4", "S3"], "r1")
    rows = env.logger.read_rows()
    assert sorted(r["target"] for r in rows) == ["payment-worker", "redis"]
    assert all(r["incident_ids"] is None and r["recovery_success"] is False for r in rows)
    assert all("no incident was detected" in r["notes"] for r in rows)
    assert env.injector.calls[-1][0] == "truth"


def test_combined_run_one_row_per_incident_with_shared_run_and_scenarios(env):
    env.script[4] = [lambda mon: FakeMonitor.alert(mon, "inc-w", "payment-worker")(mon),
                     lambda mon: FakeMonitor.alert(mon, "inc-r", "redis")(mon)]
    env.script[8] = [lambda mon: FakeMonitor.close(mon, "inc-w", "payment-worker")(mon),
                     lambda mon: FakeMonitor.close(mon, "inc-r", "redis")(mon)]
    env.build(expected_min_incidents=2).run(["S4", "S3"], "r1")
    rows = env.logger.read_rows()
    assert len(rows) == 2 and {r["run_id"] for r in rows} == {"r1"}
    assert all(r["scenario_ids"] == ["S4", "S3"] for r in rows)
    assert sorted(r["target"] for r in rows) == ["payment-worker", "redis"]


def test_run_waits_for_the_expected_number_of_incidents(env):
    env.script[4] = [lambda mon: FakeMonitor.alert(mon, "inc-w", "payment-worker")(mon)]
    env.script[5] = [lambda mon: FakeMonitor.close(mon, "inc-w", "payment-worker")(mon)]
    env.script[12] = [lambda mon: FakeMonitor.alert(mon, "inc-r", "redis")(mon)]
    env.script[14] = [lambda mon: FakeMonitor.close(mon, "inc-r", "redis")(mon)]
    env.build(expected_min_incidents=2).run(["S4", "S3"], "r1")
    assert len(env.logger.read_rows()) == 2


def test_attached_symptoms_do_not_create_rows_but_are_noted(env):
    happy_script(env)
    env.script[5] = [lambda mon: FakeMonitor.attach(mon, "inc-1", "banking-api")(mon)]
    env.build().run(["S4"], "r1")
    rows = env.logger.read_rows()
    assert len(rows) == 1 and "1 dependent symptom(s) attached" in rows[0]["notes"]
    assert len(env.adapter.updates) == 1 and len(env.adapter.started) == 1


def test_duplicate_alert_for_the_same_incident_starts_one_workflow(env):
    env.script[4] = [lambda mon: FakeMonitor.alert(mon, "inc-1", "payment-worker")(mon)] * 2
    env.script[8] = [lambda mon: FakeMonitor.close(mon, "inc-1", "payment-worker")(mon)]
    env.build().run(["S4"], "r1")
    assert len(env.adapter.started) == 1


def test_adapter_failure_to_start_is_noted_and_the_run_continues(env):
    happy_script(env)
    env.adapter.fail_start = True
    env.build().run(["S4"], "r1")
    row = env.logger.read_rows()[0]
    assert "could not start the approach" in row["notes"]


def test_unreadable_approach_records_are_noted(env):
    happy_script(env)

    def boom(incident_id):
        raise RuntimeError("db down")
    env.adapter.collect = boom
    env.build().run(["S4"], "r1")
    assert "records could not be read" in env.logger.read_rows()[0]["notes"]


# ---------------------------------------------------------------- refusing to start / stopping the batch
def test_refuses_to_start_while_a_failure_is_injected(env):
    env.injector.active = True
    with pytest.raises(HarnessError, match="still injected"):
        env.build().run(["S4"], "r1")
    assert env.injector.calls == []


def test_refuses_to_start_from_an_unhealthy_system(env):
    env.health = {"all_healthy": False}
    with pytest.raises(HarnessError, match="not healthy"):
        env.build().run(["S4"], "r1")
    assert env.injector.calls == []


def test_custom_preflight_checks_can_refuse(env):
    runner = env.build()
    runner.preflight_checks.append(lambda: "api is not on the known-good image")
    with pytest.raises(HarnessError, match="known-good"):
        runner.run(["S4"], "r1")
    assert env.injector.calls == []


def test_alert_before_injection_means_a_dirty_start(env):
    env.script[1] = [lambda mon: FakeMonitor.alert(mon, "early", "redis")(mon)]
    with pytest.raises(HarnessError, match="before injection"):
        env.build().run(["S4"], "r1")
    assert env.injector.calls == [] and env.adapter.started == []


def test_unknown_scenario_is_refused(env):
    with pytest.raises(HarnessError):
        env.build().run(["S99"], "r1")
    with pytest.raises(HarnessError):
        env.build().run([], "r1")


def test_refused_injection_changes_nothing_and_writes_nothing(env):
    env.injector.inject_result = {"ok": False, "error_code": "TARGET_NOT_HEALTHY"}
    with pytest.raises(HarnessError, match="TARGET_NOT_HEALTHY"):
        env.build().run(["S4"], "r1")
    assert env.logger.read_rows() == [] and [c[0] for c in env.injector.calls] == ["inject"]


def test_failed_reset_keeps_the_rows_skips_ground_truth_and_stops_the_batch(env):
    happy_script(env)
    env.injector.reset_result = {"ok": False, "error_code": "RESET_TIMEOUT"}
    with pytest.raises(HarnessError, match="reset failed"):
        env.build().run(["S4"], "r1")
    assert len(env.logger.read_rows()) == 1 and "reset failed after this run" in env.logger.read_rows()[0]["notes"]
    assert "truth" not in [c[0] for c in env.injector.calls]


def test_approach_still_running_after_the_run_stops_the_batch(env):
    happy_script(env)
    env.adapter.is_busy = True
    with pytest.raises(HarnessError, match="still running"):
        env.build().run(["S4"], "r1")
    assert "still running when the run ended" in env.logger.read_rows()[0]["notes"]
    assert "truth" not in [c[0] for c in env.injector.calls]


def test_ground_truth_failure_is_reported(env):
    happy_script(env)
    env.injector.truth_result = {"ok": False, "error_code": "GROUND_TRUTH_ALREADY_SET"}
    with pytest.raises(HarnessError, match="ground truth"):
        env.build().run(["S4"], "r1")


# ---------------------------------------------------------------- end to end with the REAL injector and logger
def test_end_to_end_with_the_real_chaos_injector(env, tmp_path):
    from chaos.injector import ChaosInjector

    class Docker:
        running = {s: True for s in ("banking-api", "postgres", "redis", "payment-worker")}

        def stop(self, n): self.running[n] = False
        def start(self, n): self.running[n] = True
        def status(self, n): return "running" if self.running[n] else "exited"

    docker = Docker()
    real = ChaosInjector(docker=docker, restricted_dir=tmp_path / "restricted",
                         state_provider=lambda n: {"status": "running", "health": "healthy"},
                         health_provider=lambda: {"all_healthy": all(docker.running.values())},
                         sleep=lambda s: None)
    env.injector = real
    happy_script(env)
    env.build().run(["S4"], "r1")
    row = env.logger.read_rows()[0]
    assert row["root_cause_actual"] == "WORKER_STOPPED"       # written by the injector, after the run
    assert docker.running["payment-worker"] is True           # and the system was reset


def test_recovery_time_is_the_monitors_close_time_not_when_the_harness_noticed(env):
    m = FakeMonitor
    env.script[4] = [lambda mon: m.alert(mon, "inc-1", "payment-worker")(mon)]

    def close_then_dawdle(mon):
        m.close(mon, "inc-1", "payment-worker")(mon)
        mon.world.t += 4.0                          # the harness only gets to look 4 s after the Monitor closed it
    env.script[8] = [close_then_dawdle]
    env.build().run(["S4"], "r1")
    row = env.logger.read_rows()[0]
    assert row["total_recovery_time"] == 25.0


# ---------------------------------------------------------------- background traffic
class FakeTraffic:
    def __init__(self, world, fail_start=False):
        self.events, self.world, self.fail_start = [], world, fail_start

    def start(self, run_id):
        if self.fail_start:
            raise RuntimeError("secret detail")
        self.events.append(("start", run_id))
        return {"run": run_id}

    def stop(self, state):
        self.events.append(("stop", state["run"]))


def test_traffic_runs_around_the_whole_run_and_stops_after_the_reset(env):
    happy_script(env)
    env.traffic = FakeTraffic(env.world)
    original = env.injector.reset

    def reset(run_id):
        env.traffic.events.append(("reset", run_id))
        return original(run_id)
    env.injector.reset = reset
    runner = env.build()
    runner.traffic = env.traffic
    runner.run(["S4"], "r1")
    assert env.traffic.events == [("start", "r1"), ("reset", "r1"), ("stop", "r1")]


def test_traffic_is_stopped_even_when_the_run_is_refused(env):
    env.health = {"all_healthy": True, "services": {}}
    env.script[2] = [lambda mon: mon.on_alert({"incident_id": "dirty", "service": "redis", "alert_type": "SERVICE_DOWN",
                                              "timestamp": "2026-12-19T10:00:00.000Z", "related_to_incident_id": None})]
    env.traffic = FakeTraffic(env.world)
    runner = env.build()
    runner.traffic = env.traffic
    with pytest.raises(HarnessError):
        runner.run(["S4"], "r1")
    assert env.traffic.events == [("start", "r1"), ("stop", "r1")]


def test_traffic_that_cannot_start_stops_the_run_before_anything_is_injected(env):
    runner = env.build()
    runner.traffic = FakeTraffic(env.world, fail_start=True)
    with pytest.raises(HarnessError) as exc:
        runner.run(["S4"], "r1")
    assert "secret" not in str(exc.value)
    assert env.logger.read_rows() == []
