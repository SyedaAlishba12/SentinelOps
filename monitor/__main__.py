"""python -m monitor [--interval 5] [--once]

Prints every alert as one JSON line. Use it to watch the Monitor while you inject failures
with `docker stop <service>`. Hook the real Supervisor in later via Monitor(on_alert=...).
"""
import argparse
import json
from pathlib import Path

from monitor.runner import Monitor


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m monitor")
    parser.add_argument("--interval", type=float, default=5.0, help="seconds between polls")
    parser.add_argument("--once", action="store_true", help="poll one time and exit")
    parser.add_argument("--log", default="data/alerts.jsonl", help="also append alerts to this file")
    args = parser.parse_args()

    log_path = Path(args.log)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    def on_alert(alert: dict) -> None:
        line = json.dumps(alert)
        print(line, flush=True)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    monitor = Monitor(on_alert, interval=args.interval)
    print(f"Monitor started (interval {args.interval}s). Ctrl+C to stop.", flush=True)
    try:
        monitor.run(max_polls=1 if args.once else None)
    except KeyboardInterrupt:
        print("Monitor stopped.")


if __name__ == "__main__":
    main()
