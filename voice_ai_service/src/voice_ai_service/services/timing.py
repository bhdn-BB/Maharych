"""Per-request stage timings for latency measurement.

``start_timings()`` opens a fresh dict for the current request; ``stage(name)``
adds the elapsed milliseconds of its block to it (repeated names accumulate).
Outside a request ``stage`` is a no-op, so domain code needs no wiring.
The log line carries durations and identifiers only, never answer content.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter

_current: ContextVar[dict | None] = ContextVar("stage_timings", default=None)


def start_timings() -> dict:
    timings: dict[str, float] = {}
    _current.set(timings)
    return timings


@contextmanager
def stage(name: str, timings: dict | None = None):
    target = timings if timings is not None else _current.get()
    started = perf_counter()
    try:
        yield
    finally:
        if target is not None:
            target[name] = target.get(name, 0.0) + (perf_counter() - started) * 1000


def format_timings(timings: dict) -> str:
    return " ".join(f"{name}_ms={round(value)}" for name, value in timings.items())
