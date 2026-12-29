"""Approval cards say an automation's schedule in words, and only when the words are exact."""

from __future__ import annotations

import pytest

from omnigent.server.scheduled.schedule_words import clock_time, describe_schedule


@pytest.mark.parametrize(
    ("hour", "minute", "expected"),
    [(0, 0, "12:00 AM"), (9, 5, "9:05 AM"), (12, 30, "12:30 PM"), (23, 59, "11:59 PM")],
)
def test_clock_time(hour, minute, expected):
    assert clock_time(hour, minute) == expected


@pytest.mark.parametrize(
    ("rule", "expected"),
    [
        ("FREQ=MINUTELY", "Every minute"),
        ("FREQ=MINUTELY;INTERVAL=15", "Every 15 minutes"),
        ("FREQ=HOURLY", "Every hour"),
        ("FREQ=HOURLY;INTERVAL=2;BYMINUTE=30", "Every 2 hours at :30"),
        ("FREQ=DAILY;BYHOUR=9;BYMINUTE=0", "Every day at 9:00 AM"),
        (
            "RRULE:FREQ=DAILY;INTERVAL=3;BYHOUR=18;BYMINUTE=15;BYSECOND=0",
            "Every 3 days at 6:15 PM",
        ),
        ("FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=0", "Weekdays at 9:00 AM"),
        ("FREQ=WEEKLY;BYDAY=SA,SU;BYHOUR=10;BYMINUTE=0", "Weekends at 10:00 AM"),
        ("FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR,SA,SU;BYHOUR=7;BYMINUTE=0", "Every day at 7:00 AM"),
        ("FREQ=WEEKLY;BYDAY=WE,MO;BYHOUR=8;BYMINUTE=0", "Mondays and Wednesdays at 8:00 AM"),
        (
            "FREQ=WEEKLY;BYDAY=MO,WE,FR;BYHOUR=8;BYMINUTE=0",
            "Mondays, Wednesdays and Fridays at 8:00 AM",
        ),
        (
            "FREQ=YEARLY;COUNT=1;BYMONTH=3;BYMONTHDAY=3;BYHOUR=14;BYMINUTE=0",
            "Once on March 3 at 2:00 PM",
        ),
    ],
)
def test_describes_a_fully_stated_rule(rule, expected):
    assert describe_schedule(rule) == expected


@pytest.mark.parametrize(
    "rule",
    [
        "",
        "FREQ=DAILY;BYHOUR=9",  # the minute comes from the start time, which the card can't see
        "FREQ=DAILY;BYHOUR=9;BYMINUTE=0;COUNT=5",
        "FREQ=WEEKLY;INTERVAL=2;BYDAY=MO;BYHOUR=9;BYMINUTE=0",
        "FREQ=WEEKLY;BYDAY=1MO;BYHOUR=9;BYMINUTE=0",
        "FREQ=WEEKLY;BYDAY=MO,MO;BYHOUR=9;BYMINUTE=0",
        "FREQ=MONTHLY;BYMONTHDAY=1;BYHOUR=9;BYMINUTE=0",
        "FREQ=YEARLY;COUNT=2;BYMONTH=3;BYMONTHDAY=3;BYHOUR=9;BYMINUTE=0",
        "FREQ=DAILY;BYHOUR=24;BYMINUTE=0",
        "FREQ=DAILY;FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
        "FREQ=DAILY;BYHOUR=9;BYMINUTE=0;BYSECOND=30",
        # Several or unusual hours and minutes aren't "every hour" or one time of day.
        "FREQ=HOURLY;BYHOUR=9,17",
        "FREQ=HOURLY;BYMINUTE=0,30",
        "FREQ=HOURLY;BYMINUTE=+5",
        "FREQ=MINUTELY;INTERVAL=15;BYHOUR=9,10",
        "FREQ=DAILY;BYHOUR=9,17;BYMINUTE=0",
        "FREQ=DAILY;BYHOUR=\u00b2;BYMINUTE=0",
    ],
)
def test_leaves_other_rules_for_the_caller_to_show(rule):
    assert describe_schedule(rule) is None
