"""`up --date`: what the option's words mean. The phone's calendar starts there and runs on (launch.py token date.<seconds>, run.py --start-date)."""

import datetime
import re
import zoneinfo

HELP = '--date wants a date such as 2027-12-31, "2027-12-31 23:58" or +3d (m, h, d, w), from 2001 to 2037'
NAMED = re.compile(
    r"([0-9]{4}-[0-9]{2}-[0-9]{2})(?:[ T]([0-9]{2}:[0-9]{2}(?::[0-9]{2})?)(Z|[+-][0-9]{2}:?[0-9]{2})?)?"
)
LATER = re.compile(r"([+-])([0-9]{1,5})([mhdw])")
UNITS = {"m": 60, "h": 3600, "d": 86400, "w": 604800}
# 2001-01-01, where iOS counts from, to 2038-01-01, before a second in 32 bits ends
FIRST, END = 978307200, 2145916800


def launch_date(value: str, zone: str | None, now: float) -> tuple[int, bool]:
    """The second since 1970 that VALUE names, and whether it names it to the minute. A day alone keeps the time of day that it is NOW in
    ZONE, the phone's own (None: UTC). ValueError, with the words for the caller, for anything else."""
    there = zoneinfo.ZoneInfo(zone or "UTC")
    if later := LATER.fullmatch(value):
        sign, count, unit = later.groups()
        seconds, exact = int(now) + int(sign + count) * UNITS[unit], False
    elif named := NAMED.fullmatch(value):
        day, clock, offset = named.groups()
        today = datetime.datetime.fromtimestamp(now, there).strftime("%H:%M:%S")
        try:
            at = datetime.datetime.fromisoformat(
                f"{day}T{clock or today}{offset or ''}"
            )
            if at.tzinfo is None:
                at = at.replace(tzinfo=there)
            seconds, exact = int(at.timestamp()), clock is not None
        except (ValueError, OverflowError):
            raise ValueError(HELP) from None
    else:
        raise ValueError(HELP)
    if not FIRST <= seconds < END:
        raise ValueError(HELP)
    return seconds, exact


def started_there(started: int, wanted: int, *, exact: bool) -> bool:
    """A phone that started at STARTED has the date that was asked for: the same minute, or the same day when no time was named."""
    return abs(started - wanted) < (60 if exact else 86400)
