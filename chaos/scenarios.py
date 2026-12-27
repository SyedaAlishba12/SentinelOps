"""Failure scenario catalogue (Member 3). RESTRICTED: this file holds GROUND TRUTH.

Scenario names, descriptions and expected root causes live ONLY here and in the restricted
experiment record (data/restricted/). Nothing in agents/, llm/, orchestrator/,
approval_service/, sentinel_database/, executor/ or monitor/ may import this module -
tests/test_chaos_boundaries.py enforces that. Never write these values into container logs,
metrics, alerts, diagnostic output or prompts.

`expected_symptom` is test documentation only. The Monitor never reads it.
`target` is the service the Monitor's alert will name (the CSV 'target' column).
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Scenario:
    scenario_id: str
    title: str
    description: str
    expected_symptom: str          # test documentation only
    expected_root_cause: str       # a RootCause enum value
    scenario_set: str              # "known" (has a runbook) | "holdout"
    target: str                    # affected service (ServiceName value)
    method: str                    # how the Injector creates the failure
    params: dict = field(default_factory=dict, compare=False)   # method settings (never shown to agents)


SCENARIOS: dict[str, Scenario] = {s.scenario_id: s for s in (
    Scenario("S1", "API container stopped", "The banking API container is stopped.",
             "SERVICE_DOWN", "API_STOPPED", "known", "banking-api", "stop_container"),
    Scenario("S2", "PostgreSQL unavailable", "The PostgreSQL container is stopped (data volume untouched).",
             "SERVICE_DOWN", "DATABASE_UNAVAILABLE", "known", "postgres", "stop_container"),
    Scenario("S3", "Redis unavailable", "The Redis container is stopped.",
             "SERVICE_DOWN", "REDIS_UNAVAILABLE", "known", "redis", "stop_container"),
    Scenario("S4", "Payment worker stopped", "The payment worker container is stopped.",
             "SERVICE_DOWN", "WORKER_STOPPED", "known", "payment-worker", "stop_container"),
    Scenario("S5", "High CPU usage", "CPU load is applied to the banking API container.",
             "HIGH_CPU", "HIGH_CPU", "known", "banking-api", "cpu_stress",
             params={"threads": 6, "path": "/health", "seconds": 900}),
    Scenario("S6", "Memory leak", "Member 2's memory-leak hook is switched on in the API.",
             "HIGH_MEMORY", "MEMORY_LEAK", "known", "banking-api", "memory_leak_hook",
             params={"hook": "memory_leak", "params": {"max_mb": 380, "step_mb": 20}}),    # calibrate: see docs
    Scenario("S7", "Bad deployment", "The API is redeployed from the faulty image version.",
             "ERROR_RATE_HIGH", "BAD_DEPLOYMENT", "known", "banking-api", "bad_deployment",
             params={"tag": "1.1.0"}),
    Scenario("S8", "Slow database query", "Member 2's slow-query hook delays a selected query.",
             "HIGH_LATENCY", "SLOW_DATABASE_QUERY", "holdout", "banking-api", "slow_query_hook",
             params={"hook": "slow_query", "params": {"query": "transaction_history", "delay_ms": 2500}}),
    Scenario("S9", "Wrong configuration",
             "An incorrect but validly formatted setting is written; image unchanged for 10+ minutes.",
             "ERROR_RATE_HIGH or HIGH_LATENCY", "WRONG_CONFIGURATION", "holdout", "banking-api",
             "wrong_config_hook",
             params={"key": "request_concurrency_limit", "value": 1}),     # Member 2's documented fault
)}
