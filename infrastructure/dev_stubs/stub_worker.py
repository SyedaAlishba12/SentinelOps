"""DEV STUB for payment-worker: prints a heartbeat so logs show activity."""
import time

if __name__ == "__main__":
    n = 0
    while True:
        n += 1
        print(f"stub-worker heartbeat {n}: no pending transfers", flush=True)
        time.sleep(5)
