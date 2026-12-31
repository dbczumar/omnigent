"""What "monitor my Slack" sets up: event automations, the sweep, and no duplicates."""

from __future__ import annotations

from tests._helpers.omni_guidance import assert_lives_in

HOME = "skill:omni-standing-jobs"


def test_monitor_my_slack_and_watch_my_dms_set_up_the_person_wide_watches() -> None:
    assert_lives_in(
        HOME,
        "Event automations first (made with `sys_scheduled_task_create`), "
        "where the source has an event kind",
        '"Slack DMs to me" with `dm_to_me`',
        '"Slack mentions of me" with `mention`',
        "two `trigger_template` automations with an empty `scope`",
        "No weekday or business-hours limit unless the person asks for one.",
    )


def test_check_slack_every_hour_is_an_hourly_schedule_not_a_watch() -> None:
    assert_lives_in(
        HOME,
        '"Check Slack every hour" is an hourly `rrule` (`FREQ=HOURLY`)',
        "with the job text and no `trigger_template`, as the person asked",
    )


def test_the_sweep_is_a_plain_fifteen_minute_automation_for_every_job() -> None:
    assert_lives_in(
        HOME,
        "The sweep, for every job except one of reaching out to people, whose work is the "
        'reaching out: a plain automation named "Find work from connected sources"',
        "`rrule` `FREQ=MINUTELY;INTERVAL=15` and no weekday or hours limit",
        'A sweep with nothing new ends with one line, "Nothing new."',
    )


def test_a_repeat_monitor_keeps_what_exists_and_adds_no_duplicate() -> None:
    assert_lives_in(
        HOME,
        "Before creating any of these, check `sys_scheduled_task_list`",
        "An automation with the same name is kept, and no second one is made.",
    )


def test_each_item_is_a_task_and_the_first_pass_is_run_not_searched_inline() -> None:
    assert_lives_in(
        HOME,
        "each new item that needs the person is its own task",
        "run each new automation once with `sys_scheduled_task_run`",
        "passing its `scheduled_task_id`",
        "Never search the sources inline in the chat for items; only the lookup above runs here.",
        'When the person says "run it now", use the same tool.',
    )
