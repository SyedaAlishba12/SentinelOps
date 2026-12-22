# Fault-to-Symptom Mapping: Banking Application Side

**Owner:** Member 2 (banking application, payment worker, fault hooks)
**Review with:** Member 3 (Chaos Injector, Monitor, Executor)

> **RESTRICTED TEST DOCUMENTATION.**
> This file links each injected failure to its expected symptom and root cause.
> It must never be indexed by `search_runbook`, `search_past_incidents`, or any other
> retrieval source, never be added to an agent prompt, and never be shown by the dashboard
> during an experiment. Keep it out of the `runbooks/` folder.

## 1. Purpose

For each of the nine scenarios this document records:

- how the failure is injected,
- what changes inside the banking application,
- the symptom the Monitor should see,
- the evidence a read-only diagnostic tool can find,
- the correct recovery and what the rule-based baseline does.

Scenarios 1 to 5 are injected by Member 3 from outside the application. For them this
document records only the effect on the banking application. Scenarios 6 to 9 use hooks
that Member 2 provides.

## 2. Summary

| # | Scenario | Set | Injected by | Expected symptom | Correct recovery | Baseline |
|---|---|---|---|---|---|---|
| 1 | API container stopped | Known | Member 3 | SERVICE_DOWN (banking-api) | restart_container | restart |
| 2 | PostgreSQL unavailable | Known | Member 3 | SERVICE_DOWN (postgres) | restart_container (approval needed) | restart |
| 3 | Redis unavailable | Known | Member 3 | SERVICE_DOWN (redis) | restart_container | restart |
| 4 | Payment worker stopped | Known | Member 3 | SERVICE_DOWN (payment-worker) | restart_container | restart |
| 5 | High CPU usage | Known | Member 3 | HIGH_CPU | restart_container | restart |
| 6 | Memory leak | Known | Member 2 hook | HIGH_MEMORY (banking-api) | restart_container, see open item 1 | restart |
| 7 | Bad deployment | Known | Member 3 (image 1.1.0) | ERROR_RATE_HIGH (banking-api) | rollback_deployment to 1.0.0 (approval needed) | rollback |
| 8 | Slow database query | Hold-out | Member 2 hook | HIGH_LATENCY (banking-api) | no allowed action clears it, see open item 2 | no rule, escalate |
| 9 | Wrong configuration | Hold-out | Member 3 via set_config | ERROR_RATE_HIGH (banking-api) | update_approved_config (approval needed) | no rule, escalate |

## 3. Scenario details

### 1. API container stopped
- **Effect:** `/health` and every endpoint refuse connections. New transfers cannot be submitted.
  The payment worker is independent and keeps processing transfers already queued.
- **Symptom:** SERVICE_DOWN on banking-api.
- **Evidence:** container status (stopped or exited), no response on port 8000.
- **Recovery:** restart_container on banking-api. The API starts cleanly with revision and
  settings unchanged.

### 2. PostgreSQL unavailable
- **Effect on the API:** `/health` still answers (it does not use the database).
  `/health/ready` returns 503 `{"status": "unavailable"}`. Login and all data endpoints fail
  with 500. The concurrency setting cannot be read, so the API uses a safe fallback limit of 20
  and retries every 5 seconds.
- **Effect on the worker:** it logs `Database unavailable, retrying in N seconds`, backs off
  from 1 to 30 seconds and keeps running. Pending transfers stay pending and nothing is lost.
- **Symptom:** SERVICE_DOWN on postgres. The API and worker symptoms are consequences, and
  attributing them to the dependency is the Monitor's job.
- **Evidence:** container status, `/health/ready` failing while `/health` passes, worker retry logs.
- **Recovery:** restart_container on postgres. The fixed policy requires approval.
  After recovery the worker resumes without duplicate or missing transfers.

### 3. Redis unavailable
- **Effect:** none on the banking application. The banking API and worker do not use Redis
  at present (see open item 3).
- **Symptom:** SERVICE_DOWN on redis (from Redis's own health check).
- **Recovery:** restart_container on redis.

### 4. Payment worker stopped
- **Effect:** the API still accepts transfers, but they stay `pending`. Balances do not change.
  `run_worker_health_check()` returns `healthy: False, status: "not_processing"`.
  The integrity check counts old pending transfers as `stuck_pending_count`.
- **Symptom:** SERVICE_DOWN on payment-worker.
- **Evidence:** container status, growing number of pending transfers, health-check transfer not processed.
- **Recovery:** restart_container on payment-worker. The backlog is processed once, with no duplicates.

### 5. High CPU usage
- **Injected by:** Member 3 (external stress). Member 2 provides no hook.
- **Effect:** slower responses are possible, depending on the stress level.
- **Symptom:** HIGH_CPU.
- **Recovery:** restart_container. A restart is not assumed to fix the problem, so health checks verify it.

### 6. Memory leak (hook `memory_leak`)
- **Injection:** `enable_hook("memory_leak", {"max_mb": 10 to 512, "step_mb": 1 to 50})`.
  Defaults are 200 MB maximum and 10 MB per second. Switched off with `disable_hook` or `reset_all_hooks`.
- **Effect:** the API process gains `step_mb` of memory every second until `max_mb`, then stops growing.
  Switching the hook off frees all of it within about 2 seconds. Banking data is never touched.
- **Symptom:** HIGH_MEMORY on banking-api (from container memory metrics).
- **Evidence:** a rising memory metric. There is no log line about the leak.
- **Recovery:** restart_container frees the memory immediately. The hook state is stored in the
  database, so the leak starts again after a restart unless the hook is switched off.
  This is open item 1.
- **Safety:** hard caps of 512 MB in code, and hooks only run when `FAULT_HOOKS_ENABLED=true`.

### 7. Bad deployment (image revision 1.1.0)
- **Injection:** Member 3 deploys the banking-api image built with `APP_REVISION=1.1.0`.
  The known-good image is 1.0.0. The defect works only with `FAULT_HOOKS_ENABLED=true`.
- **Effect:** every logged-in request (`/accounts`, `/transactions`, `/transfers`, `/me`) returns 500.
  Login, `/health` and `/health/ready` still work, so a health check alone does not show the problem.
- **Symptom:** ERROR_RATE_HIGH on banking-api, with `recent_deployment = true` set by the Monitor.
- **Evidence:** a rising 5xx rate, a log traceback ending in `KeyError: 'tenant_id'` inside
  `get_current_user`, and a startup log line with the new revision. `/health` also shows the revision.
- **Recovery:** rollback_deployment on banking-api to 1.0.0 (approval needed). A restart does not help.
- **Baseline:** ERROR_RATE_HIGH with a recent deployment gives rollback, so the baseline succeeds here.

### 8. Slow database query (hook `slow_query`, hold-out)
- **Injection:** `enable_hook("slow_query", {"query": "transaction_history" | "account_lookup" | "readiness_check",
  "delay_ms": 100 to 10000})`. Defaults are transaction_history and 2000 ms.
- **Effect:** only the chosen query waits the extra time. Other endpoints stay fast.
  PostgreSQL itself is healthy, with normal CPU and memory.
- **Symptom:** HIGH_LATENCY on banking-api.
- **Evidence:** log lines `Slow query: <name> took N.NNs`, high latency on one endpoint only,
  healthy database and services.
- **Recovery:** none of the three allowed actions clears the condition, because it is stored
  in the database and a restart does not remove it. See open item 2.
- **Baseline:** no rule for HIGH_LATENCY, so no automated recovery and the incident is escalated.

### 9. Wrong configuration (hold-out)
- **Injection:** `set_config("request_concurrency_limit", 1, source="operator")`.
  Member 3 must use the neutral source label `operator`.
- **Effect:** the API serves one request at a time. Other simultaneous requests get
  503 `Server busy`. With little traffic there is no visible effect.
- **Symptom:** ERROR_RATE_HIGH on banking-api, with `recent_deployment = false`
  (the image must not have changed in the last 10 minutes).
  HEALTH_CHECK_FAILING can also appear because `/health` is subject to the same limit.
- **Evidence:** a rising 503 rate, log lines `Request rejected: server busy (in_flight=1, limit=1)`
  (at most one per second), and a configuration history showing a recent change.
- **Recovery:** update_approved_config on banking-api, which calls
  `restore_config_version("request_concurrency_limit", <earlier version>)` after approval.
  The Diagnoser must choose the version itself. `validate_config_change` only answers `{"ok": True}`
  and never says which version is correct.
- **Baseline:** no rule for ERROR_RATE_HIGH without a recent deployment, so no automated recovery
  and the incident is escalated.

## 4. Traffic requirements

Scenarios 7, 8 and 9 only show symptoms while requests are arriving:

- The traffic generator must **log in** and call authenticated endpoints (`/accounts`, `/transactions`),
  or scenario 7 produces no errors.
- Scenario 9 needs concurrent requests (about 10 clients). One client at a time never exceeds a limit of 1.
- Scenario 8 only slows the endpoint named in the hook, so the traffic must include that endpoint.
- `scripts/demo_load.py` only calls `/health` and is a demo tool, not the experiment generator.

## 5. Preparing and resetting a run

1. Start from a fresh banking database seeded with `python -m banking.seed`.
2. Take `take_integrity_snapshot()` while no transfers are being processed.
3. Inject the failure and run the experiment.
4. Clean up: `reset_all_hooks()`. For scenario 9 the configuration history keeps every change
   (history is never overwritten), see open item 4.
5. Run `check_banking_integrity(snapshot)` when the worker is idle. It must pass: no negative
   balances, consistent transfer statuses and balances that match the snapshot.

## 6. Open items for team decision

1. **Memory leak and restarts (scenario 6).** The leak resumes after a restart while the hook is on.
   Options: (a) keep this, since a restart only helps briefly and verification must look long
   enough to see the rebuild; (b) let the Chaos Injector switch the hook off when the container is
   restarted; (c) use a slower step so memory takes longer to rebuild. Member 3 to choose.
2. **Slow query recovery (scenario 8).** No allowed recovery action removes it. Is the expected
   outcome a correct diagnosis (slow database query) followed by escalation? The evaluation must
   score it that way.
3. **Redis (scenario 3).** The banking application does not use Redis, so there is no application
   effect. Decide whether that is acceptable or whether the application should use Redis
   (for example for rate limiting).
4. **Configuration history across runs (scenario 9).** History accumulates over repeated runs and
   later diagnoses would see earlier runs' changes. Proposal: recreate the banking database between
   runs so every run starts from version 1.
5. **Traffic generator ownership.** Member 3 to confirm that the generator logs in and calls authenticated
   endpoints with the concurrency in section 4.
6. **Container memory limit.** It must be above the leak maximum (200 MB by default), and the
   HIGH_MEMORY threshold must be below it.
