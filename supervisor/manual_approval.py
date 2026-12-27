"""Create a manual recovery approval request through the Supervisor."""

import argparse
import json
import sys

from contracts.enums import RecoveryAction, ServiceName
from contracts.schemas import Alert, RemediationProposal
from sentinel_database import get_incident
from supervisor.approval_graph import start_approval_graph
from supervisor.state import create_initial_state


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Request approval for a manual recovery action."
    )

    parser.add_argument("--incident-id", required=True)

    parser.add_argument(
        "--action",
        required=True,
        choices=[action.value for action in RecoveryAction],
    )

    parser.add_argument(
        "--target",
        required=True,
        choices=[service.value for service in ServiceName],
    )

    parser.add_argument("--params", default="{}")

    args = parser.parse_args()

    try:
        parameters = json.loads(args.params)

        if not isinstance(parameters, dict):
            raise ValueError("Parameters must be a JSON object.")

        incident = get_incident(args.incident_id)

        if incident is None:
            raise ValueError("Incident not found in the database.")

        alert = Alert.model_validate(incident["alert"])

        proposal = RemediationProposal(
            incident_id=alert.incident_id,
            action=RecoveryAction(args.action),
            target=ServiceName(args.target),
            parameters=parameters,
            reason="Recovery action selected by the manual operator.",
            advisory_risk="manual",
            expected_side_effects=[],
        )

        state = create_initial_state(alert)
        state["proposal"] = proposal

        result = start_approval_graph(state)

        approval = result.get("approval")

        if approval is not None:
            print(f"Incident ID: {alert.incident_id}")
            print(f"Approval ID: {approval.approval_id}")
            print("Approval request submitted.")
            print("Review the request in the Approval Center.")
            return 0

        status = result.get("status")
        status = getattr(status, "value", status)

        if status == "RECOVERING":
            print("Policy allows this action without approval.")
            print("Use the Executor to perform the action.")
            return 0

        print("Action was not approved by the policy.")

        for error in result.get("errors", []):
            print(error)

        return 1

    except (ValueError, KeyError) as exc:
        print(f"Request failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())