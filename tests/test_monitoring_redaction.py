"""Every diagnostic function must hand out redacted output only (fake secrets throughout)."""
import ast
import json
import pathlib
import sys
import types

import pytest

from monitor import docker_reader, health_checks, monitoring as m

PW = "Pa55w0rd-FAKE-9988"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJmYWtlIn0.c2lnbmF0dXJlZmFrZQ"


@pytest.fixture(autouse=True)
def _mock_mode(monkeypatch):
    monkeypatch.setenv("MONITOR_MODE", "mock")
    for name in list(__import__("os").environ):
        if "PASSWORD" in name or "SECRET" in name or "TOKEN" in name:
            monkeypatch.delenv(name, raising=False)
    m.reset_mock_state()
    yield
    m.reset_mock_state()


@pytest.fixture
def real(monkeypatch):
    monkeypatch.setenv("MONITOR_MODE", "real")


def dumped(obj) -> str:
    return json.dumps(obj, default=str)


# ---------------------------------------------------------------- the wrapper itself
def test_wrapper_converts_exceptions_to_error_dicts(monkeypatch):
    @m._diagnostic
    def boom():
        raise RuntimeError(f"could not reach postgresql://bank:{PW}@postgres/bank")
    out = boom()
    assert out["ok"] is False and out["error_code"] == "DIAGNOSTIC_ERROR"
    assert PW not in dumped(out) and "RuntimeError" in out["message"]


def test_error_message_is_capped():
    @m._diagnostic
    def boom():
        raise ValueError("x" * 5000)
    assert len(boom()["message"]) <= m.MAX_ERROR_CHARS


def test_redaction_failure_fails_closed(monkeypatch):
    @m._diagnostic
    def leak():
        return {"ok": True, "lines": [f"password={PW}"]}
    monkeypatch.setattr(m, "redact", lambda obj: (_ for _ in ()).throw(RuntimeError("redactor broke")))
    out = leak()
    assert out["ok"] is False and out["error_code"] == "REDACTION_FAILED"
    assert PW not in dumped(out)


def test_wrapper_redacts_successful_results():
    @m._diagnostic
    def leak():
        return {"ok": True, "detail": f"Authorization: Bearer {JWT}", "password": PW}
    assert PW not in dumped(leak()) and JWT not in dumped(leak())


def test_wrapper_keeps_function_name():
    assert m.get_service_logs.__name__ == "get_service_logs"


# ---------------------------------------------------------------- logs (real mode, fake docker)
def fake_logs(lines, status="ok"):
    return lambda name, tail=100: {"status": status, "lines": lines}


def test_logs_are_redacted(real, monkeypatch):
    monkeypatch.setattr(docker_reader, "read_logs", fake_logs([
        "GET /health 200", f"db error postgresql://bank:{PW}@postgres:5432/bank",
        f"Authorization: Bearer {JWT}", "redis: Connection refused"]))
    out = m.get_service_logs("banking-api")
    assert out["ok"] is True
    text = dumped(out)
    assert PW not in text and JWT not in text and "bank:" not in text
    assert "GET /health 200" in out["lines"] and "redis: Connection refused" in out["lines"]


def test_logs_truncated_to_100_lines_and_500_chars(real, monkeypatch):
    monkeypatch.setattr(docker_reader, "read_logs", fake_logs([f"line {i} " + "y" * 900 for i in range(250)]))
    out = m.get_service_logs("redis", tail=10_000)
    assert len(out["lines"]) == 100 and all(len(l) <= 500 for l in out["lines"])
    assert out["lines"][-1].startswith("line 249")          # newest lines kept


def test_secret_straddling_the_truncation_point_is_still_removed(real, monkeypatch):
    line = "x" * 480 + f" password={PW}"                   # would be cut in the middle of the secret
    monkeypatch.setattr(docker_reader, "read_logs", fake_logs([line]))
    out = m.get_service_logs("redis")
    assert "Pa55" not in dumped(out)
    assert PW not in dumped(out)


def test_secret_removed_before_truncation_not_after(real, monkeypatch):
    # secret begins at char 495: truncating first would leave "password=Pa55w" visible
    line = "z" * 487 + f" password={PW}"
    monkeypatch.setattr(docker_reader, "read_logs", fake_logs([line]))
    assert "Pa55" not in dumped(m.get_service_logs("redis"))


def test_tail_argument_is_clamped(real, monkeypatch):
    seen = {}
    monkeypatch.setattr(docker_reader, "read_logs", lambda n, tail=100: seen.setdefault("t", tail) and {"status": "ok", "lines": []})
    m.get_service_logs("redis", tail=-5)
    assert seen["t"] == 1
    seen.clear()
    m.get_service_logs("redis", tail="banana")
    assert seen["t"] == 100


def test_ground_truth_lines_in_logs_are_withheld(real, monkeypatch):
    monkeypatch.setattr(docker_reader, "read_logs", fake_logs(["ok", "chaos: stopping redis", "scenario S3 active"]))
    assert m.get_service_logs("redis")["lines"] == ["ok", "[line withheld]", "[line withheld]"]


def test_log_errors(real, monkeypatch):
    monkeypatch.setattr(docker_reader, "read_logs", fake_logs([], "docker_unavailable"))
    assert m.get_service_logs("redis")["error_code"] == "DOCKER_UNAVAILABLE"
    monkeypatch.setattr(docker_reader, "read_logs", fake_logs([], "not_found"))
    assert m.get_service_logs("redis")["error_code"] == "CONTAINER_NOT_FOUND"


def test_unknown_service_rejected_everywhere():
    for fn in (m.get_service_logs, m.fetch_metrics, m.inspect_container, m.run_health_check):
        assert fn("nope")["error_code"] == "UNKNOWN_SERVICE"
        assert fn(None)["error_code"] == "UNKNOWN_SERVICE"
        assert fn(["redis"])["error_code"] == "UNKNOWN_SERVICE"


def test_unknown_service_name_in_error_is_bounded():
    assert len(m.get_service_logs("a" * 5000)["message"]) < 200


# ---------------------------------------------------------------- container (whitelist)
def full_info(**extra):
    base = {"found": True, "status": "running", "health": "healthy", "image": "sentinelops/api:1.0.0",
            "image_id": "sha256:abc", "created_at": "2026-12-19T10:00:00.000Z",
            "started_at": "2026-12-19T10:00:01.000Z", "restart_count": 0, "error": None}
    return {**base, **extra}


def test_inspect_container_returns_whitelisted_fields_only(real, monkeypatch):
    monkeypatch.setattr(docker_reader, "get_container_info",
                        lambda n: full_info(env=[f"POSTGRES_PASSWORD={PW}"], cmd=["--secret", PW], mounts=["/x"]))
    out = m.inspect_container("banking-api")
    assert out["ok"] is True and out["state"] == "running" and out["image"] == "sentinelops/api:1.0.0"
    assert set(out) <= {"ok", "service", "state", "health", "image", "image_id",
                        "started_at", "restart_count", "collected_at"}
    assert "created_at" not in out          # would reveal a redeploy; recent_deployment is the neutral channel
    assert PW not in dumped(out)


def test_inspect_container_docker_unavailable(real, monkeypatch):
    monkeypatch.setattr(docker_reader, "get_container_info", lambda n: full_info(status="docker_unavailable"))
    assert m.inspect_container("redis")["error_code"] == "DOCKER_UNAVAILABLE"


def test_inspect_container_not_found_is_an_observation(real, monkeypatch):
    monkeypatch.setattr(docker_reader, "get_container_info", lambda n: full_info(found=False, status="not_found"))
    out = m.inspect_container("redis")
    assert out["ok"] is True and out["state"] == "not_found"


def test_inspect_container_image_with_credentials_is_redacted(real, monkeypatch):
    monkeypatch.setattr(docker_reader, "get_container_info",
                        lambda n: full_info(image=f"https://user:{PW}@registry.local/app:1.0.0"))
    assert PW not in dumped(m.inspect_container("banking-api"))


# ---------------------------------------------------------------- metrics
def test_metrics_real_mode_for_api_includes_latency(real, monkeypatch):
    monkeypatch.setattr(docker_reader, "get_container_info", lambda n: full_info())
    monkeypatch.setattr(docker_reader, "get_container_stats",
                        lambda n: {"cpu_percent": 12.5, "memory_mb": 100.0, "memory_percent": 20.0})
    monkeypatch.setattr(health_checks, "check_api_health", lambda: {"latency_ms": 42.0, "http_status": 200})
    out = m.fetch_metrics("banking-api")
    assert out["cpu_percent"] == 12.5 and out["latency_ms"] == 42.0 and out["http_status"] == 200


def test_metrics_stopped_container_has_no_numbers(real, monkeypatch):
    monkeypatch.setattr(docker_reader, "get_container_info", lambda n: full_info(status="exited"))
    monkeypatch.setattr(docker_reader, "get_container_stats", lambda n: pytest.fail("stats read for stopped container"))
    out = m.fetch_metrics("redis")
    assert out["ok"] is True and out["cpu_percent"] is None and out["container_status"] == "exited"


def test_metrics_docker_unavailable(real, monkeypatch):
    monkeypatch.setattr(docker_reader, "get_container_info", lambda n: full_info(status="docker_unavailable"))
    assert m.fetch_metrics("redis")["error_code"] == "DOCKER_UNAVAILABLE"


# ---------------------------------------------------------------- configuration
def test_mock_configuration_secret_value_is_redacted():
    out = m.inspect_configuration()
    assert out["ok"] is True
    secret = next(s for s in out["settings"] if s["key"] == "jwt_secret")
    assert secret["value"] == "[REDACTED]"
    assert "mock-secret-value" not in dumped(out)
    assert next(s for s in out["settings"] if s["key"] == "worker_batch_size")["value"] == 20


def test_mock_configuration_single_key_and_unknown_key():
    assert [s["key"] for s in m.inspect_configuration("worker_max_attempts")["settings"]] == ["worker_max_attempts"]
    assert m.inspect_configuration("nope")["error_code"] == "UNKNOWN_CONFIG_KEY"
    assert m.inspect_configuration(123)["error_code"] == "INVALID_KEY"


def test_mock_configuration_cannot_be_mutated_through_the_result():
    m.inspect_configuration()["settings"][0]["value"] = 999
    assert m.inspect_configuration("worker_batch_size")["settings"][0]["value"] == 20


def install_config_module(monkeypatch, provider):
    mod = types.ModuleType("fake_cfg")
    if provider is not None:
        mod.inspect_configuration = provider
    monkeypatch.setitem(sys.modules, "fake_cfg", mod)
    monkeypatch.setattr(m.env, "CONFIG_MODULE", "fake_cfg")
    monkeypatch.setattr(m.env, "ensure_host_database_url", lambda: None)


def test_real_configuration_is_redacted_even_if_member2_leaks(real, monkeypatch):
    install_config_module(monkeypatch, lambda key=None: {"ok": True, "settings": [
        {"key": "db_password", "value": PW, "version": 2,
         "history": [{"value": "older-secret-value", "version": 1, "source": "manual_change"}]},
        {"key": "worker_batch_size", "value": 500, "version": 3, "source": "manual_change", "history": []}]})
    out = m.inspect_configuration()
    assert PW not in dumped(out) and "older-secret-value" not in dumped(out)
    assert out["settings"][1]["value"] == 500


def test_config_history_source_naming_test_machinery_is_withheld(real, monkeypatch):
    install_config_module(monkeypatch, lambda key=None: {"ok": True, "settings": [
        {"key": "worker_batch_size", "value": 5, "version": 2,
         "history": [{"version": 2, "source": "fault hook", "value": 5}]}]})
    out = m.inspect_configuration("worker_batch_size")
    assert out["settings"][0]["history"][0]["source"] == "[line withheld]"


def test_real_configuration_passes_key_through(real, monkeypatch):
    seen = []
    install_config_module(monkeypatch, lambda key=None: seen.append(key) or {"ok": True, "settings": []})
    m.inspect_configuration("worker_batch_size")
    m.inspect_configuration()
    assert seen == ["worker_batch_size", None]


@pytest.mark.parametrize("provider", [None, lambda key=None: "not a dict"])
def test_real_configuration_fails_closed(real, monkeypatch, provider):
    install_config_module(monkeypatch, provider)
    assert m.inspect_configuration()["error_code"] == "CONFIG_SERVICE_UNAVAILABLE"


def test_real_configuration_missing_module(real, monkeypatch):
    monkeypatch.setattr(m.env, "CONFIG_MODULE", "no_such_module_anywhere")
    monkeypatch.setattr(m.env, "ensure_host_database_url", lambda: None)
    assert m.inspect_configuration()["error_code"] == "CONFIG_SERVICE_UNAVAILABLE"


def test_real_configuration_exception_message_is_redacted(real, monkeypatch):
    def boom(key=None):
        raise RuntimeError(f"cannot open postgresql://bank:{PW}@127.0.0.1:15432/bank")
    install_config_module(monkeypatch, boom)
    out = m.inspect_configuration()
    assert out["error_code"] == "DIAGNOSTIC_ERROR" and PW not in dumped(out)


# ---------------------------------------------------------------- health + status
def test_health_results_are_redacted(real, monkeypatch):
    monkeypatch.setattr(health_checks, "run_health_check",
                        lambda s: {"service": s, "healthy": False, "status": "check_error",
                                   "detail": f"auth failed for postgresql://bank:{PW}@postgres/bank"})
    assert PW not in dumped(m.run_health_check("postgres"))


def test_check_all_services_is_redacted(real, monkeypatch):
    monkeypatch.setattr(health_checks, "check_all_services",
                        lambda: {"ok": True, "all_healthy": False, "services": {"x": {"detail": f"password={PW}"}}})
    assert PW not in dumped(m.check_all_services())


def test_service_status_is_redacted_and_wrapped(real, monkeypatch):
    monkeypatch.setattr(docker_reader, "get_container_info", lambda n: full_info())
    out = m.get_service_status()
    assert out["ok"] is True and out["services"]["redis"] == {"status": "running", "running": True}


def test_exception_in_real_check_becomes_error_not_traceback(real, monkeypatch):
    def boom(s):
        raise OSError(f"socket error password={PW}")
    monkeypatch.setattr(health_checks, "run_health_check", boom)
    out = m.run_health_check("redis")
    assert out["ok"] is False and PW not in dumped(out)


def test_machine_secret_from_env_never_appears(real, monkeypatch):
    monkeypatch.setenv("POSTGRES_PASSWORD", "env-Secret-Value-555")
    monkeypatch.setattr(docker_reader, "read_logs", fake_logs(["driver rejected env-Secret-Value-555 for user bank"]))
    assert "env-Secret-Value-555" not in dumped(m.get_service_logs("postgres"))


# ---------------------------------------------------------------- tool allowlist
def test_allowlist_contains_the_five_monitor_tools():
    assert set(m.get_diagnostic_tools()) == {"get_service_logs", "fetch_metrics", "inspect_container",
                                             "inspect_configuration", "run_health_check"}


def test_call_allowed_tool():
    out = m.call_diagnostic_tool("run_health_check", "redis")
    assert out["healthy"] is True


def test_call_tool_with_keyword_arguments():
    assert m.call_diagnostic_tool("get_service_logs", service="redis", tail=2)["ok"] is True


@pytest.mark.parametrize("name", ["restart_container", "exec", "docker_stop", "check_all_services",
                                  "get_service_status", "", "RUN_HEALTH_CHECK", None, 5, ["fetch_metrics"]])
def test_tools_not_on_allowlist_are_refused(name):
    assert m.call_diagnostic_tool(name)["error_code"] == "TOOL_NOT_ALLOWED"


def test_tool_on_allowlist_but_owned_by_another_member():
    assert m.call_diagnostic_tool("search_runbook", "x")["error_code"] == "TOOL_NOT_PROVIDED"
    assert m.call_diagnostic_tool("search_past_incidents")["error_code"] == "TOOL_NOT_PROVIDED"


def test_allowlist_removal_disables_the_tool(monkeypatch):
    monkeypatch.setattr(m, "allowed_tool_names", lambda: {"run_health_check"})
    assert m.get_diagnostic_tools() == ["run_health_check"]
    assert m.call_diagnostic_tool("fetch_metrics", "redis")["error_code"] == "TOOL_NOT_ALLOWED"


def test_bad_arguments_become_an_error_dict():
    out = m.call_diagnostic_tool("run_health_check", "redis", "unexpected")
    assert out["ok"] is False and out["error_code"] == "DIAGNOSTIC_ERROR"


def test_allowlist_falls_back_when_contracts_policy_has_no_diagnostic_tools(monkeypatch):
    import contracts.policy as policy
    monkeypatch.delattr(policy, "DIAGNOSTIC_TOOLS", raising=False)
    assert "inspect_container" in m.allowed_tool_names()          # via the DiagnosticTool enum


def test_allowlist_accepts_enum_members(monkeypatch):
    from contracts.enums import DiagnosticTool
    import contracts.policy as policy
    monkeypatch.setattr(policy, "DIAGNOSTIC_TOOLS", {DiagnosticTool.FETCH_METRICS}, raising=False)
    assert m.allowed_tool_names() == {"fetch_metrics"}


# ---------------------------------------------------------------- boundaries
MONITOR_DIR = pathlib.Path(__file__).resolve().parent.parent / "monitor"
FORBIDDEN = ("executor", "chaos")


def _imports(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module


@pytest.mark.parametrize("path", sorted(MONITOR_DIR.glob("*.py")), ids=lambda p: p.name)
def test_monitor_never_imports_executor_or_chaos(path):
    bad = [i for i in _imports(path) if i.split(".")[0] in FORBIDDEN]
    assert not bad, f"{path.name} imports {bad}"


def test_every_diagnostic_function_is_wrapped():
    for name, fn in m.DIAGNOSTIC_FUNCTIONS.items():
        assert hasattr(fn, "__wrapped__"), f"{name} is not behind the redaction wrapper"
    for fn in (m.get_service_status, m.check_all_services):
        assert hasattr(fn, "__wrapped__")


def test_nothing_in_monitoring_runs_a_process_or_changes_state():
    src = (MONITOR_DIR / "monitoring.py").read_text()
    for banned in ("subprocess", "os.system", ".stop(", ".start(", ".restart(", ".kill(", ".remove(", "exec_run"):
        assert banned not in src


# ---------------------------------------------------------------- performance guard
def test_huge_log_lines_do_not_stall_the_monitor(real, monkeypatch):
    import time
    monkeypatch.setattr(docker_reader, "read_logs", fake_logs(
        ["A" * 3_000_000, "password " * 100_000, f"tail password={PW}"] * 20))
    start = time.perf_counter()
    out = m.get_service_logs("banking-api")
    assert time.perf_counter() - start < 5
    assert out["ok"] is True and all(len(l) <= 500 for l in out["lines"]) and PW not in dumped(out)


def test_known_secret_cut_by_truncation_leaves_no_fragment(real, monkeypatch):
    # Only exact-value scrubbing can catch this one; if the line were cut first, "env-Secre" would leak.
    monkeypatch.setenv("POSTGRES_PASSWORD", "env-Secret-Value-555")
    monkeypatch.setattr(docker_reader, "read_logs", fake_logs(["z" * 490 + " env-Secret-Value-555 trailing"]))
    out = m.get_service_logs("postgres")
    assert "env-Secr" not in dumped(out) and out["lines"][0].endswith("[REDACTED")   # marker itself is cut at 500
