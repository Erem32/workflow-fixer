import pytest

from workflow_fixer.web.visitors import Limit, visitor_address


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.parametrize(
    ("header", "address"),
    [
        (["203.0.113.7"], "203.0.113.7"),
        (["1.1.1.1, 2.2.2.2,203.0.113.7 "], "203.0.113.7"),
        (["1.1.1.1", "2.2.2.2, 203.0.113.7"], "203.0.113.7"),
        (["203.0.113.7:51234"], "203.0.113.7"),
        (["[2001:db8:1:2::7]:51234"], "2001:db8:1:2::/64"),
        (["2001:db8:1:2:aaaa::1"], "2001:db8:1:2::/64"),
        (["2001:db8:1:3::7"], "2001:db8:1:3::/64"),
        (["::ffff:203.0.113.7"], "203.0.113.7"),
        (["203.0.113.7, "], "unknown"),
        (["<script>"], "unknown"),
        ([], "10.0.0.1"),
    ],
)
def test_only_the_last_address_counts_behind_the_proxy(header: list[str], address: str) -> None:
    assert visitor_address("10.0.0.1", header, behind_proxy=True) == address


def test_without_a_proxy_the_connection_counts() -> None:
    assert visitor_address("10.0.0.1", ["203.0.113.7"], behind_proxy=False) == "10.0.0.1"
    assert visitor_address("", [], behind_proxy=False) == "unknown"


def test_the_window_moves_and_a_refusal_does_not_count() -> None:
    clock = Clock()
    limit = Limit(2, 60, max_keys=10, clock=clock)
    assert limit.seconds_to_wait("a") == 0
    clock.now = 40
    assert limit.seconds_to_wait("a") == 0
    assert [limit.seconds_to_wait("a") for _ in range(5)] == [20] * 5
    assert limit.seconds_to_wait("b") == 0
    clock.now = 60
    assert limit.seconds_to_wait("a") == 0, "the first one is a minute ago"
    assert limit.seconds_to_wait("a") == 40


def test_old_visitors_are_forgotten() -> None:
    clock = Clock()
    limit = Limit(2, 60, max_keys=10, clock=clock)
    limit.seconds_to_wait("a")
    clock.now = 30
    limit.seconds_to_wait("b")
    clock.now = 60
    limit.seconds_to_wait("c")
    assert len(limit) == 2


def test_the_number_of_visitors_in_memory_is_limited() -> None:
    limit = Limit(1, 60, max_keys=3, clock=Clock())
    for number in range(100):
        limit.seconds_to_wait(str(number))
    assert len(limit) == 3
    assert limit.seconds_to_wait("99") > 0, "the newest ones stay"
