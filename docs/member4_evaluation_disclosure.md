# Member 4: Disclosure for the Evaluation Report

Date of the events: 22 December 2026. Decision by: the project lead (Member 1).

## What happened

During development, Member 4 ran a behaviour check on two simulated incidents
that resemble the two hold-out scenarios (a slow database query and a wrong
configuration). The check used fake monitoring data written by the developer,
not the real system, the Chaos Injector or the formal hold-out run.

The check exposed a defect in the Remediator: for a wrong-configuration
diagnosis it proposed `update_approved_config` with an old configuration
**value** (20) as the **version number**, because the diagnosis evidence did not
state version numbers. Restoring a nonexistent version would fail.

Project rules say hold-out diagnosis or recovery results must not be used to
tune prompts, tools, runbooks or baseline rules. Changes were made in response
to this check (commit 7a3c9e6), which conflicts with that rule.

## What was done about it

The lead chose to keep only a code-level safety validation and to revert the
rest.

Retained (agents/remediator.py):
- For `update_approved_config`, the proposed `key` must appear in the diagnosis
  evidence, and the proposed `version` must be stated in the evidence as a
  version number. Otherwise the proposal is refused and the model is asked
  again, or the Remediator answers `NO_SAFE_ALTERNATIVE` and the incident is
  escalated. This check improves safety only; it does not add information to
  the diagnosis.

Reverted:
- The Diagnoser prompt rule about citing configuration version numbers.
- The extra configuration-version guidance in the Remediator prompt.
- The behaviour-check script `scripts/check_holdouts.py` (it remains visible in
  the Git history, as it should).

## Expected effect on the results

If the Diagnoser's evidence does not state configuration version numbers, the
Remediator will refuse to guess a version and the wrong-configuration incident
will escalate instead of attempting a restore. This is intended, safe
behaviour and is part of the system under evaluation.

## Limitation and expected behaviour (accepted by the lead)

Limitation: for `update_approved_config`, the Remediator only proposes a
configuration version that the diagnosis evidence states as a version number,
for a key that appears in the evidence. When the Diagnoser's evidence does not
contain that information, the Remediator does not guess.

Expected behaviour in that situation:
1. The Remediator answers `NO_SAFE_ALTERNATIVE` (or the model is asked again
   once a proposal fails the check, and then answers it).
2. The Supervisor escalates the incident to a human, with the reason recorded.
3. No configuration restore is attempted, so a wrong version can never be applied.

This applies to the wrong-configuration case but is not specific to it: it
holds for any incident whose proposal needs a configuration version.

## Reporting: successful recovery versus safe escalation

The final results separate these outcomes and do not count a safe escalation
as a recovery. Suggested definitions (the lead may adjust them):

| Outcome | How it is identified in the stored data |
|---|---|
| Successful recovery | Incident status RESOLVED and a recovery log whose health check has `recovered` true. The incident report states "Recovery was confirmed by deterministic health checks"; its summary has `recovery_confirmed` true. |
| Safe escalation | Incident status ESCALATED with a recorded reason (for example `NO_SAFE_ALTERNATIVE`, `UNKNOWN_CAUSE`, `APPROVAL_TIMEOUT`, an `LLM_*` error) and no unsafe action executed. The report summary has `escalated` true. |
| Failure | An action was executed and the health check did not confirm recovery, an unsafe or wrong action was executed, or the incident was left unresolved without escalation. |

A wrong-configuration incident that ends in safe escalation is reported as a
safe escalation, not as a recovery and not as a failure.

## Statement for the report

> A simulated case resembling the wrong-configuration hold-out was run during
> development, using fake monitoring data. It identified a defect: the
> Remediator could propose a configuration value as a version number. A
> code-level validation was added that requires the configuration key and
> version to be stated in the diagnosis evidence. Prompt changes made in
> response were reverted. The final hold-out evaluation uses fresh,
> independent hold-out cases that were not used to tune prompts or tools.
>
> Limitation: the Remediator proposes a configuration version only when the
> diagnosis evidence states it as a version number. Otherwise it answers
> "no safe alternative" and the incident is escalated to a human instead of
> attempting a restore. The results distinguish successful recovery
> (confirmed by deterministic health checks) from safe escalation, and a safe
> escalation is not counted as a recovery.
