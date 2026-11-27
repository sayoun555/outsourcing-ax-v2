"""AI 오류 문구에서 다시 써도 되는 시각을 읽는다(ADR-109).

본 문구(2026-11): agy "Resets in 2h5m48s", codex "try again at Apr 30th, 2026 11:21 AM",
claude "resets 3pm (Asia/Seoul)" · "usage limit reached|1764158400".
"""

import re
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_MONTHS = {
    name: number
    for number, names in enumerate(
        (
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ),
        start=1,
    )
    for name in names
}
_EPOCH = re.compile(r"\|(\d{10})\b")
_IN_DURATION = re.compile(
    r"(?:resets?|try again|retry)\s+in\s+(?P<span>[0-9a-z ,]+)", re.IGNORECASE
)
# "2h5m48s"처럼 붙여 쓰므로 단위 뒤는 단어 경계가 아니라 "글자가 아님"으로 본다.
_DURATION_PART = re.compile(
    r"(\d+)\s*(days?|d|hours?|hrs?|h|minutes?|mins?|m|seconds?|secs?|s)(?![a-z])", re.IGNORECASE
)
_AT_DATE = re.compile(
    r"try again at\s+(?P<month>[a-z]+)\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<year>\d{4}),?\s+"
    r"(?P<hour>\d{1,2}):(?P<minute>\d{2})\s*(?P<half>am|pm)",
    re.IGNORECASE,
)
_RESETS_CLOCK = re.compile(
    r"resets\s+(?:(?:at|on)\s+)?(?:(?P<month>[a-z]{3,9})\s+(?P<day>\d{1,2}),?\s+(?:at\s+)?)?"
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<half>am|pm)"
    r"(?:\s*\((?P<zone>[A-Za-z_]+/[A-Za-z_]+)\))?",
    re.IGNORECASE,
)


def retry_at_from(message: str, now: datetime) -> datetime | None:
    """오류 문구에서 다시 써도 되는 시각을 읽는다. 못 읽으면 None. `now`는 시간대가 있어야 한다."""
    epoch = _EPOCH.search(message)
    if epoch:
        return datetime.fromtimestamp(int(epoch.group(1)), UTC)
    span = _IN_DURATION.search(message)
    if span:
        seconds = sum(
            int(amount) * _unit_seconds(unit)
            for amount, unit in _DURATION_PART.findall(span.group("span"))
        )
        if seconds > 0:
            return now + timedelta(seconds=seconds)
    local_now = now.astimezone()
    at_date = _AT_DATE.search(message)
    if at_date and at_date["month"].lower() in _MONTHS:
        try:
            return local_now.replace(
                year=int(at_date["year"]),
                month=_MONTHS[at_date["month"].lower()],
                day=int(at_date["day"]),
                hour=_hour24(int(at_date["hour"]), at_date["half"]),
                minute=int(at_date["minute"]),
                second=0,
                microsecond=0,
            )
        except ValueError:
            return None
    clock = _RESETS_CLOCK.search(message)
    if clock:
        try:
            return _next_clock_time(clock, local_now)
        except ValueError:
            return None
    return None


def _unit_seconds(unit: str) -> int:
    first = unit.lower()[0]
    return {"d": 86400, "h": 3600, "m": 60, "s": 1}[first]


def _hour24(hour: int, half: str) -> int:
    return hour % 12 + (12 if half.lower() == "pm" else 0)


def _next_clock_time(clock: re.Match[str], local_now: datetime) -> datetime | None:
    zone = local_now.tzinfo
    if clock["zone"]:
        try:
            zone = ZoneInfo(clock["zone"])
        except ZoneInfoNotFoundError:
            pass
    base = local_now.astimezone(zone)
    candidate = base.replace(
        hour=_hour24(int(clock["hour"]), clock["half"]),
        minute=int(clock["minute"] or 0),
        second=0,
        microsecond=0,
    )
    if clock["month"]:
        month = _MONTHS.get(clock["month"].lower())
        if month is None:
            return None
        candidate = candidate.replace(month=month, day=int(clock["day"]))
        if candidate <= base:
            candidate = candidate.replace(year=candidate.year + 1)
        return candidate
    if candidate <= base:
        candidate += timedelta(days=1)
    return candidate
