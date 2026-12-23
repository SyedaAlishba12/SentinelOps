
"""Step 9: S5-S9 injection, combined runs, undo/rollback - all with fakes (no Docker needed)."""
import json
import os
import sys
import threading
import time
import types
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from chaos import injector as inj
from chaos import load as loadmod
from chaos import methods as meth
from chaos.injector import ChaosInjector
from chaos.methods import ConfigFaults, FaultDeployer, LoadController, MethodError
from chaos.scenarios import SCENARIOS

ALL = ("banking-api", "postgres", "redis", "payment-worker")
NOW = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)


class FakeDocker:
    def __init__(self, events):
        self.running = {s: True for s in ALL}
        self.events = events

    def stop(self, name):
        self.events.append(("stop", name))
        self.running[name] = False

    def start(self, name):
        self.events.append(("start", name))
        self.running[name] = True

    def status(self, name):
        return "running" if self.running[name] else "exited"


class FakeDeployer:
    def __init__(self, events):
        self.events, self.images, self.fail = events, {"1.0.0", "1.1.0"}, False

    def known_good_tag(self):
        return "1.0.0"

    def image_exists(self, tag):
        return tag in self.images

    def deploy(self, tag, hooks):
        self.events.append(("deploy", tag, tuple(hooks)))
        if self.fail:
            raise MethodError("DEPLOY_FAILED", "boom")


class FakeLoad:
    def __init__(self, events):
        self.events, self.fail = events, False

    def start(self, run_id, threads, path, seconds):
        if self.fail:
            raise MethodError("LOAD_START_FAILED", "no")
        self.events.append(("load_start", threads, path, seconds))
        return {"stop_file": f"{run_id}.stop", "pid": 1}

    def stop(self, state):
        self.events.append(("load_stop", state["stop_file"]))


class FakeConfig:
    def __init__(self, events):
        self.events, self.version, self.available = events, 3, True
        self.fail_restore = False

    def current_version(self, key):
        if not self.available:
            raise MethodError("CONFIG_SERVICE_UNAVAILABLE", "x")
        return self.version

    def apply(self, key, value):
        self.events.append(("config_set", key, value))

    def restore(self, key, version):
        self.events.append(("config_restore", key, version))
        if self.fail_restore:
            raise MethodError("CONFIG_RESTORE_FAILED", "x")


@pytest.fixture
def world(tmp_path, monkeypatch):
    for name in ("FAULTY_API_TAG", "CHAOS_S9_KEY", "CHAOS_S9_VALUE"):
        monkeypatch.delenv(name, raising=False)

    events = []
    docker = FakeDocker(events)
    deployer = FakeDeployer(events)
    load = FakeLoad(events)
    config = FakeConfig(events)

    ctx = types.SimpleNamespace(
        events=events,
        docker=docker,
        deployer=deployer,
        load=load,
        config=config,
        created_at=NOW - timedelta(minutes=30),
    )

    def state_provider(name):
        return {
            "status": "running" if docker.running[name] else "exited",
            "health": "healthy",
            "created_at": (
                ctx.created_at.isoformat().replace("+00:00", "Z")
                if ctx.created_at
                else None
            ),
        }

    chaos = ChaosInjector(
        docker=docker,
        restricted_dir=tmp_path / "restricted",
        state_provider=state_provider,
        health_provider=lambda: {"all_healthy": all(docker.running.values())},
        reset_timeout=10,
        poll_seconds=1,
        sleep=lambda s: None,
        monotonic=lambda: 0.0,
        deployer=deployer,
        load=load,
        config=config,
        now=lambda: NOW,
    )

    ctx.chaos = chaos
    ctx.tmp = tmp_path
    return ctx


# ---------------------------------------------------------------- S5 CPU load

def test_cpu_scenario_starts_load_and_reset_stops_it(world):
    r = world.chaos.inject("S5", "r1")
    assert r["ok"] is True
    assert world.events == [("load_start", 6, "/health", 900)]

    assert world.chaos.reset("r1")["reset"] is True
    assert world.events[-1] == ("load_stop", "r1.stop")
    assert not [e for e in world.events if e[0] in ("stop", "start", "deploy")]


def test_load_failure_aborts_cleanly(world):
    world.load.fail = True
    r = world.chaos.inject("S5", "r1")

    assert r["error_code"] == "INJECTION_FAILED"
    assert world.chaos.status()["active"] is False
    assert world.chaos.inject("S5", "r2")["error_code"] == "INJECTION_FAILED"


# ---------------------------------------------------------------- S6 / S8 hooks

@pytest.mark.parametrize("sid, hook", [("S6", "memory_leak"), ("S8", "slow_query")])
def test_hook_scenarios_redeploy_same_image_with_hook_then_without(world, sid, hook):
    assert world.chaos.inject(sid, "r1")["ok"] is True
    assert world.events == [("deploy", "1.0.0", (hook,))]

    assert world.chaos.reset("r1")["reset"] is True
    assert world.events[-1] == ("deploy", "1.0.0", ())


def test_hook_deploy_failure_rolls_back(world):
    world.deployer.fail = True

    assert world.chaos.inject("S6", "r1")["error_code"] == "INJECTION_FAILED"
    assert world.chaos.status()["active"] is False

    assert world.events == [
        ("deploy", "1.0.0", ("memory_leak",)),
        ("deploy", "1.0.0", ()),
    ]


# ---------------------------------------------------------------- S7 bad deployment

def test_bad_deployment_needs_the_image_first(world):
    world.deployer.images.discard("1.1.0")
    r = world.chaos.inject("S7", "r1")

    assert r["error_code"] == "IMAGE_MISSING"
    assert world.events == []
    assert world.chaos.status()["active"] is False


def test_bad_deployment_deploys_second_version_and_reset_restores_known_good(world):
    assert world.chaos.inject("S7", "r1")["ok"] is True
    assert world.events == [("deploy", "1.1.0", ())]

    world.chaos.reset("r1")
    assert world.events[-1] == ("deploy", "1.0.0", ())


def test_faulty_tag_can_be_overridden_by_environment(world, monkeypatch):
    monkeypatch.setenv("FAULTY_API_TAG", "1.2.0")
    world.deployer.images.add("1.2.0")

    world.chaos.inject("S7", "r1")
    assert world.events == [("deploy", "1.2.0", ())]


def test_invalid_faulty_tag_environment_is_refused(world, monkeypatch):
    monkeypatch.setenv("FAULTY_API_TAG", "1.1.0; rm -rf /")

    result = world.chaos.inject("S7", "r1")
    assert result["error_code"] == "INVALID_TAG"
    assert world.events == []


# ---------------------------------------------------------------- S9 wrong configuration

def test_wrong_config_applies_setting_and_reset_restores_previous_version(world):
    assert world.chaos.inject("S9", "r1")["ok"] is True
    assert world.events == [("config_set", "db_pool_size", 1)]

    world.chaos.reset("r1")
    assert world.events[-1] == ("config_restore", "db_pool_size", 3)


def test_wrong_config_refused_when_api_was_created_recently(world):
    world.created_at = NOW - timedelta(minutes=4)
    r = world.chaos.inject("S9", "r1")

    assert r["error_code"] == "API_RECENTLY_CREATED"
    assert world.events == []
    assert "seconds" in r["message"]


def test_wrong_config_refused_when_api_age_is_unknown(world):
    world.created_at = None
    assert world.chaos.inject("S9", "r1")["error_code"] == "API_AGE_UNKNOWN"


def test_wrong_config_exactly_at_the_quiet_period_is_allowed(world):
    world.created_at = NOW - timedelta(seconds=600)
    assert world.chaos.inject("S9", "r1")["ok"] is True


def test_config_service_unavailable_touches_nothing_even_in_a_combined_run(world):
    world.config.available = False
    r = world.chaos.inject(["S4", "S9"], "r1")

    assert r["error_code"] == "CONFIG_SERVICE_UNAVAILABLE"
    assert world.events == []
    assert world.chaos.status()["active"] is False


def test_config_value_can_be_overridden_by_environment(world, monkeypatch):
    monkeypatch.setenv("CHAOS_S9_KEY", "request_timeout_ms")
    monkeypatch.setenv("CHAOS_S9_VALUE", "50")

    world.chaos.inject("S9", "r1")
    assert world.events == [("config_set", "request_timeout_ms", 50)]


def test_bad_config_value_environment_is_refused(world, monkeypatch):
    monkeypatch.setenv("CHAOS_S9_VALUE", "{not json")

    result = world.chaos.inject("S9", "r1")
    assert result["error_code"] == "INVALID_CONFIG_VALUE"
    assert world.events == []


def test_failed_config_restore_keeps_run_active_and_retry_works(world):
    world.chaos.inject("S9", "r1")
    world.config.fail_restore = True

    assert world.chaos.reset("r1")["error_code"] == "RESET_INCOMPLETE"
    assert world.chaos.status()["active"] is True
    assert world.chaos.inject("S5", "r2")["error_code"] == "RUN_ACTIVE"

    world.config.fail_restore = False
    assert world.chaos.reset("r1")["reset"] is True
    assert world.chaos.status()["active"] is False


# ---------------------------------------------------------------- combined runs

def test_slow_query_while_api_is_under_load(world):
    assert world.chaos.inject(["S5", "S8"], "r1")["ok"] is True

    # Hook (recreates the API) first, load last - regardless of caller order.
    assert [e[0] for e in world.events] == ["deploy", "load_start"]

    world.events.clear()
    world.chaos.reset("r1")
    assert [e[0] for e in world.events] == ["load_stop", "deploy"]


def test_worker_stopped_plus_redis_still_works(world):
    world.chaos.inject(["S4", "S3"], "r1")
    assert {e[1] for e in world.events if e[0] == "stop"} == {
        "payment-worker",
        "redis",
    }


def test_cpu_load_and_database_stop_combine(world):
    assert world.chaos.inject(["S2", "S5"], "r1")["ok"] is True
    assert ("stop", "postgres") in world.events
    assert world.events[-1][0] == "load_start"


@pytest.mark.parametrize("ids, code", [
    (["S1", "S5"], "TARGET_CONFLICT"),
    (["S1", "S6"], "TARGET_CONFLICT"),
    (["S1", "S9"], "TARGET_CONFLICT"),
    (["S6", "S8"], "TARGET_CONFLICT"),
    (["S6", "S7"], "TARGET_CONFLICT"),
    (["S7", "S8"], "TARGET_CONFLICT"),
    (["S7", "S9"], "INCOMPATIBLE_SCENARIOS"),
])
def test_incompatible_combinations_are_refused_before_anything_happens(world, ids, code):
    assert world.chaos.inject(ids, "r1")["error_code"] == code
    assert world.events == []
    assert world.chaos.status()["active"] is False


def test_half_done_combined_run_is_rolled_back_including_the_hook(world):
    world.load.fail = True
    r = world.chaos.inject(["S8", "S5"], "r1")

    assert r["error_code"] == "INJECTION_FAILED"
    assert world.events == [
        ("deploy", "1.0.0", ("slow_query",)),
        ("deploy", "1.0.0", ()),
    ]


def test_reset_after_a_process_restart_still_undoes_everything(world, tmp_path):
    world.chaos.inject(["S9", "S5"], "r1")

    fresh = ChaosInjector(
        docker=world.docker,
        restricted_dir=tmp_path / "restricted",
        state_provider=lambda n: {"status": "running", "health": "healthy"},
        health_provider=lambda: {"all_healthy": True},
        sleep=lambda s: None,
        deployer=world.deployer,
        load=world.load,
        config=world.config,
    )

    world.events.clear()
    assert fresh.reset()["reset"] is True
    assert {e[0] for e in world.events} == {"load_stop", "config_restore"}


# ---------------------------------------------------------------- data separation

def test_nothing_reveals_the_scenario_to_the_outside(world):
    r = world.chaos.inject(["S5", "S8"], "r1")

    assert set(r) == {"ok", "run_id", "injection_timestamp"}
    assert set(world.chaos.status()) == {"ok", "active", "run_id"}

    text = json.dumps(world.events).lower() + json.dumps(world.chaos.status())
    for secret in ("high_cpu", "slow_database", "root_cause", "scenario", "holdout", "chaos"):
        assert secret not in text


def test_restricted_record_keeps_the_state_needed_to_undo(world):
    world.chaos.inject("S9", "r1")
    run = world.chaos.store.load_run("r1")

    assert run["injected"][0]["state"] == {
        "key": "db_pool_size",
        "previous_version": 3,
    }


# ---------------------------------------------------------------- FaultDeployer (real class, fake runner)

class Recorder:
    def __init__(self, code=0):
        self.calls, self.code = [], code

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs))
        return types.SimpleNamespace(returncode=self.code)


@pytest.fixture
def clean_env(monkeypatch):
    for name in ("SENTINELOPS_COMPOSE_OVERRIDES", "KNOWN_GOOD_API_TAG", "API_FAULT_HOOKS"):
        monkeypatch.delenv(name, raising=False)


def test_deployer_uses_the_fixed_compose_command_with_hooks_in_the_environment(clean_env):
    run = Recorder()
    FaultDeployer(runner=run).deploy("1.0.0", ["slow_query"])

    command, kwargs = run.calls[0]
    assert command[:2] == ["docker", "compose"]
    assert command[-1] == "banking-api"
    assert "--no-deps" in command
    assert "--no-build" in command
    assert "never" in command
    assert not {"down", "rm", "-v", "--volumes", "--build", "kill"} & set(command)
    assert kwargs["shell"] is False
    assert kwargs["env"]["API_FAULT_HOOKS"] == "slow_query"
    assert kwargs["env"]["API_IMAGE_TAG"] == "1.0.0"


def test_deployer_empty_hooks_clear_the_variable(clean_env, monkeypatch):
    monkeypatch.setenv("API_FAULT_HOOKS", "memory_leak")
    run = Recorder()

    FaultDeployer(runner=run).deploy("1.0.0", [])
    assert run.calls[0][1]["env"]["API_FAULT_HOOKS"] == ""


@pytest.mark.parametrize("hooks", [["rm -rf"], ["memory_leak", "nope"], ["a,b"]])
def test_deployer_rejects_unknown_hooks(clean_env, hooks):
    run = Recorder()

    with pytest.raises(MethodError) as exc:
        FaultDeployer(runner=run).deploy("1.0.0", hooks)

    assert exc.value.code == "INVALID_HOOK"
    assert run.calls == []


@pytest.mark.parametrize("tag", ["", "1.0.0 && x", "a/b", "x" * 80])
def test_deployer_rejects_bad_tags(clean_env, tag):
    run = Recorder()

    with pytest.raises(MethodError):
        FaultDeployer(runner=run).deploy(tag, [])

    assert run.calls == []


def test_deployer_reports_compose_failure(clean_env):
    with pytest.raises(MethodError) as exc:
        FaultDeployer(runner=Recorder(code=1)).deploy("1.0.0", [])

    assert exc.value.code == "DEPLOY_FAILED"


def test_deployer_known_good_tag_follows_configuration(clean_env, monkeypatch):
    assert FaultDeployer(runner=Recorder()).known_good_tag() == "1.0.0"

    monkeypatch.setenv("KNOWN_GOOD_API_TAG", "1.0.1")
    assert FaultDeployer(runner=Recorder()).known_good_tag() == "1.0.1"


def test_image_exists_validates_tag_and_uses_lookup(clean_env):
    seen = []
    d = FaultDeployer(
        runner=Recorder(),
        image_lookup=lambda ref: seen.append(ref) or True,
    )

    assert d.image_exists("1.1.0") is True
    assert seen == ["sentinelops/banking-api:1.1.0"]

    assert d.image_exists("bad tag") is False
    assert len(seen) == 1


# ---------------------------------------------------------------- LoadController (real class, fake spawn)

def test_load_controller_builds_a_safe_command(tmp_path, monkeypatch):
    monkeypatch.setenv("API_HOST_PORT", "8123")
    spawned = []

    lc = LoadController(
        tmp_path,
        spawn=lambda cmd, **kw: (
            spawned.append((cmd, kw)) or types.SimpleNamespace(pid=42)
        ),
    )

    state = lc.start("r1", 6, "/health", 900)
    cmd, kw = spawned[0]

    assert cmd[1:3] == ["-m", "chaos.load"]
    assert "http://127.0.0.1:8123/health" in cmd
    assert kw["shell"] is False
    assert state["pid"] == 42
    assert Path(state["stop_file"]).parent == tmp_path / "load"


def test_load_controller_start_removes_a_stale_stop_file(tmp_path):
    lc = LoadController(
        tmp_path,
        spawn=lambda cmd, **kw: types.SimpleNamespace(pid=1),
    )

    (tmp_path / "load" / "r1.stop").write_text("stop")
    state = lc.start("r1", 2, "/health", 10)

    assert not Path(state["stop_file"]).exists()


def test_load_controller_stop_writes_the_stop_file(tmp_path):
    lc = LoadController(
        tmp_path,
        spawn=lambda cmd, **kw: types.SimpleNamespace(pid=1),
    )

    state = lc.start("r1", 2, "/health", 10)
    lc.stop(state)

    assert Path(state["stop_file"]).exists()


@pytest.mark.parametrize(
    "path",
    ["health", "/../etc/passwd", "http://evil/x", "/a b", "/" + "x" * 80, ""],
)
def test_load_controller_rejects_bad_paths(tmp_path, path):
    lc = LoadController(
        tmp_path,
        spawn=lambda *a, **k: pytest.fail("spawned"),
    )

    with pytest.raises(ValueError):
        lc.start("r1", 2, path, 10)


def test_load_controller_spawn_failure(tmp_path):
    def boom(*a, **k):
        raise OSError("no")

    with pytest.raises(MethodError) as exc:
        LoadController(tmp_path, spawn=boom).start("r1", 2, "/health", 10)

    assert exc.value.code == "LOAD_START_FAILED"


# ---------------------------------------------------------------- the real load generator against a local server

class _Handler(BaseHTTPRequestHandler):
    hits = 0

    def do_GET(self):
        type(self).hits += 1
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *args):
        pass


@pytest.fixture
def server():
    _Handler.hits = 0
    httpd = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    yield f"http://127.0.0.1:{httpd.server_port}/health"

    httpd.shutdown()


def test_load_generator_sends_requests_and_stops_on_the_stop_file(server, tmp_path):
    stop = tmp_path / "x.stop"
    threading.Timer(0.6, lambda: stop.write_text("stop")).start()

    began = time.monotonic()
    result = loadmod.run_load(server, 3, 30, stop)

    assert time.monotonic() - began < 5
    assert result["requests"] > 5
    assert result["errors"] == 0
    assert _Handler.hits >= result["requests"] - 3


def test_load_generator_stops_by_itself_at_the_deadline(server, tmp_path):
    began = time.monotonic()

    loadmod.run_load(server, 2, 1, tmp_path / "never.stop")

    assert 0.9 < time.monotonic() - began < 4


def test_load_generator_survives_a_dead_target(tmp_path):
    result = loadmod.run_load(
        "http://127.0.0.1:9/health",
        2,
        1,
        tmp_path / "n.stop",
        request_timeout=0.5,
    )

    assert result["errors"] == result["requests"]


def test_load_generator_caps_threads(server, tmp_path):
    stop = tmp_path / "x.stop"
    stop.write_text("stop")

    assert loadmod.run_load(server, 10_000, 5, stop)["threads"] == loadmod.MAX_THREADS


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/health",
        "http://example.com/health",
        "http://10.0.0.5/health",
        "ftp://127.0.0.1/x",
        "file:///etc/passwd",
    ],
)
def test_load_generator_only_talks_to_this_machine(url, tmp_path):
    with pytest.raises(ValueError):
        loadmod.run_load(url, 1, 1, tmp_path / "x.stop")


# ---------------------------------------------------------------- ConfigFaults (real class, fake module)

def install_module(monkeypatch, **functions):
    mod = types.ModuleType("fake_cfg_mod")

    for name, fn in functions.items():
        setattr(mod, name, fn)

    monkeypatch.setitem(sys.modules, "fake_cfg_mod", mod)
    monkeypatch.setattr(meth.env, "CONFIG_MODULE", "fake_cfg_mod")
    monkeypatch.setattr(meth.env, "ensure_host_database_url", lambda: None)

    return mod


FULL = dict(
    inspect_configuration=lambda key=None: {"ok": True, "version": 7},
    set_config=lambda k, v, source: {"ok": True},
    restore_config_version=lambda k, v: {"ok": True},
)


@pytest.mark.parametrize("result, expected", [
    ({"ok": True, "version": 7}, 7),
    ({"ok": True, "active": {"version": 4}}, 4),
    ({"ok": True, "settings": [{"key": "db_pool_size", "version": 9}]}, 9),
    ({"ok": True, "current_version": 2}, 2),
])
def test_config_current_version_reads_common_shapes(monkeypatch, result, expected):
    install_module(
        monkeypatch,
        **{**FULL, "inspect_configuration": lambda key=None: result},
    )

    assert ConfigFaults().current_version("db_pool_size") == expected


@pytest.mark.parametrize(
    "result",
    [
        {"ok": True},
        {"ok": True, "version": "3"},
        {"ok": True, "version": True},
        {"ok": False},
        "text",
    ],
)
def test_config_current_version_unknown_fails(monkeypatch, result):
    install_module(
        monkeypatch,
        **{**FULL, "inspect_configuration": lambda key=None: result},
    )

    with pytest.raises(MethodError):
        ConfigFaults().current_version("db_pool_size")


def test_config_module_missing_or_incomplete_fails_closed(monkeypatch):
    monkeypatch.setattr(meth.env, "CONFIG_MODULE", "no_such_module_anywhere")
    monkeypatch.setattr(meth.env, "ensure_host_database_url", lambda: None)

    with pytest.raises(MethodError) as exc:
        ConfigFaults().current_version("db_pool_size")

    assert exc.value.code == "CONFIG_SERVICE_UNAVAILABLE"

    install_module(
        monkeypatch,
        inspect_configuration=FULL["inspect_configuration"],
    )

    with pytest.raises(MethodError) as exc:
        ConfigFaults().current_version("db_pool_size")

    assert exc.value.code == "CONFIG_SERVICE_UNAVAILABLE"


def test_config_write_uses_a_neutral_source_label(monkeypatch):
    seen = []

    install_module(
        monkeypatch,
        **{
            **FULL,
            "set_config": lambda k, v, source: (
                seen.append((k, v, source)) or {"ok": True}
            ),
        },
    )

    ConfigFaults().apply("db_pool_size", 1)

    assert seen == [("db_pool_size", 1, "operator")]

    for word in ("chaos", "scenario", "hold", "inject", "fault"):
        assert word not in meth.NEUTRAL_CONFIG_SOURCE


def test_config_refusals_are_errors(monkeypatch):
    install_module(
        monkeypatch,
        **{
            **FULL,
            "set_config": lambda k, v, s: {"ok": False},
            "restore_config_version": lambda k, v: {"ok": False},
        },
    )

    with pytest.raises(MethodError) as e1:
        ConfigFaults().apply("db_pool_size", 1)

    with pytest.raises(MethodError) as e2:
        ConfigFaults().restore("db_pool_size", 3)

    assert (e1.value.code, e2.value.code) == (
        "CONFIG_WRITE_FAILED",
        "CONFIG_RESTORE_FAILED",
    )


@pytest.mark.parametrize("key", ["", "Bad Key", "../x", "a" * 100, "1abc"])
def test_config_key_is_validated(monkeypatch, key):
    install_module(monkeypatch, **FULL)

    with pytest.raises(MethodError) as exc:
        ConfigFaults().current_version(key)

    assert exc.value.code == "INVALID_CONFIG_KEY"


# ---------------------------------------------------------------- source-level safety scans

CHAOS_DIR = Path(__file__).resolve().parent.parent / "chaos"


@pytest.mark.parametrize("name", ["methods.py", "load.py"])
def test_new_modules_never_remove_kill_exec_or_touch_volumes(name):
    import re

    code = (CHAOS_DIR / name).read_text()
    body = code.split('"""', 2)[2]
    body = "\n".join(
        line for line in body.splitlines()
        if not line.strip().startswith("#")
    )

    for pat in (
        r"\.remove\(",
        r"\.kill\(",
        r"\.exec_run\(",
        r"\.prune\(",
        r"volumes",
        r"\.pause\(",
        r"\.restart\(",
        r"shell\s*=\s*True",
        r"os\.system",
        r"\"down\"",
        r"\"rm\"",
    ):
        assert not re.search(pat, body), (name, pat)


def test_every_scenario_method_is_implemented():
    assert {s.method for s in SCENARIOS.values()} <= inj.IMPLEMENTED_METHODS


# ---------------------------------------------------------------- ground truth when two scenarios hit one service

def test_fault_and_load_on_one_service_record_the_fault_as_the_cause(world, tmp_path):
    from experiments.experiment_logger import ExperimentLogger

    log = ExperimentLogger(tmp_path / "results.csv")

    world.chaos.inject(["S8", "S5"], "r1")

    log.append_row({
        "run_id": "r1",
        "scenario_ids": ["S8", "S5"],
        "approach": "SentinelOps",
        "incident_ids": ["i-1"],
        "injection_timestamp": "2026-12-19T10:00:00.000Z",
        "target": "banking-api",
    })

    world.chaos.reset("r1")

    assert world.chaos.record_ground_truth("r1", log) == {
        "ok": True,
        "rows_updated": 1,
        "scenarios_without_rows": [],
    }

    assert [r["root_cause_actual"] for r in log.read_rows()] == [
        "SLOW_DATABASE_QUERY"
    ]

    lines = (
        world.tmp / "restricted" / "injection_log.jsonl"
    ).read_text(encoding="utf-8").splitlines()

    events = [json.loads(line) for line in lines]

    assert any(
        event["event"] == "ground_truth_secondary"
        and event["scenario_ids"] == ["S5"]
        for event in events
    )
