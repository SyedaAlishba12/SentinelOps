# Member 2 and Member 3: fault injection integration notes

This replaces the earlier request list. It records how Member 3's Chaos Injector uses what Member 2
built on `develop` (checked against the code, not assumed), and the decisions Member 3 made on the
open items in `docs/restricted/fault_to_symptom_mapping.md`. RESTRICTED: keep it out of anything
an agent can read (no `runbooks/`, no retrieval index, no prompts).

## How each scenario is created

| # | Scenario | Member 3's method | Member 2 code used |
|---|---|---|---|
| 1-4 | Container stopped | `docker stop` / `docker start` of one container | none |
| 5 | High CPU | separate load process hitting `/health` from outside | none |
| 6 | Memory leak | `enable_hook("memory_leak", {"max_mb": 380, "step_mb": 20})`, off with `disable_hook` | `banking.fault_hooks.controller` |
| 7 | Bad deployment | redeploy the API from image `1.1.0` (built with `APP_REVISION=1.1.0`), reset redeploys `1.0.0` | `banking/version.py`, `banking/fault_hooks/bad_release.py` |
| 8 | Slow query (hold-out) | `enable_hook("slow_query", {"query": "transaction_history", "delay_ms": 2500})` | `banking.fault_hooks.controller` |
| 9 | Wrong configuration (hold-out) | `set_config("request_concurrency_limit", 1, "operator")`, reset restores the earlier version | `banking.services.config` |

Switching hooks never recreates a container, so the image does not change and the Monitor reports
`recent_deployment = false` for S6, S8 and S9. Parameters are checked against her validators.

## What the compose file now does
* `FAULT_HOOKS_ENABLED: "true"` for `banking-api` (test environment only). All hooks stay off until the injector turns one on.
* The image takes `APP_REVISION` as a build argument (`API_IMAGE_TAG`), so `1.0.0` is the known-good build and
  `1.1.0` (`infrastructure/build_release_1_1_0.ps1`) is the defective one. `RELEASE_PROFILE` and `FAULT_HOOKS` no longer exist.
* The host-side injector imports her modules directly and needs `DATABASE_URL` (derived from `.env`, port `POSTGRES_HOST_PORT`).

## Traffic (her section 4 and open item 5)
Member 3 provides it. `python -m experiments.traffic` logs in as the fake demo user (`API_PROBE_USER`,
`API_PROBE_PASSWORD`, default `ali` / `demo1234` from `banking.seed`) with `TRAFFIC_CLIENTS` (default 10) concurrent
clients, calling `/accounts` and `/transactions` about once a second each. The harness runs it for every run, for every
approach, from before the warm-up until the system is healthy again.

The Monitor's API health check does the same as a customer (login, `/accounts`, `/transactions`) when the demo user
is configured, because `/health` stays green for S7, S8 and S9. Without it a restart would look like a successful
fix for the bad release. Latency is the slowest of the three requests, the status is the worst one.

## Decisions on her open items
1. **Memory leak and restart (S6): kept as is.** The leak starts again after a restart while the hook is on, so a restart frees
   memory only briefly. With a step of 20 MB per second the memory refills in about 20 s, so verification can pass first and
   the run ends before a second incident opens (60 s cooldown). The team should confirm that this is an acceptable "recovered" outcome.
2. **Slow query (S8): expected outcome is a correct diagnosis followed by escalation.** No allowed action clears it.
   Score it by `root_cause_predicted` and `escalated`, not by recovery.
3. **Redis (S3): accepted.** The application has no Redis effect; the Monitor still sees the container stop.
4. **Configuration history (S9): accepted, not reset.** History is append-only and the harness never deletes data.
   Each run adds two versions (the fault and the restore) and the correct target version is always the one before the change.
5. **Traffic generator:** Member 3, as above.
6. **Container memory:** the API limit is 512 MB. HIGH_MEMORY alerts at 85 % (435 MB). The leak maximum is 380 MB on top of the
   normal footprint (measure it during calibration; raise `max_mb` or the Monitor threshold if the alert never fires, never go near 512).

## Still to check on a real run (calibration)
* the API's normal memory and CPU with the background traffic (the CPU alert threshold is 80 %);
* that 10 clients really exceed a limit of 1 often enough for an error rate of at least 20 %;
* that a delay of 2500 ms on `transaction_history` pushes the probe latency over 1000 ms.
