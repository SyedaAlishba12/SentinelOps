"""Cross-process lock for the Executor (Member 3) - simple, portable, no third-party package.

Why this exists: only one recovery action may touch Docker at a time, also when two programs
(for example the experiment runner and the dashboard) each have their own Executor. The
`filelock` package was used first, but its newest releases behave differently on Windows and let
a second holder in. This lock relies only on one operation every operating system makes atomic:
creating a file that must not exist yet (O_CREAT | O_EXCL).

  acquire  create the lock file (it holds the owner's process id and a random token)
  release  delete it - but only if it still carries OUR token
  stale    a lock file older than `stale_seconds` (left behind by a crashed program) is taken over;
           that can only ever delay an action, never run two at once

If the lock cannot be obtained within the timeout, acquire() returns False and the Executor
refuses the action (LOCK_TIMEOUT) - it never proceeds without the lock.
"""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

STALE_SECONDS = 300.0        # longer than the slowest action (a compose redeploy times out at 180 s)
POLL_SECONDS = 0.05
GUARD_STALE_SECONDS = 30.0   # the takeover guard lives for milliseconds; older means its owner crashed


class ProcessLock:
    def __init__(self, path: str | os.PathLike, stale_seconds: float = STALE_SECONDS,
                 clock=time.monotonic, sleep=time.sleep):
        self.path = Path(path)
        self.stale_seconds = stale_seconds
        self._clock, self._sleep = clock, sleep
        self._token: str | None = None
        self.path.parent.mkdir(parents=True, exist_ok=True)

    # -- public -------------------------------------------------------
    def acquire(self, timeout: float) -> bool:
        deadline = self._clock() + max(0.0, timeout)
        while True:
            if self._try_create():
                return True
            self._remove_if_stale()
            if self._clock() >= deadline:
                return False
            self._sleep(POLL_SECONDS)

    def release(self) -> None:
        token, self._token = self._token, None
        if token is None:
            return
        for attempt in range(20):                      # Windows: a virus scanner may hold the file briefly
            try:
                if self._read().get("token") != token:
                    return                              # someone took over a stale lock; not ours to delete
                self.path.unlink()
                return
            except FileNotFoundError:
                return
            except PermissionError:
                self._sleep(0.05)

    @property
    def held(self) -> bool:
        return self._token is not None

    # -- internals ----------------------------------------------------
    def _try_create(self) -> bool:
        token = uuid.uuid4().hex
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except (FileExistsError, PermissionError):      # PermissionError: Windows "delete pending"
            return False
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"pid": os.getpid(), "token": token}, fh)
        except OSError:
            self._discard()
            return False
        self._token = token
        return True

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (ValueError, UnicodeDecodeError):
            return {}                                   # half-written or damaged: treated as unknown owner

    def _remove_if_stale(self) -> None:
        """Take over a lock left behind by a crashed program.

        Several waiters may notice the same stale file at once. Taking it over under a small guard
        file means only ONE of them checks-and-deletes at a time, and that check is repeated inside
        the guard - so nobody can delete a lock that another waiter has just created.
        """
        if not self._is_stale(self.path):
            return
        guard = self.path.with_name(self.path.name + ".takeover")
        try:
            fd = os.open(guard, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except (FileExistsError, PermissionError):
            if self._is_stale(guard, GUARD_STALE_SECONDS):       # a waiter crashed mid-takeover
                self._unlink(guard)
            return
        os.close(fd)
        try:
            if self._is_stale(self.path):                        # look again, now that we are alone
                self._unlink(self.path)
        finally:
            self._unlink(guard)

    def _is_stale(self, path: Path, limit: float | None = None) -> bool:
        try:
            return time.time() - path.stat().st_mtime >= (self.stale_seconds if limit is None else limit)
        except OSError:
            return False

    @staticmethod
    def _unlink(path: Path) -> None:
        try:
            path.unlink()
        except OSError:
            pass

    def _discard(self) -> None:
        self._unlink(self.path)

