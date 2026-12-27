
"""The experiment plan: which runs, how many, and what is still missing.

Member 3: Experiment planning.

The two hold-out scenarios (S8, S9) are excluded unless explicitly
requested, because their results must not be used to tune the system
before the baseline is frozen.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


KNOWN = ("S1", "S2", "S3", "S4", "S5", "S6", "S7")
HOLDOUT = ("S8", "S9")
ALL_SCENARIOS = KNOWN + HOLDOUT

APPROACHES = ("Baseline", "SentinelOps", "Manual")

DEFAULT_RUNS = {
    "Baseline": 5,
    "SentinelOps": 5,
    "Manual": 3,
}

DEFAULT_RESTRICTED_DIR = Path("data") / "restricted" / "runs"


@dataclass(frozen=True)
class PlannedRun:
    run_id: str
    approach: str
    scenario_ids: tuple
    repetition: int


def run_id_for(approach: str, scenario_ids, repetition: int) -> str:
    """Generate a readable and deterministic run ID."""
    return (
        f"{approach.lower()}-"
        f"{'+'.join(s.lower() for s in scenario_ids)}-"
        f"{repetition:02d}"
    )


def normalise(scenarios) -> list[tuple]:
    """Convert scenario selections into tuples.

    Example:
        ['S1', ['S3', 'S4']]
        becomes:
        [('S1',), ('S3', 'S4')]
    """
    out = []

    for item in scenarios:
        group = (item,) if isinstance(item, str) else tuple(item)

        if (
            not group
            or any(s not in ALL_SCENARIOS for s in group)
            or len(set(group)) != len(group)
        ):
            raise ValueError(f"Bad scenario selection: {item!r}")

        out.append(group)

    return out


def _reserved_run_ids(
    restricted_dir=DEFAULT_RESTRICTED_DIR,
) -> set[str]:
    """Return IDs reserved by existing restricted Chaos Store records."""
    directory = Path(restricted_dir)

    if not directory.exists():
        return set()

    return {
        path.stem
        for path in directory.glob("*.json")
        if path.is_file()
    }


def _allocate_run_id(
    base_id: str,
    csv_ids: set[str],
    reserved_ids: set[str],
) -> str:
    """Preserve completed IDs and avoid reserved IDs without results."""

    # Keep an already recorded run or an unused ID.
    if base_id in csv_ids or base_id not in reserved_ids:
        return base_id

    # The original ID is reserved but has no results row.
    # Find a stable alternative without overwriting old evidence.
    suffix = 1

    while True:
        candidate = f"{base_id}-retry-{suffix:02d}"

        if candidate in csv_ids or candidate not in reserved_ids:
            return candidate

        suffix += 1


def build_plan(
    scenarios=None,
    approaches=APPROACHES,
    runs: dict | None = None,
    include_holdout: bool = False,
    rows: list[dict] | None = None,
    reserved_ids: set[str] | None = None,
) -> list[PlannedRun]:
    """Build an interleaved experiment plan.

    Existing CSV rows determine completed runs.
    Restricted records prevent reuse of previously reserved IDs.

    No experiment files are modified by this function.
    """
    runs = {**DEFAULT_RUNS, **(runs or {})}

    groups = normalise(
        scenarios
        if scenarios is not None
        else (ALL_SCENARIOS if include_holdout else KNOWN)
    )

    if not include_holdout and any(
        s in HOLDOUT for group in groups for s in group
    ):
        raise ValueError(
            "S8 and S9 are hold-out scenarios: "
            "add --include-holdout once the baseline is frozen."
        )

    unknown = [
        approach
        for approach in approaches
        if approach not in APPROACHES
    ]

    if unknown:
        raise ValueError(f"Unknown approach(es): {unknown}")

    csv_ids = completed_run_ids(rows or [])
    reserved_ids = set(reserved_ids or ())

    plan = []

    max_repetitions = max(
        (runs[approach] for approach in approaches),
        default=0,
    )

    for repetition in range(1, max_repetitions + 1):
        for group in groups:
            for approach in approaches:
                if repetition <= runs[approach]:
                    base_id = run_id_for(
                        approach,
                        group,
                        repetition,
                    )

                    run_id = _allocate_run_id(
                        base_id,
                        csv_ids,
                        reserved_ids,
                    )

                    plan.append(
                        PlannedRun(
                            run_id,
                            approach,
                            group,
                            repetition,
                        )
                    )

    return plan


def completed_run_ids(rows: list[dict]) -> set[str]:
    """Return unique run IDs recorded in the results CSV."""
    return {row["run_id"] for row in rows}


def remaining(
    plan: list[PlannedRun],
    rows: list[dict],
) -> list[PlannedRun]:
    """Return planned runs that have no recorded results."""
    done = completed_run_ids(rows)

    return [
        item
        for item in plan
        if item.run_id not in done
    ]


def progress_table(
    plan: list[PlannedRun],
    rows: list[dict],
) -> list[dict]:
    """Return planned and completed counts per scenario and approach."""
    done = completed_run_ids(rows)
    table: dict[tuple, dict] = {}

    for item in plan:
        entry = table.setdefault(
            (item.scenario_ids, item.approach),
            {
                "scenarios": "+".join(item.scenario_ids),
                "approach": item.approach,
                "planned": 0,
                "done": 0,
            },
        )

        entry["planned"] += 1
        entry["done"] += item.run_id in done

    return list(table.values())


def totals(plan: list[PlannedRun]) -> dict:
    """Return automated, manual, and overall planned run counts."""
    return {
        "automated": sum(
            item.approach != "Manual"
            for item in plan
        ),
        "manual": sum(
            item.approach == "Manual"
            for item in plan
        ),
        "total": len(plan),
    }
