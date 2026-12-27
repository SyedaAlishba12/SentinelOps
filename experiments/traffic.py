"""Background "customer" traffic for experiment runs (Member 3).

Three of the failure scenarios only show up on real, logged-in requests (a bad release breaks every
authenticated call, a slow query delays one endpoint, a too-small concurrency limit rejects parallel
requests), and Member 2's document asks for about 10 clients. This module runs that traffic in a
SEPARATE process, the same for every approach and every scenario, from before the warm-up until the
system is healthy again after the reset.

Safe by construction: it talks only to this machine (127.0.0.1 / localhost), uses only GET requests
plus the login POST, at most 32 clients for at most two hours, always stops on a stop file or its
deadline, and the fake demo user's password is read from the environment - never from the command line.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from monitor import env

MAX_CLIENTS, MAX_SECONDS = 32, 7200
PATHS = ("/accounts", "/transactions")


def _local(url: str) -> bool:
    return url.startswith("http://127.0.0.1:") or url.startswith("http://localhost:")


def run_traffic(base_url: str, username: str, password: str, clients: int, seconds: float,
                stop_file, think: float = 1.0, timeout: float = 5.0, opener=urllib.request.urlopen) -> dict:
    if not _local(base_url):
        raise ValueError("Traffic may only be sent to this machine.")
    clients = max(1, min(int(clients), MAX_CLIENTS))
    deadline = time.monotonic() + max(1.0, min(float(seconds), MAX_SECONDS))
    stop_file = Path(stop_file)
    counts = {"requests": 0, "errors": 0}
    lock = threading.Lock()

    def finished() -> bool:
        return time.monotonic() >= deadline or stop_file.exists()

    def call(method, path, body=None, token=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(base_url.rstrip("/") + path, data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with opener(request, timeout=timeout) as response:
                payload = response.read(65536)
                return response.status, payload
        except urllib.error.HTTPError as exc:
            return exc.code, b""
        except (urllib.error.URLError, OSError, TimeoutError):
            return None, b""

    def client() -> None:
        token = None
        while not finished():
            if token is None:
                status, payload = call("POST", "/login", {"username": username, "password": password})
                with lock:
                    counts["requests"] += 1
                    counts["errors"] += status != 200
                if status == 200:
                    try:
                        token = json.loads(payload).get("access_token")
                    except ValueError:
                        token = None
                if token is None:
                    _pause(2.0)
                    continue
            for path in PATHS:
                if finished():
                    return
                status, _ = call("GET", path, token=token)
                with lock:
                    counts["requests"] += 1
                    counts["errors"] += status != 200
                if status == 401:
                    token = None
                    break
            _pause(think * random.uniform(0.5, 1.5))

    def _pause(seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end and not finished():
            time.sleep(min(0.1, max(0.0, end - time.monotonic())))

    threads = [threading.Thread(target=client, daemon=True) for _ in range(clients)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return {"clients": clients, **counts}


class TrafficController:
    """Starts / stops the separate traffic process (same pattern as the CPU load process)."""

    def __init__(self, directory: str | os.PathLike, spawn=subprocess.Popen, python: str = sys.executable,
                 environ=None, clients: int | None = None, seconds: int = 3600):
        self.dir = Path(directory) / "traffic"
        self.dir.mkdir(parents=True, exist_ok=True)
        self._spawn, self._python, self._environ = spawn, python, environ if environ is not None else os.environ
        self.clients = clients if clients is not None else int(self._environ.get("TRAFFIC_CLIENTS", 10))
        self.seconds = seconds

    def start(self, run_id: str) -> dict:
        user, password = self._environ.get("API_PROBE_USER"), self._environ.get("API_PROBE_PASSWORD")
        if not (user and password):
            raise RuntimeError("Set API_PROBE_USER and API_PROBE_PASSWORD (the fake demo user) first.")
        stop_file = self.dir / f"{run_id}.stop"
        if stop_file.exists():
            stop_file.unlink()
        port = env.host_port("API_HOST_PORT", 8000)
        command = [self._python, "-m", "experiments.traffic", "--port", str(port), "--clients", str(self.clients),
                   "--seconds", str(self.seconds), "--stop-file", str(stop_file)]
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:
            proc = self._spawn(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               shell=False, creationflags=flags, env={**os.environ, **self._environ})
        except OSError:
            raise RuntimeError("The traffic process could not be started.") from None
        return {"stop_file": str(stop_file), "pid": getattr(proc, "pid", None)}

    def stop(self, state: dict) -> None:
        Path(state["stop_file"]).write_text("stop", encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m experiments.traffic")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--clients", type=int, default=10)
    parser.add_argument("--seconds", type=int, default=3600)
    parser.add_argument("--stop-file", required=True)
    parser.add_argument("--think", type=float, default=float(os.environ.get("TRAFFIC_THINK_SECONDS", 1.0)))
    args = parser.parse_args(argv)
    user, password = os.environ.get("API_PROBE_USER"), os.environ.get("API_PROBE_PASSWORD")
    if not (user and password):
        return 2
    run_traffic(f"http://127.0.0.1:{args.port}", user, password, args.clients, args.seconds, args.stop_file, args.think)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
