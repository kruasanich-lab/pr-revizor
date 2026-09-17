import pytest

from ru.kruasanich.pr_reviewer.retry import with_retries


class Flaky:
    def __init__(self, failures: int, error: Exception) -> None:
        self.failures = failures
        self.error = error
        self.calls = 0

    def __call__(self) -> str:
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error
        return "done"


def test_a_passing_failure_is_retried_after_the_delay() -> None:
    delays: list[float] = []
    action = Flaky(2, TimeoutError("rate limit"))

    assert with_retries(action, TimeoutError, attempts=3, delay=5, sleep=delays.append) == "done"
    assert (action.calls, delays) == (3, [5, 5])


def test_the_last_failure_is_raised() -> None:
    action = Flaky(3, TimeoutError("rate limit"))

    with pytest.raises(TimeoutError):
        with_retries(action, TimeoutError, attempts=3, delay=0, sleep=lambda _: None)

    assert action.calls == 3


def test_other_failures_are_not_retried() -> None:
    action = Flaky(1, ValueError("bad request"))

    with pytest.raises(ValueError, match="bad request"):
        with_retries(action, TimeoutError, attempts=3, delay=0, sleep=lambda _: None)

    assert action.calls == 1


def test_a_call_that_works_is_not_repeated() -> None:
    action = Flaky(0, TimeoutError())

    assert with_retries(action, TimeoutError, attempts=3, delay=0) == "done"
    assert action.calls == 1
