"""An automation's schedule in plain words, such as "Weekdays at 9:00 AM".

Approval cards name the schedule a person is agreeing to. A rule is described only
when every part of it is stated, so a summary can't stand for a different schedule;
anything else returns ``None`` and the caller shows the rule itself.
"""

from __future__ import annotations

_DAY_NAMES = {
    "MO": "Monday",
    "TU": "Tuesday",
    "WE": "Wednesday",
    "TH": "Thursday",
    "FR": "Friday",
    "SA": "Saturday",
    "SU": "Sunday",
}
_WEEKDAYS = ("MO", "TU", "WE", "TH", "FR")
_MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def _parts(rule: str) -> dict[str, str] | None:
    text = rule.strip()
    if text.upper().startswith("RRULE:"):
        text = text[len("RRULE:") :]
    parts: dict[str, str] = {}
    for item in text.split(";"):
        key, sep, value = item.partition("=")
        key = key.strip().upper()
        if not sep or not key or key in parts:
            return None
        parts[key] = value.strip().upper()
    if parts.get("BYSECOND") in ("0", "00"):
        del parts["BYSECOND"]
    return parts


def _number(value: str | None, low: int, high: int) -> int | None:
    # isascii: str.isdigit accepts digits such as "²" that int() refuses.
    if value is None or not (value.isascii() and value.isdigit()):
        return None
    number = int(value)
    return number if low <= number <= high else None


def clock_time(hour: int, minute: int) -> str:
    """``9:00 AM``, ``12:30 PM``."""
    return f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"


def _join(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _days(value: str) -> str | None:
    days = value.split(",")
    if len(set(days)) != len(days) or any(day not in _DAY_NAMES for day in days):
        return None
    chosen = set(days)
    if chosen == set(_DAY_NAMES):
        return "Every day"
    if chosen == set(_WEEKDAYS):
        return "Weekdays"
    if chosen == {"SA", "SU"}:
        return "Weekends"
    return _join([f"{_DAY_NAMES[day]}s" for day in _DAY_NAMES if day in chosen])


def describe_schedule(rule: str) -> str | None:
    """*rule* in words, e.g. ``"Weekdays at 9:00 AM"``, or ``None`` when it can't be said exactly.

    :param rule: An RFC 5545 rule as automations store it, e.g.
        ``"FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0"``.
    """
    parts = _parts(rule)
    if parts is None:
        return None
    freq = parts.pop("FREQ", None)
    interval = _number(parts.pop("INTERVAL", "1"), 1, 1000)
    if interval is None:
        return None
    hour_given, minute_given = "BYHOUR" in parts, "BYMINUTE" in parts
    hour = _number(parts.pop("BYHOUR", None), 0, 23)
    minute = _number(parts.pop("BYMINUTE", None), 0, 59)
    # A list ("9,17"), a sign or an out-of-range value isn't one time of day.
    if (hour_given and hour is None) or (minute_given and minute is None):
        return None
    if freq == "MINUTELY" and not parts and hour is None and minute is None:
        return "Every minute" if interval == 1 else f"Every {interval} minutes"
    if freq == "HOURLY" and not parts and hour is None:
        every = "Every hour" if interval == 1 else f"Every {interval} hours"
        return every if minute is None else f"{every} at :{minute:02d}"
    if hour is None or minute is None:
        return None
    at = f"at {clock_time(hour, minute)}"
    if freq == "DAILY" and not parts:
        return f"Every day {at}" if interval == 1 else f"Every {interval} days {at}"
    if freq == "WEEKLY" and interval == 1 and set(parts) == {"BYDAY"}:
        days = _days(parts["BYDAY"])
        return None if days is None else f"{days} {at}"
    if freq == "YEARLY" and interval == 1 and set(parts) == {"COUNT", "BYMONTH", "BYMONTHDAY"}:
        month = _number(parts["BYMONTH"], 1, 12)
        day = _number(parts["BYMONTHDAY"], 1, 31)
        if parts["COUNT"] == "1" and month is not None and day is not None:
            return f"Once on {_MONTH_NAMES[month - 1]} {day} {at}"
    return None
