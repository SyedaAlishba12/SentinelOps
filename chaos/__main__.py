"""Manual control while developing:

    python -m chaos list
    python -m chaos inject S4            (several ids = a combined failure:  inject S3 S4)
    python -m chaos status
    python -m chaos reset
"""
import argparse
import json

from chaos import injector


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m chaos")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    sub.add_parser("status")
    inj = sub.add_parser("inject")
    inj.add_argument("scenario_ids", nargs="+")
    inj.add_argument("--run-id")
    rst = sub.add_parser("reset")
    rst.add_argument("--run-id")
    args = parser.parse_args()

    if args.cmd == "list":
        result = injector.list_scenarios()
    elif args.cmd == "status":
        result = injector.chaos_status()
    elif args.cmd == "inject":
        result = injector.inject_failure(args.scenario_ids, args.run_id)
    else:
        result = injector.reset_failure(args.run_id)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
