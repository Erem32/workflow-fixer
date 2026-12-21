"""Who is asking, and have they asked too often?"""

import ipaddress
import re
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Sequence

# An address with a port behind it: 203.0.113.7:51234 or [2001:db8::7]:51234
_WITH_PORT = re.compile(r"(?:(\d+\.\d+\.\d+\.\d+)|\[([^\]]+)\])(?::\d+)?")


def visitor_address(
    connected_from: str, forwarded_for: Sequence[str], *, behind_proxy: bool
) -> str:
    """The address to count for, as text.

    In the cloud, every connection comes from Azure's proxy, which adds the visitor's address at
    the END of the header X-Forwarded-For. Everything before it was sent by the visitor and may be
    made up. Without a proxy the whole header may be made up, so it is ignored.
    """
    text = connected_from
    if behind_proxy and forwarded_for:
        text = forwarded_for[-1].rpartition(",")[2].strip()
    if match := _WITH_PORT.fullmatch(text):
        text = match[1] or match[2]
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return "unknown"  # all of these share one limit
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        # One IPv6 connection usually gets 2^64 addresses, so they count as one visitor.
        return str(ipaddress.ip_network((int(address), 64), strict=False))
    return str(address)


class Limit:
    """At most `count` events in any `seconds`, counted separately for each key."""

    def __init__(
        self,
        count: int,
        seconds: float,
        *,
        max_keys: int = 1,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.count = count
        self.seconds = seconds
        self._max_keys = max_keys
        self._clock = clock
        # The key that was counted longest ago comes first.
        self._events: OrderedDict[str, deque[float]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._events)

    def seconds_to_wait(self, key: str) -> float:
        """Count one event and return 0. If it is one too many: count nothing, say how long."""
        now = self._clock()
        self._forget_old_keys(now)
        events = self._events.setdefault(key, deque())
        while events and events[0] <= now - self.seconds:
            events.popleft()
        if len(events) >= self.count:
            return events[0] + self.seconds - now
        events.append(now)
        self._events.move_to_end(key)
        if len(self._events) > self._max_keys:
            self._events.popitem(last=False)
        return 0

    def _forget_old_keys(self, now: float) -> None:
        while self._events:
            key, events = next(iter(self._events.items()))
            if events[-1] > now - self.seconds:
                return
            del self._events[key]
