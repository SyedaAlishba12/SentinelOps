"""Data-separation rules from the project document, enforced on whatever exists in the repo.

 * Agent-side code must never import the scenario definitions (ground truth).
 * Diagnoser / Remediator / LLM code must not import the chaos package at all.
 * Nothing but the harness, the injector itself and the dashboard's injector call may import chaos.
"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NEVER_IMPORT_SCENARIOS = ["agents", "llm", "orchestrator", "approval_service", "sentinel_database",
                          "executor", "monitor", "baseline", "banking", "worker", "reports", "runbooks"]
NEVER_IMPORT_CHAOS_AT_ALL = ["agents", "llm", "orchestrator", "approval_service", "sentinel_database",
                             "executor", "monitor", "banking", "worker"]


def imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{a.name}" for a in node.names)
    return names


def python_files(folders):
    for folder in folders:
        yield from (ROOT / folder).rglob("*.py")


def test_scenario_definitions_are_never_imported_by_agent_side_code():
    offenders = [str(p.relative_to(ROOT)) for p in python_files(NEVER_IMPORT_SCENARIOS)
                 if any(m == "chaos.scenarios" or m.startswith("chaos.scenarios.") for m in imported_modules(p))]
    assert offenders == [], f"These files import ground truth: {offenders}"


def test_agent_side_code_does_not_import_the_chaos_package():
    offenders = [str(p.relative_to(ROOT)) for p in python_files(NEVER_IMPORT_CHAOS_AT_ALL)
                 if any(m == "chaos" or m.startswith("chaos.") for m in imported_modules(p))]
    assert offenders == [], f"These files import chaos: {offenders}"


def test_dashboard_may_use_the_injector_but_never_the_scenarios():
    offenders = [str(p.relative_to(ROOT)) for p in python_files(["dashboard"])
                 if any(m == "chaos.scenarios" or m.startswith("chaos.scenarios.") for m in imported_modules(p))]
    assert offenders == []


def test_scenario_module_is_only_imported_by_the_injector_and_harness():
    allowed = {"chaos/injector.py", "chaos/__main__.py"}
    offenders = []
    for p in python_files(["chaos", "experiments", "tests"]):
        rel = str(p.relative_to(ROOT)).replace("\\", "/")
        if rel in allowed or rel.startswith("tests/"):
            continue
        if any(m.startswith("chaos.scenarios") for m in imported_modules(p)) and not rel.startswith("experiments/"):
            offenders.append(rel)
    assert offenders == []


def test_agent_side_code_never_imports_the_experiment_harness():
    offenders = [str(p.relative_to(ROOT)) for p in python_files(NEVER_IMPORT_CHAOS_AT_ALL + ["baseline", "reports", "runbooks"])
                 if any(m == "experiments" or m.startswith("experiments.") for m in imported_modules(p))]
    assert offenders == [], f"These files import the harness: {offenders}"


def test_adapters_and_approver_never_see_the_chaos_package():
    for name in ("approaches.py", "scripted_approver.py", "timeline.py", "audit_reader.py", "traffic.py"):
        mods = imported_modules(ROOT / "experiments" / name)
        assert not any(m == "chaos" or m.startswith("chaos.") for m in mods), name


def test_only_runner_wiring_and_cli_touch_the_injector():
    allowed = {"runner.py", "wiring.py", "__main__.py", "frozen_config.py", "plan.py", "calibrate.py", "doctor.py", "report.py"}
    for p in (ROOT / "experiments").glob("*.py"):
        mods = imported_modules(p)
        if any(m == "chaos" or m.startswith("chaos.") for m in mods):
            assert p.name in allowed, p.name
