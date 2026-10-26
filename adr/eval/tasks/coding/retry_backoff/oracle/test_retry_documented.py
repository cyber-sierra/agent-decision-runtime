"""Hidden oracle: retry raises the last error, backs off exponentially and
leaves non-retryable errors alone."""

import pytest

from app.retry import TransientError, retry


def _failing(n_failures, result="ok", exc=TransientError):
    calls = []

    def fn():
        calls.append(1)
        if len(calls) <= n_failures:
            raise exc(f"failure {len(calls)}")
        return result

    return fn, calls


def test_raises_last_error_when_all_attempts_fail():
    fn, calls = _failing(10)
    with pytest.raises(TransientError, match="failure 3"):
        retry(fn, attempts=3, sleep=lambda s: None)
    assert len(calls) == 3


@pytest.mark.parametrize("attempts", [1, 2, 5])
def test_attempt_count(attempts):
    fn, calls = _failing(100)
    with pytest.raises(TransientError):
        retry(fn, attempts=attempts, sleep=lambda s: None)
    assert len(calls) == attempts


def test_delays_double_each_attempt():
    delays = []
    fn, _ = _failing(100)
    with pytest.raises(TransientError):
        retry(fn, attempts=5, base_delay=0.5, sleep=delays.append)
    assert delays == [0.5, 1.0, 2.0, 4.0]


def test_delays_until_success():
    delays = []
    fn, _ = _failing(3)
    assert retry(fn, attempts=5, base_delay=1, sleep=delays.append) == "ok"
    assert delays == [1, 2, 4]


def test_non_retryable_error_propagates_immediately():
    fn, calls = _failing(5, exc=KeyError)
    with pytest.raises(KeyError):
        retry(fn, attempts=4, sleep=lambda s: None)
    assert len(calls) == 1


def test_returns_none_result_unchanged():
    assert retry(lambda: None, sleep=lambda s: None) is None


def test_rejects_zero_attempts():
    with pytest.raises(ValueError):
        retry(lambda: 1, attempts=0)
