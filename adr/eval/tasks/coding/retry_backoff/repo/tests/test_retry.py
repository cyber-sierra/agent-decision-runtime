from app.retry import TransientError, retry


def test_succeeds_after_one_transient_failure():
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise TransientError("timeout")
        return "ok"

    assert retry(flaky, sleep=lambda s: None) == "ok"
    assert len(calls) == 2
