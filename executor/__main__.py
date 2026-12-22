"""Operator / manual-recovery entry point. It goes through the SAME Executor, fixed policy,
approval gate and audit log as the automated approaches.

    python -m executor restart_container payment-worker --incident-id <uuid>
    python -m executor restart_container postgres --incident-id <uuid> --approval-id <uuid>
    python -m executor update_approved_config banking-api --incident-id <uuid> --approval-id <uuid> --params "{\"key\": \"x\", \"version\": 1}"
"""
import argparse
import json
import uuid

from executor.executor import execute_fix


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m executor")
    parser.add_argument("action")
    parser.add_argument("target")
    parser.add_argument("--incident-id", default=None, help="UUID of the incident (a new one is made if omitted)")
    parser.add_argument("--approval-id", default=None)
    parser.add_argument("--params", default="{}", help="JSON object")
    args = parser.parse_args()
    result = execute_fix(args.incident_id or str(uuid.uuid4()), args.action, args.target,
                         json.loads(args.params), args.approval_id)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
