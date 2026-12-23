# Experiment runbook (Member 3)

How to go from a working stack to the 117 measured runs and the report. Run everything from the repo root
in the activated virtual environment (PowerShell). **Never** run `docker compose down -v`.

## 0. One-time setup
1. `.env` has the lines from `infrastructure/env.infrastructure.example` (database, ports, `API_PROBE_USER`,
   `API_PROBE_PASSWORD`, `TRAFFIC_CLIENTS`, `APPROVAL_SERVICE_URL`, `SENTINELOPS_WORKFLOW_ENTRY`). `.env` is never committed.
2. `docker compose --env-file .env -f infrastructure/docker-compose.yml up -d --build`
3. `python -m banking.seed` (creates the demo users and the two test accounts)
4. `powershell -ExecutionPolicy Bypass -File infrastructure/build_release_1_1_0.ps1` (builds the bad image, changes nothing running)
5. Start Member 1's approval API in its own terminal (`python -m supervisor.run_approval_api`). Stop `python -m monitor`:
   the harness runs its own Monitor.
6. `python -m experiments check`. Every line must be `[ OK ]` before you go on (`[NOTE]` is fine).

## 1. Calibrate (not measured, nothing goes to results.csv)
Goal: thresholds and fault strengths that work on THIS machine, decided once.

```
python -m experiments calibrate idle                 # healthy system + traffic, about 2 minutes
python -m experiments calibrate scenario S1          # repeat for S2 ... S7 (known scenarios only)
```
* `idle` must end with "No warnings". If CPU or error-rate peaks come close to a threshold, lower `TRAFFIC_CLIENTS`
  (or raise `TRAFFIC_THINK_SECONDS`) and run it again.
* Each `scenario` check must show `expected symptom seen: True` and `reset ok: True`. If S5 (CPU) or S6 (memory)
  is not detected, strengthen the fault in `chaos/scenarios.py` (S5 `threads`, S6 `max_mb`, at most 512 and well below
  the container limit) and check again. Change the fault, not the thresholds, unless idle showed a false alarm.
* **Do not tune on S8 or S9.** They are the hold-out set. If you want to confirm the pipeline works, add
  `--include-holdout` once, then leave their parameters alone. Reports are saved in `data/calibration/`.

## 2. Freeze
`python -m experiments freeze` writes `experiments/frozen_config.json` (thresholds, poll interval, approval delay, fault
strengths, traffic). Commit that file. From now on `run` refuses to start if any of it changed. If you must change something,
the runs already done are no longer comparable: say so in the report and redo them.

## 3. Run the automated approaches (known scenarios first)
```
python -m experiments status
python -m experiments run --approach Baseline
python -m experiments run --approach SentinelOps
```
* One command does all 5 repetitions of S1-S7 (interleaved), skips runs already in `experiments/results.csv`,
  and can be stopped (Ctrl+C) and started again.
* Combined failures: `python -m experiments run --approach SentinelOps --combo S3,S4 --repeat 5`
  (S5 can be added to any fault; two faults on one service are refused).
* If it stops with a message, read it: a failed reset means the system must be reset by hand
  (`python -m chaos reset`) before anything else runs; the rows already written stay in the file.
* Keep failed and escalated runs. Never delete or edit rows; the report counts them.
* Back up `experiments/results.csv` after each batch (copy it to `experiments/backups/`). It is committed; `data/` is not.

## 4. Manual runs (3 per scenario)
`python -m experiments run --approach Manual`. The operator sees only the alert, investigates with the same read-only tools,
types the root cause and the action they will request, carries it out through the Executor and the normal approval gate,
then types `done` or `escalate`. The operator must not see `chaos/` or this runbook's calibration notes during a run.
A different person than the one who injects should operate, if the team can arrange it.

## 5. Hold-out evaluation (week 7, after the baseline is frozen)
```
python -m experiments run --approach Baseline --scenarios S8 S9 --include-holdout
python -m experiments run --approach SentinelOps --scenarios S8 S9 --include-holdout
python -m experiments run --approach Manual --scenarios S8 S9 --include-holdout
```
No parameter changes between known and hold-out runs. S8 is expected to end in a correct diagnosis and escalation.

## 6. Report
`python -m experiments report --charts` writes `experiments/summary.csv`, `experiments/summary.md` and
`experiments/charts/*.png` (charts need `pip install matplotlib`). Numbers are means over rows that have a value, with the
count shown; nothing is estimated. If fewer runs than planned were completed, report the real numbers.

## What the harness guarantees (for the write-up)
* Agents only see alerts and read-only diagnostic output; scenario names and expected causes live in `chaos/scenarios.py` and
  `data/restricted/`, and `root_cause_actual` is written only after the run finished and the system was reset.
* Every approach gets the same traffic, thresholds, polling, approval delay (scripted approver: fixed 5 s) and time limit.
* Recovery is confirmed only when the Monitor closes the incident AND a health check of that service passes.
* The scripted approver approves only the current run's incidents, once each, and never executes anything itself.
