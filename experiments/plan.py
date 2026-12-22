"""The experiment plan: which runs, how many, and what is still missing (Member 3).

From the project document: 5 runs per scenario for each automated approach (Baseline, SentinelOps)
and about 3 for Manual = 90 automated + 27 manual runs over nine scenarios. If fewer runs are done
(LLM limits, time) the real numbers are reported next to the planned ones - never silently different.
The two hold-out scenarios (S8, S9) are excluded unless asked for explicitly, because their results
must not be used to tune prompts, tools, runbooks or baseline rules before the baseline is frozen.
"""
from __future__ import annotations

from dataclasses import dataclass

KNOWN = ("S1", "S2", "S3", "S4", "S5", "S6", "S7")
HOLDOUT = ("S8", "S9")
ALL_SCENARIOS = KNOWN + HOLDOUT
APPROACHES = ("Baseline", "SentinelOps", "Manual")
DEFAULT_RUNS = {"Baseline": 5, "SentinelOps": 5, "Manual": 3}


@dataclass(frozen=True)
class PlannedRun:
    run_id: str
    approach: str
    scenario_ids: tuple
    repetition: int


def run_id_for(approach: str, scenario_ids, repetition: int) -> str:
    return f"{approach.lower()}-{'+'.join(s.lower() for s in scenario_ids)}-{repetition:02d}"


def normalise(scenarios) -> list[tuple]:
    """['S1', ['S3', 'S4']] -> [('S1',), ('S3', 'S4')]  (a list inside the list is ONE combined run)."""
    out = []
    for item in scenarios:
        group = (item,) if isinstance(item, str) else tuple(item)
        if not group or any(s not in ALL_SCENARIOS for s in group) or len(set(group)) != len(group):
            raise ValueError(f"Bad scenario selection: {item!r}")
        out.append(group)
    return out


def build_plan(scenarios=None, approaches=APPROACHES, runs: dict | None = None,
               include_holdout: bool = False) -> list[PlannedRun]:
    """Interleaved on purpose (repetition 1 of everything, then repetition 2 ...) so a slow drift in the
    machine or the LLM service does not land on one approach only."""
    runs = {**DEFAULT_RUNS, **(runs or {})}
    groups = normalise(scenarios if scenarios is not None else (ALL_SCENARIOS if include_holdout else KNOWN))
    if not include_holdout and any(s in HOLDOUT for g in groups for s in g):
        raise ValueError("S8 and S9 are hold-out scenarios: add --include-holdout once the baseline is frozen.")
    unknown = [a for a in approaches if a not in APPROACHES]
    if unknown:
        raise ValueError(f"Unknown approach(es): {unknown}")
    plan = []
    for repetition in range(1, max((runs[a] for a in approaches), default=0) + 1):
        for group in groups:
            for approach in approaches:
                if repetition <= runs[approach]:
                    plan.append(PlannedRun(run_id_for(approach, group, repetition), approach, group, repetition))
    return plan


def completed_run_ids(rows: list[dict]) -> set[str]:
    return {r["run_id"] for r in rows}


def remaining(plan: list[PlannedRun], rows: list[dict]) -> list[PlannedRun]:
    done = completed_run_ids(rows)
    return [p for p in plan if p.run_id not in done]


def progress_table(plan: list[PlannedRun], rows: list[dict]) -> list[dict]:
    """One line per (scenarios, approach): planned vs actually done."""
    done = completed_run_ids(rows)
    table: dict[tuple, dict] = {}
    for p in plan:
        entry = table.setdefault((p.scenario_ids, p.approach),
                                 {"scenarios": "+".join(p.scenario_ids), "approach": p.approach,
                                  "planned": 0, "done": 0})
        entry["planned"] += 1
        entry["done"] += p.run_id in done
    return list(table.values())


def totals(plan: list[PlannedRun]) -> dict:
    return {"automated": sum(p.approach != "Manual" for p in plan),
            "manual": sum(p.approach == "Manual" for p in plan), "total": len(plan)}
