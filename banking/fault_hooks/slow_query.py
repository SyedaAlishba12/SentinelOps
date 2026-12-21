import time

from banking.fault_hooks import state

HARD_MAX_DELAY_MS = 10_000  # never exceeded, whatever the stored settings say


def apply_query_delay(query_name: str) -> None:
    """Add the configured delay if the slow_query hook is on for this query."""
    settings = state.get_effective_state("slow_query")
    if settings is None or settings.get("query") != query_name:
        return
    delay_ms = max(0, min(int(settings.get("delay_ms", 0)), HARD_MAX_DELAY_MS))
    time.sleep(delay_ms / 1000)