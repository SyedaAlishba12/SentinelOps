"""Load generator (Member 3) - applies CPU load to the banking API from outside.

Used by the CPU scenario and by combined runs ("slow query while the API is under load").
It runs as its OWN process (`python -m chaos.load ...`) so the load keeps running after
`inject` returns, and it stops by itself:
  * when its stop file appears (reset writes it), or
  * when the deadline passes (safety net: it can never run forever, max 1 hour).

Safety rules:
  * only talks to this machine (127.0.0.1 / localhost) over plain http
  * at most 32 threads, at most 3600 seconds
  * plain GET requests with no special headers and no scenario words anywhere
"""
from __future__ import annotations

import argparse
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

MAX_THREADS = 32
MAX_SECONDS = 3600
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}
PATH_PATTERN = re.compile(r"/[A-Za-z0-9/_.\-]{0,63}")


def validate_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "http" or parsed.hostname not in ALLOWED_HOSTS:
        raise ValueError("Load can only be sent to this machine over http.")
    return url


def validate_path(path: str) -> str:
    if not PATH_PATTERN.fullmatch(path or "") or ".." in path:
        raise ValueError("Invalid request path.")
    return path


def run_load(url: str, threads: int, seconds: float, stop_file: str | Path, *,
             request_timeout: float = 5.0, opener=urllib.request.urlopen,
             clock=time.monotonic, poll: float = 0.25) -> dict:
    """Send requests until the stop file exists or `seconds` have passed. Returns request counts."""
    validate_url(url)
    threads = max(1, min(int(threads), MAX_THREADS))
    seconds = max(1.0, min(float(seconds), MAX_SECONDS))
    stop_file = Path(stop_file)
    stop = threading.Event()
    counts = {"requests": 0, "errors": 0}
    lock = threading.Lock()

    def worker() -> None:
        while not stop.is_set():
            try:
                with opener(url, timeout=request_timeout) as response:
                    response.read(64)
                failed = False
            except (urllib.error.URLError, OSError, TimeoutError):
                failed = True
                stop.wait(0.05)               # do not spin when the target is down
            with lock:
                counts["requests"] += 1
                counts["errors"] += failed

    pool = [threading.Thread(target=worker, daemon=True) for _ in range(threads)]
    for thread in pool:
        thread.start()
    deadline = clock() + seconds
    while clock() < deadline and not stop_file.exists():
        stop.wait(poll)
    stop.set()
    for thread in pool:
        thread.join(timeout=request_timeout + 1)
    return {**counts, "threads": threads}


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="python -m chaos.load")
    parser.add_argument("--url", required=True)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--seconds", type=float, default=900)
    parser.add_argument("--stop-file", required=True)
    args = parser.parse_args(argv)
    run_load(args.url, args.threads, args.seconds, args.stop_file)


if __name__ == "__main__":
    main()
