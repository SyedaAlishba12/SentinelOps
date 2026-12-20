import json
import time

import pytest

from banking.fault_hooks import memory_leak, slow_query, state
from banking.fault_hooks.controller import (
    disable_hook,
    enable_hook,
    get_hook_status,
    reset_all_hooks,
)
from banking.fault_hooks.memory_leak import MB, MemoryLeaker
from banking.models import Account, FaultHookEvent, FaultHookState, Transaction, User
from banking.services import query_timing
from banking.services.config import inspect_configuration

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from banking.database import Base


@pytest.fixture
def hooks_on(monkeypatch, session_factory):
    monkeypatch.setenv("FAULT_HOOKS_ENABLED", "true")
    state.configure_session_factory(session_factory)
    yield session_factory
    state.configure_session_factory(None)


def events(session_factory):
    with session_factory() as db:
        return [(e.hook, e.action) for e in db.query(FaultHookEvent).order_by(FaultHookEvent.at)]


# ---------- the switches ----------

def test_hooks_refuse_to_work_outside_the_test_environment(monkeypatch, session_factory):
    monkeypatch.delenv("FAULT_HOOKS_ENABLED", raising=False)
    r = enable_hook("memory_leak", session_factory=session_factory)
    assert r["ok"] is False and r["error_code"] == "HOOKS_DISABLED"
    assert reset_all_hooks(session_factory)["error_code"] == "HOOKS_DISABLED"
    with session_factory() as db:
        assert db.query(FaultHookState).count() == 0


def test_stored_state_is_ignored_outside_the_test_environment(monkeypatch, session_factory):
    with session_factory() as db:
        db.add(FaultHookState(hook="slow_query", enabled=True, params={"query": "account_lookup", "delay_ms": 500}))
        db.commit()
    monkeypatch.delenv("FAULT_HOOKS_ENABLED", raising=False)
    state.configure_session_factory(session_factory)
    try:
        assert state.get_effective_state("slow_query") is None
    finally:
        state.configure_session_factory(None)


def test_enable_fills_defaults_and_records_an_event(hooks_on):
    r = enable_hook("memory_leak")
    assert r == {"ok": True, "hook": "memory_leak", "enabled": True, "params": {"max_mb": 200, "step_mb": 10}}
    assert state.get_effective_state("memory_leak") == {"max_mb": 200, "step_mb": 10}
    assert events(hooks_on) == [("memory_leak", "enabled")]


def test_unknown_hook(hooks_on):
    assert enable_hook("nope")["error_code"] == "UNKNOWN_HOOK"
    assert disable_hook("nope")["error_code"] == "UNKNOWN_HOOK"


@pytest.mark.parametrize(
    "hook, params",
    [
        ("memory_leak", {"max_mb": 513}),
        ("memory_leak", {"max_mb": 9}),
        ("memory_leak", {"step_mb": 0}),
        ("memory_leak", {"step_mb": 51}),
        ("memory_leak", {"max_mb": True}),
        ("memory_leak", {"max_mb": "100"}),
        ("memory_leak", {"extra": 1}),
        ("slow_query", {"delay_ms": 10_001}),
        ("slow_query", {"delay_ms": 50}),
        ("slow_query", {"query": "drop_everything"}),
    ],
)
def test_invalid_parameters_are_rejected(hooks_on, hook, params):
    r = enable_hook(hook, params)
    assert r["ok"] is False and r["error_code"] == "INVALID_PARAMS"
    assert state.get_effective_state(hook) is None


def test_disable_switches_the_hook_off(hooks_on):
    enable_hook("slow_query")
    assert state.get_effective_state("slow_query") is not None
    assert disable_hook("slow_query") == {"ok": True, "hook": "slow_query", "enabled": False}
    assert state.get_effective_state("slow_query") is None
    assert events(hooks_on) == [("slow_query", "enabled"), ("slow_query", "disabled")]


def test_reset_all_switches_everything_off(hooks_on):
    enable_hook("memory_leak")
    enable_hook("slow_query")
    assert reset_all_hooks()["ok"]
    status = get_hook_status()["hooks"]
    assert status == {"memory_leak": {"enabled": False, "params": {}}, "slow_query": {"enabled": False, "params": {}}}


def test_unreadable_state_means_no_effect(monkeypatch, hooks_on):
    state.configure_session_factory(lambda: (_ for _ in ()).throw(RuntimeError("database down")))
    monkeypatch.setenv("FAULT_HOOKS_ENABLED", "true")
    assert state.get_effective_state("memory_leak") is None


# ---------- memory leak ----------

def test_leak_grows_step_by_step_and_stops_at_the_maximum(hooks_on):
    enable_hook("memory_leak", {"max_mb": 10, "step_mb": 4})
    leaker = MemoryLeaker()
    sizes = []
    for _ in range(5):
        leaker.tick()
        sizes.append(leaker.allocated_mb)
    assert sizes == [4, 8, 10, 10, 10]
    assert sum(len(b) for b in leaker._blocks) == 10 * MB
    assert events(hooks_on).count(("memory_leak", "limit_reached")) == 1  # recorded once
    leaker.stop()


def test_off_switch_gives_the_memory_back(hooks_on):
    enable_hook("memory_leak", {"max_mb": 10, "step_mb": 5})
    leaker = MemoryLeaker()
    leaker.tick()
    leaker.tick()
    assert leaker.allocated_mb == 10
    disable_hook("memory_leak")
    leaker.tick()
    assert leaker.allocated_mb == 0 and leaker._blocks == []
    leaker.stop()


def test_hard_cap_holds_even_if_stored_settings_are_too_big(hooks_on, monkeypatch):
    monkeypatch.setattr(memory_leak, "HARD_MAX_MB", 3)
    with hooks_on() as db:  # bypass validation on purpose
        db.add(FaultHookState(hook="memory_leak", enabled=True, params={"max_mb": 100000, "step_mb": 50}))
        db.commit()
    leaker = MemoryLeaker()
    for _ in range(4):
        leaker.tick()
    assert leaker.allocated_mb == 3
    leaker.stop()


def test_leak_does_nothing_when_the_hook_was_never_enabled(hooks_on):
    leaker = MemoryLeaker()
    leaker.tick()
    assert leaker.allocated_mb == 0


@pytest.fixture
def file_database(tmp_path):
    """A real database file, so the leak thread and the test use separate connections."""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'hooks.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


def test_background_thread_leaks_and_releases(file_database, monkeypatch):
    monkeypatch.setenv("FAULT_HOOKS_ENABLED", "true")
    monkeypatch.setattr(state, "STATE_TTL", 0.0)
    state.configure_session_factory(file_database)
    leaker = MemoryLeaker(interval=0.01)
    leaker.start()

    def wait_for(condition):
        end = time.time() + 10
        while time.time() < end:
            if condition():
                return True
            time.sleep(0.02)
        return False

    try:
        enable_hook("memory_leak", {"max_mb": 10, "step_mb": 5})
        assert wait_for(lambda: leaker.allocated_mb == 10)
        disable_hook("memory_leak")
        assert wait_for(lambda: leaker.allocated_mb == 0)
    finally:
        leaker.stop()
        state.configure_session_factory(None)


def test_a_broken_database_does_not_stop_the_leak_thread(monkeypatch):
    monkeypatch.setenv("FAULT_HOOKS_ENABLED", "true")
    state.configure_session_factory(lambda: (_ for _ in ()).throw(RuntimeError("database down")))
    try:
        leaker = MemoryLeaker(interval=0.01)
        leaker.start()
        time.sleep(0.1)
        assert leaker._thread.is_alive()
        leaker.stop()
    finally:
        state.configure_session_factory(None)


# ---------- slow query ----------

@pytest.fixture
def sleeps(monkeypatch):
    calls = []
    monkeypatch.setattr(slow_query.time, "sleep", lambda seconds: calls.append(seconds))
    return calls


def test_delay_applies_only_to_the_chosen_query(hooks_on, sleeps):
    enable_hook("slow_query", {"query": "account_lookup", "delay_ms": 1500})
    slow_query.apply_query_delay("transaction_history")
    assert sleeps == []
    slow_query.apply_query_delay("account_lookup")
    assert sleeps == [1.5]


def test_no_delay_when_hook_is_off(hooks_on, sleeps):
    slow_query.apply_query_delay("account_lookup")
    enable_hook("slow_query")
    disable_hook("slow_query")
    slow_query.apply_query_delay("transaction_history")
    assert sleeps == []


def test_delay_has_a_hard_cap(hooks_on, sleeps, monkeypatch):
    monkeypatch.setattr(slow_query, "HARD_MAX_DELAY_MS", 2000)
    with hooks_on() as db:  # bypass validation on purpose
        db.add(FaultHookState(hook="slow_query", enabled=True, params={"query": "readiness_check", "delay_ms": 999999}))
        db.commit()
    slow_query.apply_query_delay("readiness_check")
    assert sleeps == [2.0]


def test_slow_queries_are_logged_like_any_application_would(caplog, monkeypatch):
    monkeypatch.setattr(query_timing, "SLOW_QUERY_SECONDS", 0.0)
    with caplog.at_level("WARNING", logger="banking-api"):
        with query_timing.query_scope("transaction_history"):
            pass
    assert any("Slow query: transaction_history" in r.message for r in caplog.records)


def test_fast_queries_are_not_logged(caplog):
    with caplog.at_level("WARNING", logger="banking-api"):
        with query_timing.query_scope("transaction_history"):
            pass
    assert caplog.records == []


# ---------- inside the running API ----------

def test_readiness_check_works_normally(api):
    r = api.get("/health/ready")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_readiness_check_is_slowed_by_the_hook(api, hooks_on, sleeps):
    enable_hook("slow_query", {"query": "readiness_check", "delay_ms": 2000})
    assert api.get("/health/ready").status_code == 200
    assert sleeps == [2.0]


def test_history_and_accounts_are_slowed_only_when_chosen(api, hooks_on, sleeps, headers_for):
    h = headers_for("ali")
    enable_hook("slow_query", {"query": "transaction_history", "delay_ms": 700})
    api.get("/accounts", headers=h)
    assert sleeps == []
    assert api.get("/transactions", headers=h).status_code == 200
    assert sleeps == [0.7]
    enable_hook("slow_query", {"query": "account_lookup", "delay_ms": 300})
    assert api.get("/accounts", headers=h).status_code == 200
    assert sleeps == [0.7, 0.3]


def test_normal_requests_are_untouched_outside_the_test_environment(api, monkeypatch, sleeps, headers_for):
    monkeypatch.delenv("FAULT_HOOKS_ENABLED", raising=False)
    api.get("/transactions", headers=headers_for("ali"))
    api.get("/health/ready")
    assert sleeps == []


# ---------- separation and safety ----------

def test_hooks_leave_no_trace_in_configuration_history(hooks_on):
    enable_hook("memory_leak")
    enable_hook("slow_query")
    text = json.dumps(inspect_configuration(session_factory=hooks_on)).lower()
    for word in ("leak", "slow", "hook", "fault", "inject"):
        assert word not in text


def test_hooks_never_touch_banking_data(hooks_on):
    def counts():
        with hooks_on() as db:
            return [db.query(m).count() for m in (User, Account, Transaction)] + [
                str(sorted(str(a.balance) for a in db.query(Account)))
            ]

    before = counts()
    enable_hook("memory_leak", {"max_mb": 10, "step_mb": 5})
    enable_hook("slow_query")
    leaker = MemoryLeaker()
    for _ in range(3):
        leaker.tick()
    reset_all_hooks()
    leaker.tick()
    assert counts() == before
    leaker.stop()