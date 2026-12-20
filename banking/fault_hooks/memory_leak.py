import threading

from banking.fault_hooks import state

MB = 1024 * 1024
HARD_MAX_MB = 512  # never exceeded, whatever the stored settings say
CHECK_INTERVAL = 1.0


class MemoryLeaker:
    """
    Grows this process's memory step by step while the memory_leak hook is on,
    stops at a safe maximum, and frees everything when the hook is switched off.
    """

    def __init__(self, interval: float = CHECK_INTERVAL):
        self.interval = interval
        self._blocks: list[bytearray] = []
        self.allocated_mb = 0
        self._limit_recorded = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def tick(self) -> None:
        settings = state.get_effective_state("memory_leak")
        if settings is None:  # off switch: give the memory back
            if self._blocks:
                self._blocks.clear()
            self.allocated_mb = 0
            self._limit_recorded = False
            return

        limit = max(0, min(int(settings.get("max_mb", 0)), HARD_MAX_MB))
        step = max(1, min(int(settings.get("step_mb", 1)), 50))
        if self.allocated_mb < limit:
            grow = min(step, limit - self.allocated_mb)
            self._blocks.append(bytearray(b"\x01") * (grow * MB))  # filled, so really used
            self.allocated_mb += grow
        elif not self._limit_recorded:
            self._limit_recorded = True
            state.record_event("memory_leak", "limit_reached", {"allocated_mb": self.allocated_mb})

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.tick()
            except Exception:
                pass  # a hook must never crash the application

    def start(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="leak-check", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._blocks.clear()
        self.allocated_mb = 0