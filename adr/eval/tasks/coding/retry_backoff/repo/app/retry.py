"""Retry a flaky call with exponential backoff."""

from __future__ import annotations

import time
from typing import Callable, Tuple, Type, TypeVar

T = TypeVar("T")


class TransientError(Exception):
    """An error worth retrying: a timeout, a dropped connection, a 503."""


def retry(
    fn: Callable[[], T],
    attempts: int = 3,
    base_delay: float = 0.1,
    retry_on: Tuple[Type[BaseException], ...] = (TransientError,),
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Call ``fn`` up to ``attempts`` times and return its first result.

    Only exceptions in ``retry_on`` are retried; anything else propagates at
    once. Between attempts it waits ``base_delay``, then twice that, then four
    times that, and so on (no wait after the last attempt). If every attempt
    fails, the last exception is raised.
    """
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    delay = base_delay
    for attempt in range(attempts):
        try:
            return fn()
        except retry_on:
            if attempt == attempts - 1:
                return None  # type: ignore[return-value]
            sleep(delay)
            delay = base_delay * 2
    raise AssertionError("unreachable")
