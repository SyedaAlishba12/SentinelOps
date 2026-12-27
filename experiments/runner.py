"""Experiment run loop (Member 3): one run = inject -> watch -> reset -> write rows -> ground truth.

The same loop is used for Manual, Baseline and SentinelOps; only the `adapter` differs. What is
measured is measured the same way for all three:
  * detection        the Monitor's alert (detection_timestamp = the alert's own timestamp)
  * recovery         the MONITOR closes the incident (symptom gone for 3 clean polls) AND a
                     deterministic health check of that service passes at that moment. An approach
                     saying "fixed" does not count - only the check does.
  * action_executed  the Executor's audit file (the Executor is the only thing that changes the system)
  * approval wait    the approval records' requested_at / decided_at, summed per incident
Ground truth (root_cause_actual) is written by the Chaos Injector only AFTER reset, so it can never
reach an agent during the run, and the run's scenario names are never shown to the adapter.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from chaos.scenarios import SCENARIOS
from experiments import audit_reader
from experiments.timeline import Approval, Facts, RunInfo, build_row, build_undetected_row

FACT_FIELDS = {"diagnosis_completed_timestamp", "root_cause_predicted", "action_proposed",
               "escalation_timestamp", "escalated", "retry_count", "tool_call_count"}


class HarnessError(Exception):
    """Something that makes further runs unsafe or meaningless; the batch must stop."""


@dataclass
class RunSettings:
    poll_interval: float = 5.0         # seconds between Monitor polls
    warmup_polls: int = 2              # clean polls before injecting (comparable starting state)
    run_timeout: float = 600.0         # seconds after injection (Manual runs use a longer one)
    settle_grace: float = 30.0         # quiet time after the last new incident before a run may end
    post_finish_wait: float = 60.0     # how long to wait for the Monitor to close an incident the approach finished
    busy_wait: float = 30.0            # how long to wait for an approach still running after the run
    expected_min_incidents: int = 1    # a combined run waits for at least this many incidents
    fingerprint: str | None = None     # frozen-configuration id, written into every row's notes


@dataclass
class _State:
    incidents: dict = field(default_factory=dict)          # incident_id -> Facts
    updates: dict = field(default_factory=dict)            # incident_id -> attached symptom count
    armed: bool = False                                    # False during warm-up
    pre_injection: list = field(default_factory=list)
    finished_at: dict = field(default_factory=dict)        # incident_id -> monotonic time the approach finished
    closed_seen: int = 0
    last_new: float = 0.0
    adapter_errors: list = field(default_factory=list)
    unverified: dict = field(default_factory=dict)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class ExperimentRunner:
    def __init__(self, injector, monitor_factory, adapter, logger, health_provider,
                 approver_factory=None, settings: RunSettings | None = None,
                 audit_path=audit_reader.DEFAULT_AUDIT_PATH, preflight_checks=(), traffic=None,
                 now: Callable[[], datetime] = _utc_now, sleep: Callable[[float], None] = time.sleep,
                 monotonic: Callable[[], float] = time.monotonic):
        self.injector, self.monitor_factory, self.adapter, self.logger = injector, monitor_factory, adapter, logger
        self.health_provider, self.approver_factory = health_provider, approver_factory
        self.settings = settings or RunSettings()
        self.audit_path, self.preflight_checks = audit_path, list(preflight_checks)
        self.traffic = traffic            # optional: start(run_id) -> state, stop(state); same for every run
        self._now, self._sleep, self._mono = now, sleep, monotonic

    # ------------------------------------------------------------ public
    def run(self, scenario_ids, run_id: str | None = None) -> dict:
        ids = [scenario_ids] if isinstance(scenario_ids, str) else list(scenario_ids)
        unknown = [i for i in ids if i not in SCENARIOS]
        if not ids or unknown:
            raise HarnessError(f"Unknown or missing scenario id(s): {unknown or ids}")
        run_id = run_id or f"run-{self._now().strftime('%Y%m%d-%H%M%S')}"
        self._preflight()
        traffic_state = self._start_traffic(run_id)
        try:
            return self._run(ids, run_id)
        finally:
            self._stop_traffic(traffic_state)        # after the reset: traffic keeps flowing until the system is healthy

    def _start_traffic(self, run_id: str):
        if not self.traffic:
            return None
        try:
            return self.traffic.start(run_id)
        except Exception as exc:
            raise HarnessError(f"The background traffic could not be started ({type(exc).__name__}).") from None

    def _stop_traffic(self, state) -> None:
        if self.traffic and state is not None:
            try:
                self.traffic.stop(state)
            except Exception:
                pass

    def _run(self, ids: list, run_id: str) -> dict:
        state = _State()

        begin_run = getattr(self.adapter, "begin_run", None)
        if begin_run:
            begin_run()

        approver = self.approver_factory(lambda incident_id: incident_id in state.incidents) \
            if self.approver_factory else None
        monitor = self.monitor_factory(lambda a: self._on_alert(state, a), lambda a: self._on_update(state, a), run_id)
        self._warm_up(monitor, state)

        injected = self.injector.inject(ids, run_id)
        if not injected.get("ok"):
            raise HarnessError(f"Injection refused ({injected.get('error_code')}); nothing was changed.")
        injection_ts = injected["injection_timestamp"]
        state.armed, state.last_new = True, self._mono()
        if approver:
            approver.start()

        timed_out = False
        try:
            timed_out = self._watch(monitor, state)
        finally:
            ended_at = _iso(self._now())
            if approver:
                approver.stop()
            self.adapter.shutdown()
            reset = self.injector.reset(run_id)

        busy = self._still_busy()
        facts = self._collect(state, approver)
        info = RunInfo(run_id, ids, self.adapter.approach, injection_ts, ended_at)
        extra = [f"cfg={self.settings.fingerprint}"] if self.settings.fingerprint else []
        if timed_out:
            extra.append(f"run stopped at the {self.settings.run_timeout:.0f}s limit")
        rows = self._rows(info, facts, ids, extra, reset, busy)
        for row in rows:
            self.logger.append_row(row)

        problems = []
        if not (reset.get("ok") and reset.get("reset")):
            problems.append(f"reset failed ({reset.get('error_code')}); reset the system before running again")
        if busy:
            problems.append("the approach is still running after the run ended; restart the harness")
        truth = {"ok": False, "error_code": "RESET_FAILED"}
        if not problems:
            truth = self.injector.record_ground_truth(run_id, self.logger)
            if not truth.get("ok"):
                problems.append(f"ground truth was not written ({truth.get('error_code')})")
        if problems:
            raise HarnessError("; ".join(problems))
        return {"run_id": run_id, "rows": len(rows), "incidents": list(state.incidents),
                "timed_out": timed_out, "seconds_to_healthy": reset.get("seconds_to_healthy"),
                "ground_truth": truth}

    # ------------------------------------------------------------ before
    def _preflight(self) -> None:
        if self.injector.status().get("active"):
            raise HarnessError("A failure is still injected; reset it first (python -m chaos reset).")
        for attempt in range(6):
            health = self.health_provider()

            if health.get("all_healthy"):
                break

            if attempt < 5:
                self._sleep(5.0)
        else:
            import json
            details = json.dumps(health, indent=2, default=str)
            raise HarnessError(
                "The system is not healthy after 6 preflight attempts.\n"
                + details
            )
        for check in self.preflight_checks:
            problem = check()
            if problem:
                raise HarnessError(problem)

    def _warm_up(self, monitor, state: _State) -> None:
        for _ in range(self.settings.warmup_polls):
            monitor.poll_once(self._now())
            self._sleep(self.settings.poll_interval)
        if state.pre_injection:
            raise HarnessError("The Monitor raised an alert before injection; the starting state is not clean.")

    # ------------------------------------------------------------ callbacks from the Monitor
    def _on_alert(self, state: _State, alert: dict) -> None:
        incident_id = alert.get("incident_id")
        if not state.armed:
            state.pre_injection.append(incident_id)
            return
        if not incident_id or incident_id in state.incidents:
            return
        state.incidents[incident_id] = Facts(incident_id=incident_id, target=alert.get("service"),
                                             alert_type=alert.get("alert_type"),
                                             detection_timestamp=alert.get("timestamp"))
        state.last_new = self._mono()
        try:
            self.adapter.start_incident(alert)
        except Exception as exc:                        # one broken approach must not stop the measurement
            state.adapter_errors.append(f"{incident_id[:8]}: could not start the approach ({type(exc).__name__})")

    def _on_update(self, state: _State, alert: dict) -> None:
        incident_id = alert.get("related_to_incident_id") or alert.get("incident_id")
        if state.armed and incident_id in state.incidents:
            state.updates[incident_id] = state.updates.get(incident_id, 0) + 1
            try:
                self.adapter.note_update(alert)
            except Exception as exc:
                state.adapter_errors.append(f"update not delivered ({type(exc).__name__})")

    # ------------------------------------------------------------ the loop
    def _watch(self, monitor, state: _State) -> bool:
        """Returns True if the run ended because of the time limit."""
        deadline = self._mono() + self.settings.run_timeout
        while True:
            monitor.poll_once(self._now())
            self._absorb_closures(monitor, state)
            if self._settled(state):
                return False
            if self._mono() >= deadline:
                return True
            self._sleep(self.settings.poll_interval)

    def _absorb_closures(self, monitor, state: _State) -> None:
        closed = monitor.manager.closed
        for entry in closed[state.closed_seen:]:
            facts = state.incidents.get(entry.get("incident_id"))
            if not facts:
                continue
            if self._service_is_healthy(entry.get("service")):
                facts.recovery_confirmed_timestamp = entry["closed_at"]
            else:
                state.unverified[entry["incident_id"]] = True
                facts.notes.append("the Monitor closed the incident but a health check still failed")
        state.closed_seen = len(closed)

    def _service_is_healthy(self, service: str | None) -> bool:
        health = self.health_provider()
        services = health.get("services") or {}
        if service in services:
            return bool(services[service].get("healthy"))
        return bool(health.get("all_healthy"))

    def _settled(self, state: _State) -> bool:
        if len(state.incidents) < self.settings.expected_min_incidents:
            return False
        if self._mono() - state.last_new < self.settings.settle_grace:
            return False
        for incident_id, facts in state.incidents.items():
            status = self.adapter.status(incident_id)
            if status == "running":
                return False
            if status in ("escalated", "failed") or facts.recovery_confirmed_timestamp:
                continue
            first = state.finished_at.setdefault(incident_id, self._mono())     # finished, but not yet closed
            if self._mono() - first < self.settings.post_finish_wait:
                return False
        return True

    # ------------------------------------------------------------ after
    def _still_busy(self) -> bool:
        waited = 0.0
        while self.adapter.busy() and waited < self.settings.busy_wait:
            self._sleep(1.0)
            waited += 1.0
        return bool(self.adapter.busy())

    def _collect(self, state: _State, approver) -> list[Facts]:
        out = []
        for incident_id, facts in state.incidents.items():
            try:
                partial = self.adapter.collect(incident_id) or {}
            except Exception as exc:
                partial = {}
                facts.notes.append(f"the approach's records could not be read ({type(exc).__name__})")
            for name in FACT_FIELDS & set(partial):
                setattr(facts, name, partial[name])
            facts.approvals = [a if isinstance(a, Approval) else Approval(**a) for a in partial.get("approvals", [])]
            facts.notes.extend(partial.get("notes", []))
            action, audit_notes = audit_reader.summarise(incident_id, facts.target, self.audit_path)
            facts.action_executed = action
            facts.notes.extend(audit_notes)
            if action is None and facts.recovery_confirmed_timestamp:
                facts.notes.append("recovered without any executed action")
            if state.updates.get(incident_id):
                facts.notes.append(f"{state.updates[incident_id]} dependent symptom(s) attached")
            if approver and any(d["incident_id"] == incident_id for d in approver.decisions):
                facts.notes.append(f"approved by the scripted approver after {approver.delay:g}s")
            out.append(facts)
        if state.adapter_errors and out:
            out[0].notes.extend(state.adapter_errors)
        return out

    def _rows(self, info: RunInfo, facts: list[Facts], ids: list[str], extra: list[str], reset: dict,
              busy: bool) -> list[dict]:
        run_notes = list(extra)
        if not (reset.get("ok") and reset.get("reset")):
            run_notes.append("reset failed after this run")
        if busy:
            run_notes.append("the approach was still running when the run ended")
        rows = [build_row(info, f, run_notes) for f in facts]
        seen_targets = {f.target for f in facts}
        for scenario_id in ids:                                   # an undetected failure is data too
            target = SCENARIOS[scenario_id].target
            if target not in seen_targets:
                rows.append(build_undetected_row(info, target, "; ".join(["no incident was detected", *run_notes])))
                seen_targets.add(target)
        return rows
