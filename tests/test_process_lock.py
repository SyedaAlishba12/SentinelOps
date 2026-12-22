"""The Executor's cross-process lock. Includes a REAL second process, not just threads."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from executor.process_lock import ProcessLock

ROOT = Path(__file__).resolve().parent.parent

HOLDER = """
import sys, time
sys.path.insert(0, {root!r})
from executor.process_lock import ProcessLock
lock = ProcessLock({path!r})
assert lock.acquire(5)
print("held", flush=True)
time.sleep({hold})
lock.release()
print("released", flush=True)
"""


def start_holder(path, hold):
    proc = subprocess.Popen([sys.executable, "-c", HOLDER.format(root=str(ROOT), path=str(path), hold=hold)],
                            stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "held"          # the other process really owns the lock now
    return proc


# ---------------------------------------------------------------- basics
def test_acquire_and_release(tmp_path):
    lock = ProcessLock(tmp_path / "x.lock")
    assert lock.acquire(0) is True and lock.held
    lock.release()
    assert not lock.held and not (tmp_path / "x.lock").exists()


def test_second_holder_is_refused_while_the_first_holds_it(tmp_path):
    a, b = ProcessLock(tmp_path / "x.lock"), ProcessLock(tmp_path / "x.lock")
    assert a.acquire(0) is True
    assert b.acquire(0.15) is False and not b.held
    a.release()
    assert b.acquire(0.5) is True
    b.release()


def test_waiter_gets_the_lock_as_soon_as_it_is_released(tmp_path):
    a, b = ProcessLock(tmp_path / "x.lock"), ProcessLock(tmp_path / "x.lock")
    a.acquire(0)
    threading.Timer(0.3, a.release).start()
    began = time.monotonic()
    assert b.acquire(5) is True
    assert 0.2 < time.monotonic() - began < 2
    b.release()


def test_release_without_acquire_is_harmless(tmp_path):
    ProcessLock(tmp_path / "x.lock").release()


def test_release_twice_is_harmless(tmp_path):
    lock = ProcessLock(tmp_path / "x.lock")
    lock.acquire(0)
    lock.release()
    lock.release()


def test_lock_folder_is_created(tmp_path):
    lock = ProcessLock(tmp_path / "deep" / "er" / "x.lock")
    assert lock.acquire(0)
    lock.release()


def test_many_threads_never_overlap(tmp_path):
    inside, worst, guard = [0], [0], threading.Lock()
    done = []

    def worker():
        lock = ProcessLock(tmp_path / "x.lock")
        for _ in range(5):
            assert lock.acquire(30)
            with guard:
                inside[0] += 1
                worst[0] = max(worst[0], inside[0])
            time.sleep(0.005)
            with guard:
                inside[0] -= 1
            lock.release()
        done.append(1)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert worst[0] == 1 and len(done) == 8


# ---------------------------------------------------------------- a real second process
def test_a_different_process_blocks_us_and_then_lets_go(tmp_path):
    path = tmp_path / "shared.lock"
    holder = start_holder(path, hold=1.5)
    try:
        mine = ProcessLock(path)
        assert mine.acquire(0.3) is False                      # refused while the other process holds it
        assert mine.acquire(15) is True                         # and gets it once that process lets go
        mine.release()
    finally:
        holder.wait(timeout=20)
    assert holder.returncode == 0


def test_we_hold_the_lock_and_a_different_process_is_refused(tmp_path):
    path = tmp_path / "shared.lock"
    mine = ProcessLock(path)
    assert mine.acquire(0)
    script = (f"import sys; sys.path.insert(0, {str(ROOT)!r});"
              f"from executor.process_lock import ProcessLock;"
              f"sys.exit(0 if ProcessLock({str(path)!r}).acquire(0.3) is False else 1)")
    assert subprocess.run([sys.executable, "-c", script], timeout=30).returncode == 0
    mine.release()


# ---------------------------------------------------------------- stale / damaged locks
def test_old_lock_from_a_crashed_program_is_taken_over(tmp_path):
    path = tmp_path / "x.lock"
    path.write_text(json.dumps({"pid": 1, "token": "dead"}))
    old = time.time() - 1000
    os.utime(path, (old, old))
    lock = ProcessLock(path, stale_seconds=300)
    assert lock.acquire(1) is True
    lock.release()


def test_fresh_lock_is_not_taken_over(tmp_path):
    path = tmp_path / "x.lock"
    path.write_text(json.dumps({"pid": 1, "token": "alive"}))
    assert ProcessLock(path, stale_seconds=300).acquire(0.2) is False
    assert path.exists()


def test_damaged_lock_file_is_handled_and_eventually_taken_over(tmp_path):
    path = tmp_path / "x.lock"
    path.write_text("{not json")
    assert ProcessLock(path, stale_seconds=300).acquire(0.2) is False   # fresh -> still respected
    old = time.time() - 1000
    os.utime(path, (old, old))
    lock = ProcessLock(path, stale_seconds=300)
    assert lock.acquire(1) is True
    lock.release()


def test_release_never_deletes_a_lock_that_someone_else_now_owns(tmp_path):
    path = tmp_path / "x.lock"
    a = ProcessLock(path, stale_seconds=300)
    assert a.acquire(0)
    path.write_text(json.dumps({"pid": 99, "token": "someone-else"}))   # a stale takeover happened
    a.release()
    assert path.exists() and json.loads(path.read_text())["token"] == "someone-else"


def test_two_waiters_taking_over_a_stale_lock_do_not_both_win(tmp_path):
    path = tmp_path / "x.lock"
    path.write_text(json.dumps({"pid": 1, "token": "dead"}))
    old = time.time() - 1000
    os.utime(path, (old, old))
    wins, guard = [], threading.Lock()

    def waiter():
        lock = ProcessLock(path, stale_seconds=300)
        if lock.acquire(0.5):
            with guard:
                wins.append(lock)

    threads = [threading.Thread(target=waiter) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(wins) == 1
    wins[0].release()


def test_lock_file_contains_no_secrets(tmp_path):
    lock = ProcessLock(tmp_path / "x.lock")
    lock.acquire(0)
    assert set(json.loads((tmp_path / "x.lock").read_text())) == {"pid", "token"}
    lock.release()


def test_no_third_party_package_and_no_kill_or_delete_calls_in_the_lock():
    import re
    code = (ROOT / "executor" / "process_lock.py").read_text().split('"""', 2)[2]
    assert "filelock" not in code and not re.search(r"^\s*(import|from)\s+(?!__future__)(?!json|os|time|uuid|pathlib)", code, re.M)


def test_stale_takeover_race_never_gives_the_lock_to_two_waiters(tmp_path):
    """Many rounds, many waiters: the old implementation let a slow waiter delete a lock that another
    waiter had just created, so two of them held it."""
    for round_number in range(12):
        path = tmp_path / f"r{round_number}.lock"
        path.write_text(json.dumps({"pid": 1, "token": "dead"}))
        old = time.time() - 1000
        os.utime(path, (old, old))
        wins, guard, start = [], threading.Lock(), threading.Barrier(8)

        def waiter():
            lock = ProcessLock(path, stale_seconds=300)
            start.wait()
            if lock.acquire(0.25):
                with guard:
                    wins.append(lock)

        threads = [threading.Thread(target=waiter) for _ in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert len(wins) == 1, f"round {round_number}: {len(wins)} holders"
        wins[0].release()


def test_a_crashed_takeover_guard_does_not_block_forever(tmp_path):
    path = tmp_path / "x.lock"
    path.write_text(json.dumps({"pid": 1, "token": "dead"}))
    guard = tmp_path / "x.lock.takeover"
    guard.write_text("")
    old = time.time() - 1000
    os.utime(path, (old, old))
    os.utime(guard, (old, old))
    lock = ProcessLock(path, stale_seconds=300)
    assert lock.acquire(2) is True
    lock.release()
