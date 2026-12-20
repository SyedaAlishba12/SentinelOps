"""Send many requests at the same time to the banking API and count the results."""
import threading
import time
from collections import Counter

import httpx

URL = "http://127.0.0.1:8000/health"
THREADS = 10
SECONDS = 5


def main() -> None:
    counts: Counter = Counter()
    lock = threading.Lock()
    stop_at = time.time() + SECONDS

    def worker() -> None:
        with httpx.Client(timeout=10) as client:
            while time.time() < stop_at:
                try:
                    result = client.get(URL).status_code
                except httpx.HTTPError:
                    result = "error"
                with lock:
                    counts[result] += 1

    threads = [threading.Thread(target=worker) for _ in range(THREADS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    total = sum(counts.values())
    busy = counts.get(503, 0)
    print(f"Results: {dict(counts)}")
    print(f"Requests: {total}, rejected (503): {busy} ({100 * busy / max(total, 1):.0f}%)")


if __name__ == "__main__":
    main()