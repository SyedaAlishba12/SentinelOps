# Experiment summary

Incident-level rates use individual recorded rows.

A fully successful run requires confirmed recovery for every recorded incident in that run.

A run is escalated if any of its incidents escalated. Success and escalation are independent.

Means use rows with available values (n shown). Null values are excluded from means, not estimated. Failed and escalated runs remain in the rates. Hold-out scenarios are reported separately.

## Known scenarios

| Scenario | Approach | Runs | Run success | Run escalated | Incident success | Incident escalated | Detect s (n) | Total recovery s (n) | Excl. approval s (n) | Diagnosis acc. (n) | Tool calls | Retries |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| S1 | Manual | 1 | 100% | 0% | 100% | 0% | 9.4 (1) | 706.6 (1) | 706.6 (1) | 100% (1) | n/a | n/a |
| S1 | Baseline | 5 | 100% | 0% | 100% | 0% | 8.3 (5) | 31.0 (5) | 31.0 (5) | n/a (0) | n/a | 0.0 |
| S1 | SentinelOps | 5 | 100% | 0% | 100% | 0% | 8.5 (5) | 43.1 (5) | 43.1 (5) | 100% (5) | 1.8 | 0.0 |
| S2 | Baseline | 5 | 100% | 40% | 100% | 29% | 12.8 (7) | 42.6 (7) | 38.6 (7) | n/a (0) | n/a | 0.0 |
| S2 | SentinelOps | 5 | 100% | 0% | 100% | 0% | 12.0 (6) | 55.0 (6) | 49.4 (6) | 100% (5) | 2.5 | 0.0 |
| S3 | Baseline | 5 | 100% | 0% | 100% | 0% | 7.9 (5) | 30.0 (5) | 30.0 (5) | n/a (0) | n/a | 0.0 |
| S3 | SentinelOps | 5 | 100% | 0% | 100% | 0% | 18.3 (6) | 89.9 (6) | 89.9 (6) | 100% (5) | 1.2 | 0.0 |
| S4 | Baseline | 5 | 100% | 0% | 100% | 0% | 8.7 (5) | 31.2 (5) | 31.2 (5) | n/a (0) | n/a | 0.0 |
| S4 | SentinelOps | 5 | 100% | 0% | 100% | 0% | 7.9 (5) | 54.2 (5) | 54.2 (5) | 100% (5) | 3.0 | 0.0 |
| S5 | Baseline | 5 | 0% | 100% | 7% | 67% | 51.6 (15) | 134.8 (1) | 134.8 (1) | n/a (0) | n/a | 0.0 |
| S5 | SentinelOps | 5 | 0% | 60% | 68% | 36% | 214.1 (25) | 296.2 (17) | 235.6 (17) | 100% (4) | 4.3 | 0.0 |
| S6 | Baseline | 5 | 100% | 0% | 100% | 0% | 37.4 (5) | 59.2 (5) | 59.2 (5) | n/a (0) | n/a | 0.0 |
| S6 | SentinelOps | 5 | 80% | 20% | 80% | 20% | 35.0 (5) | 84.0 (4) | 84.0 (4) | 80% (5) | 4.4 | 0.0 |
| S7 | Baseline | 5 | 100% | 0% | 100% | 0% | 31.4 (5) | 117.5 (5) | 111.8 (5) | n/a (0) | n/a | 0.0 |
| S7 | SentinelOps | 5 | 60% | 0% | 60% | 0% | 31.8 (5) | 138.9 (3) | 133.6 (3) | 100% (5) | 1.8 | 0.0 |

## Hold-out scenarios

| Scenario | Approach | Runs | Run success | Run escalated | Incident success | Incident escalated | Detect s (n) | Total recovery s (n) | Excl. approval s (n) | Diagnosis acc. (n) | Tool calls | Retries |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| S8 | Baseline | 5 | 0% | 100% | 0% | 100% | 19.9 (5) | n/a (0) | n/a (0) | n/a (0) | n/a | 0.0 |
| S8 | SentinelOps | 5 | 0% | 0% | 0% | 0% | 19.0 (5) | n/a (0) | n/a (0) | 100% (5) | 5.2 | 0.0 |
| S9 | Baseline | 5 | 20% | 100% | 20% | 100% | 149.5 (5) | 458.1 (1) | 458.1 (1) | n/a (0) | n/a | 0.0 |
| S9 | SentinelOps | 5 | 0% | 0% | 0% | 0% | 122.6 (5) | n/a (0) | n/a (0) | 100% (5) | 3.2 | 0.0 |
