"""Convert app durations once and bound the result by the host deadline."""

from frostline_domain.model import (
    MAX_APP_MS,
    AppMilliseconds,
    Budget,
    HostDurationNS,
    MonotonicNS,
    Snapshot,
    require,
)


def wall_duration(duration: AppMilliseconds, scale: int) -> HostDurationNS:
    require(
        0 <= duration <= MAX_APP_MS and 1 <= scale <= 1000, "app duration and scale"
    )
    return HostDurationNS(duration * scale * 1_000_000)


def bound(
    budget: Budget, now: MonotonicNS, duration: AppMilliseconds, snapshot: Snapshot
) -> Budget:
    require(now >= 0, "monotonic instant")
    deadline = now + wall_duration(duration, snapshot.time_scale)
    return Budget(MonotonicNS(min(budget.deadline, deadline)))


def exhausted(budget: Budget, now: MonotonicNS) -> bool:
    return now >= budget.deadline
