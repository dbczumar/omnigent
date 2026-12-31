"""Pins the Python trigger renderer to prompts the web form generated, plus config validation."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import pytest

from omnigent.server.scheduled.trigger_templates import (
    TRIGGER_TEMPLATES,
    default_link_back,
    encode_trigger_prompt,
    trigger_config_error,
    trigger_fingerprint,
    trigger_template_config,
    trigger_template_error,
    trigger_template_shape_error,
)

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "trigger_prompts.json"
CASES = json.loads(FIXTURE.read_text(encoding="utf-8"))
HEADER = re.compile(r"<!-- omnigent-trigger v1 (\{.*\}) -->\n", re.DOTALL)
INSTRUCTIONS_MAX = 16000


def _pagerduty_config(**overrides: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "source": "pagerduty",
        "event": "triggered",
        "scope": "Checkout API",
        "conditions": [{"field": "urgency", "operator": "is", "value": "high"}],
        "instructions": "Summarize the incident.",
        "linkBack": True,
        "worker": {
            "placement": "managed",
            "agentId": None,
            "model": "",
            "effort": "",
            "permissionMode": "",
        },
    }
    config.update(overrides)
    return config


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_prompt_matches_web_form(case: dict[str, Any]) -> None:
    assert encode_trigger_prompt(case["config"], case["ctx"]) == case["prompt"]


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_header_fingerprint_matches_web_form(case: dict[str, Any]) -> None:
    match = HEADER.match(case["prompt"])
    assert match is not None
    header = json.loads(match.group(1))
    fingerprint = header.pop("fingerprint")
    body = case["prompt"][match.end() :]
    assert trigger_fingerprint(header, body) == fingerprint


def test_valid_pagerduty_config_passes() -> None:
    assert trigger_config_error(_pagerduty_config(), INSTRUCTIONS_MAX) is None


def _config(source: str, event: str, scope: str, **overrides: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "source": source,
        "event": event,
        "scope": scope,
        "conditions": [],
        "instructions": "Summarize the item.",
        "linkBack": True,
        "worker": {
            "placement": "managed",
            "agentId": None,
            "model": "",
            "effort": "",
            "permissionMode": "",
        },
    }
    config.update(overrides)
    return config


@pytest.mark.parametrize(
    ("source", "event", "scope", "overrides"),
    [
        ("jira", "created", "ES, OPS", {"scopeOperator": "in"}),
        ("jira", "assigned", "ES", {"scopeOperator": "is"}),
        ("slack", "posted", "#eng-support, #bugs", {"scopeOperator": "in"}),
        ("slack", "dm", "alice", {"scopeOperator": "is"}),
        ("slack", "group_dm", "alice, bob", {"scopeOperator": "in"}),
        ("github", "issue", "octo/app", {}),
        ("github", "pr", "octo/app", {}),
        ("github", "any", "octo/app", {}),
        ("github", "review", "octo/app", {"target": "me"}),
        ("linear", "created", "ENG, OPS", {"scopeOperator": "in"}),
        ("google_calendar", "invited", "primary", {"scopeOperator": "in", "linkBack": False}),
        ("google_calendar", "ended", "primary, Team events", {"scopeOperator": "in"}),
        ("gmail", "received", "INBOX, Customers", {"scopeOperator": "in", "linkBack": False}),
    ],
)
def test_each_source_accepts_a_valid_config(
    source: str, event: str, scope: str, overrides: dict[str, Any]
) -> None:
    config = _config(source, event, scope, **overrides)
    assert trigger_config_error(config, INSTRUCTIONS_MAX) is None


def test_unknown_source_is_refused_with_the_list() -> None:
    error = trigger_config_error(_config("trello", "created", "ENG"), INSTRUCTIONS_MAX)
    assert error == (
        "source must be one of: jira, slack, github, linear, pagerduty, google_calendar, gmail"
    )


def test_linear_bad_event_lists_valid_events() -> None:
    error = trigger_config_error(_config("linear", "updated", "ENG"), INSTRUCTIONS_MAX)
    assert error is not None and "event must be one of: created for linear" in error


def test_jira_bad_operator_names_the_field() -> None:
    config = _config(
        "jira",
        "created",
        "ES",
        conditions=[{"field": "label", "operator": "contains", "value": "x"}],
    )
    error = trigger_config_error(config, INSTRUCTIONS_MAX)
    assert error is not None and "label takes operators: is, is_not" in error


def test_github_review_without_target_is_refused() -> None:
    error = trigger_config_error(_config("github", "review", "octo/app"), INSTRUCTIONS_MAX)
    assert error is not None and "target (Reviewer) is required for review" in error


def test_github_review_blank_target_is_refused() -> None:
    config = _config("github", "review", "octo/app", target="   ")
    error = trigger_config_error(config, INSTRUCTIONS_MAX)
    assert error is not None and "target (Reviewer) is required for review" in error


def test_github_review_target_must_name_a_reviewer() -> None:
    config = _config("github", "review", "octo/app", target="not a user")
    error = trigger_config_error(config, INSTRUCTIONS_MAX)
    assert error == "target (Reviewer) must be me, a GitHub username, or an org/team"


def test_jira_assigned_needs_no_target() -> None:
    config = _config("jira", "assigned", "ES")
    assert trigger_config_error(config, INSTRUCTIONS_MAX) is None


def test_slack_dm_with_several_senders_is_refused_for_is() -> None:
    config = _config("slack", "dm", "alice, bob", scopeOperator="is")
    error = trigger_config_error(config, INSTRUCTIONS_MAX)
    assert error is not None and "scope lists several senders" in error


def test_slack_dm_with_several_senders_is_accepted_for_in() -> None:
    config = _config("slack", "dm", "alice, bob", scopeOperator="in")
    assert trigger_config_error(config, INSTRUCTIONS_MAX) is None


def test_slack_group_dm_with_one_person_is_refused() -> None:
    config = _config("slack", "group_dm", "alice", scopeOperator="in")
    error = trigger_config_error(config, INSTRUCTIONS_MAX)
    assert error is not None and "at least two people besides you" in error


def test_google_calendar_only_takes_the_in_operator() -> None:
    config = _config("google_calendar", "invited", "primary", scopeOperator="is")
    error = trigger_config_error(config, INSTRUCTIONS_MAX)
    assert error == "scopeOperator must be one of: in for google_calendar (got 'is')"


def test_google_calendar_empty_scope_is_refused() -> None:
    config = _config("google_calendar", "ended", " , ", scopeOperator="in")
    error = trigger_config_error(config, INSTRUCTIONS_MAX)
    assert error is not None and "scope is empty: name at least one calendar" in error


def test_gmail_only_takes_the_in_operator_and_a_label() -> None:
    error = trigger_config_error(
        _config("gmail", "received", "INBOX", scopeOperator="is"), INSTRUCTIONS_MAX
    )
    assert error == "scopeOperator must be one of: in for gmail (got 'is')"
    error = trigger_config_error(
        _config("gmail", "received", " , ", scopeOperator="in"), INSTRUCTIONS_MAX
    )
    assert error is not None and "scope is empty: name at least one label" in error


def test_gmail_refuses_a_body_condition() -> None:
    config = _config(
        "gmail",
        "received",
        "INBOX",
        scopeOperator="in",
        conditions=[{"field": "body", "operator": "contains", "value": "x"}],
    )
    error = trigger_config_error(config, INSTRUCTIONS_MAX)
    assert error is not None and "body" in error


def test_gmail_prompt_matches_on_headers_and_never_reads_the_body() -> None:
    config = _config(
        "gmail",
        "received",
        "INBOX, Customers",
        scopeOperator="in",
        linkBack=False,
        conditions=[
            {"field": "from", "operator": "contains", "value": "example.com"},
            {"field": "subject", "operator": "not_contains", "value": "newsletter"},
        ],
    )
    prompt = encode_trigger_prompt(config, {"sessionLink": "https://omnigent.example.com/c/X"})
    assert "This automation watches Gmail and starts one Omnigent session" in prompt
    assert (
        'Watch: new Gmail emails in your inbox and label "Customers" that are from an address or '
        'name containing "example.com" and don\'t have "newsletter" in the subject'
    ) in prompt
    assert 'q set to "{in:inbox label:"Customers"} after:<that time in Unix seconds>"' in prompt
    assert "never its body" in prompt
    assert '"Gmail <message ID>"' in prompt
    assert "date and subject, never its body, between <gmail-message> and" in prompt
    assert "draft reply" not in prompt


def test_gmail_names_a_quoted_label_the_way_it_searches_for_it() -> None:
    config = _config("gmail", "received", 'Support "VIP", {Team}', scopeOperator="in")
    prompt = encode_trigger_prompt(config, {"sessionLink": "https://omnigent.example.com/c/X"})
    assert 'in label "Support VIP" and label "Team"' in prompt
    assert '{label:"Support VIP" label:"Team"} after:' in prompt


def test_gmail_link_back_is_a_draft_that_is_never_sent() -> None:
    config = _config("gmail", "received", "INBOX", scopeOperator="in", linkBack=True)
    prompt = encode_trigger_prompt(config, {"sessionLink": "https://omnigent.example.com/c/X"})
    assert "create a draft reply in its thread" in prompt and "never send it" in prompt


def test_null_target_is_refused() -> None:
    config = _config("github", "review", "octo/app", target=None)
    assert trigger_config_error(config, INSTRUCTIONS_MAX) == "target must be a string"


def test_worker_without_agent_id_key_is_refused() -> None:
    config = _config("jira", "created", "ES")
    del config["worker"]["agentId"]
    error = trigger_config_error(config, INSTRUCTIONS_MAX)
    assert error is not None and "worker.agentId" in error


def test_factory_target_is_refused() -> None:
    config = _pagerduty_config(factoryTarget={"projectId": "p", "bindingId": "b"})
    error = trigger_config_error(config, INSTRUCTIONS_MAX)
    assert error is not None and "factoryTarget" in error
    with pytest.raises(ValueError):
        encode_trigger_prompt(config, {"sessionLink": "https://example.com/c/CONVERSATION_ID"})


def test_unknown_event_lists_valid_events() -> None:
    error = trigger_config_error(_pagerduty_config(event="resolved"), INSTRUCTIONS_MAX)
    assert error is not None and "event must be one of: triggered" in error


def test_bad_operator_names_the_field() -> None:
    config = _pagerduty_config(
        conditions=[{"field": "urgency", "operator": "contains", "value": "high"}]
    )
    error = trigger_config_error(config, INSTRUCTIONS_MAX)
    assert error is not None and "urgency takes operators: is, is_not" in error


def test_unknown_field_lists_valid_fields() -> None:
    config = _pagerduty_config(conditions=[{"field": "color", "operator": "is", "value": "red"}])
    error = trigger_config_error(config, INSTRUCTIONS_MAX)
    assert error is not None and "conditions[0].field must be one of" in error


def test_empty_scope_mentions_scope() -> None:
    error = trigger_config_error(_pagerduty_config(scope="  ,  "), INSTRUCTIONS_MAX)
    assert error is not None and "scope" in error and "is empty" in error


def test_scope_operator_is_rejects_several_services() -> None:
    config = _pagerduty_config(scope="Checkout API, Billing", scopeOperator="is")
    error = trigger_config_error(config, INSTRUCTIONS_MAX)
    assert error is not None and "scope lists several" in error


def test_bad_scope_operator_is_named() -> None:
    error = trigger_config_error(_pagerduty_config(scopeOperator="like"), INSTRUCTIONS_MAX)
    assert error is not None and "scopeOperator must be one of: is, in, contains" in error


def test_empty_instructions_are_refused() -> None:
    error = trigger_config_error(_pagerduty_config(instructions="  \n "), INSTRUCTIONS_MAX)
    assert error is not None and "instructions is empty" in error


def test_too_long_instructions_report_the_limit() -> None:
    error = trigger_config_error(_pagerduty_config(instructions="x" * 20), 10)
    assert error is not None and "limit here is 10" in error


def test_default_link_back_is_on_for_pagerduty() -> None:
    assert default_link_back("pagerduty", "triggered") is True


def test_saved_worker_settings_are_checked() -> None:
    config = _pagerduty_config()
    config["worker"] = copy.deepcopy(config["worker"])
    config["worker"]["placement"] = "elsewhere"
    assert trigger_config_error(config, INSTRUCTIONS_MAX) is not None


def _scope_error(source: str, event: str, scope: str, operator: str | None = None) -> str | None:
    template: dict[str, Any] = {
        "source": source,
        "event": event,
        "scope": scope,
        "instructions": "Investigate it.",
    }
    if operator is not None:
        template["scope_operator"] = operator
    return trigger_template_error(trigger_template_config(template))


@pytest.mark.parametrize(
    ("scope", "operator"),
    [
        ("all", "is"),
        ("All services", "is"),
        ('"every service"', "in"),
        ("*", "contains"),
        ("Checkout API, any", "in"),
    ],
)
def test_an_agents_watch_of_every_service_is_refused_with_how_to_name_them(
    scope: str, operator: str
) -> None:
    """A scope meaning "everything" matches no service by name, so the watch would never fire."""
    problem = _scope_error("pagerduty", "triggered", scope, operator)
    assert problem is not None
    assert "isn't a service name" in problem
    assert "Use your PagerDuty tools to list the services" in problem
    assert 'scope_operator "contains"' in problem


@pytest.mark.parametrize(
    ("source", "event", "scope", "noun"),
    [
        ("jira", "created", "all projects", "project"),
        ("slack", "posted", "#*", "channel"),
        ("slack", "dm", "@all people", "person"),
        ("slack", "group_dm", "*, @bob", "person"),
        ("github", "pr", "myorg/*", "repo"),
        ("google_calendar", "invited", "*", "calendar"),
    ],
)
def test_every_source_refuses_a_wildcard_or_all_of_its_kind(
    source: str, event: str, scope: str, noun: str
) -> None:
    problem = _scope_error(source, event, scope)
    assert problem is not None
    assert f"isn't a {noun} name" in problem
    assert "contains" not in problem


@pytest.mark.parametrize(
    ("source", "event", "scope", "operator"),
    [
        ("pagerduty", "triggered", "Omnigent", "contains"),
        # "contains" matches it inside a name, such as "Install API".
        ("pagerduty", "triggered", "all", "contains"),
        ("pagerduty", "triggered", "Allstar", "is"),
        ("pagerduty", "triggered", "Checkout API, All Hands", "in"),
        # Real names elsewhere: a Jira key, a channel, a team.
        ("jira", "created", "ALL", None),
        ("slack", "posted", "#all", None),
        ("linear", "created", "Any", None),
        ("github", "pr", "myorg/app", None),
    ],
)
def test_a_real_name_that_reads_like_all_is_still_watched(
    source: str, event: str, scope: str, operator: str | None
) -> None:
    assert _scope_error(source, event, scope, operator) is None


def test_an_agents_watch_posts_nothing_unless_asked() -> None:
    """The form starts PagerDuty notes checked; an agent's template that leaves link_back out
    must not post on incidents as the person."""
    from omnigent.server.scheduled.trigger_templates import trigger_template_config

    template = {
        "source": "pagerduty",
        "event": "triggered",
        "scope": "Omnigent",
        "scope_operator": "contains",
        "instructions": "Investigate the incident.",
    }
    assert trigger_template_config(template)["linkBack"] is False
    assert trigger_template_config({**template, "link_back": True})["linkBack"] is True


@pytest.mark.parametrize("link_back", ["true", 1])
def test_an_agents_watch_with_a_non_boolean_link_back_is_refused(link_back: object) -> None:
    """Read as off, it would pass the card as posting nothing, then post once parsed."""
    from omnigent.server.scheduled.trigger_templates import (
        trigger_template_config,
        trigger_template_error,
    )

    template = {
        "source": "pagerduty",
        "event": "triggered",
        "scope": "Omnigent",
        "scope_operator": "contains",
        "instructions": "Investigate the incident.",
        "link_back": link_back,
    }
    assert "linkBack" in (trigger_template_error(trigger_template_config(template)) or "")


@pytest.mark.parametrize("event", ["dm_to_me", "mention"])
def test_slack_person_wide_watch_takes_no_scope(event: str) -> None:
    assert _scope_error("slack", event, "") is None
    refused = _scope_error("slack", event, "alice")
    assert refused is not None and "leave it out" in refused


def test_slack_dm_still_needs_a_sender() -> None:
    assert _scope_error("slack", "dm", "") is not None


def test_person_wide_slack_watches_name_no_channels() -> None:
    from omnigent.server.scheduled.trigger_templates import slack_trigger_channels

    for event in ("dm_to_me", "mention"):
        assert slack_trigger_channels({"source": "slack", "event": event, "scope": ""}) is None


def _person_wide_case(event: str) -> dict[str, Any]:
    return next(case for case in CASES if case["config"].get("event") == event)


def test_person_wide_slack_watch_without_link_back_does_not_reply_in_thread() -> None:
    case = _person_wide_case("dm_to_me")
    config = {**case["config"], "linkBack": False}
    prompt = encode_trigger_prompt(config, case["ctx"])
    assert "Reply in the same thread" not in prompt
    assert "session link" in prompt


def test_person_wide_slack_watch_with_link_back_still_replies_once() -> None:
    case = _person_wide_case("dm_to_me")
    config = {**case["config"], "linkBack": True}
    prompt = encode_trigger_prompt(config, case["ctx"])
    assert "Track progress" in prompt


def test_mention_search_skips_direct_messages_and_pages_by_oldest_message() -> None:
    case = _person_wide_case("mention")
    prompt = encode_trigger_prompt(case["config"], case["ctx"])
    assert "Skip any result in a direct message or group DM" in prompt
    assert "page's oldest message is still after that time" in prompt


# A valid minimal scope per event. The hidden-scope events take none, so their value is None.
_MINIMAL_SCOPE: dict[tuple[str, str], str | None] = {
    ("pagerduty", "triggered"): "Checkout API",
    ("jira", "created"): "OMNI",
    ("jira", "assigned"): "OMNI",
    ("slack", "posted"): "general",
    ("slack", "dm"): "alice",
    ("slack", "group_dm"): "alice, bob",
    ("slack", "dm_to_me"): None,
    ("slack", "mention"): None,
    ("github", "issue"): "octo-org/omni",
    ("github", "pr"): "octo-org/omni",
    ("github", "any"): "octo-org/omni",
    ("github", "review"): "octo-org/omni",
    ("linear", "created"): "Omni",
    ("google_calendar", "invited"): "primary",
    ("google_calendar", "ended"): "primary",
    ("gmail", "received"): "INBOX",
}
_MINIMAL_TARGET = {("github", "review"): "me"}


def _all_events() -> list[tuple[str, str]]:
    return [
        (source, event["id"])
        for source, template in TRIGGER_TEMPLATES.items()
        for event in template["events"]
    ]


def _minimal_template(source: str, event: str) -> dict[str, Any]:
    template: dict[str, Any] = {"source": source, "event": event, "instructions": "Investigate."}
    scope = _MINIMAL_SCOPE[(source, event)]
    if scope is not None:
        template["scope"] = scope
    if (source, event) in _MINIMAL_TARGET:
        template["target"] = _MINIMAL_TARGET[(source, event)]
    return template


def test_minimal_scope_table_covers_every_event() -> None:
    # A new event must state its minimal config here, so it is checked by the tests below.
    assert set(_MINIMAL_SCOPE) == set(_all_events())


@pytest.mark.parametrize(("source", "event"), _all_events())
def test_every_events_minimal_config_is_accepted_by_the_template_validators(
    source: str, event: str
) -> None:
    template = _minimal_template(source, event)
    assert trigger_template_shape_error(template) is None
    config = trigger_template_config(template)
    assert trigger_template_error(config) is None
    assert trigger_config_error(config, INSTRUCTIONS_MAX) is None


@pytest.mark.parametrize(("source", "event"), _all_events())
def test_every_events_minimal_config_is_accepted_by_the_approval_policy(
    source: str, event: str
) -> None:
    from omnigent.policies.builtins.safety import check_scheduled_task_change

    arguments = {
        "name": "Watch",
        "permission_mode": None,
        "trigger_template": _minimal_template(source, event),
    }
    result = check_scheduled_task_change(
        {
            "type": "tool_call",
            "target": "sys_scheduled_task_create",
            "data": {"name": "sys_scheduled_task_create", "arguments": arguments},
            "context": {"conversation_id": "conv_1"},
        }
    )
    assert result["result"] != "DENY", result


@pytest.mark.parametrize(("source", "event"), [("slack", "dm_to_me"), ("slack", "mention")])
@pytest.mark.parametrize("scope", [None, ""], ids=["left-out", "empty"])
def test_hidden_scope_watch_is_created_without_a_scope(
    source: str, event: str, scope: str | None
) -> None:
    template: dict[str, Any] = {"source": source, "event": event, "instructions": "Answer."}
    if scope is not None:
        template["scope"] = scope
    assert trigger_template_shape_error(template) is None
    assert trigger_template_error(trigger_template_config(template)) is None


def test_scoped_watch_without_a_scope_names_the_scope_it_needs() -> None:
    template = {"source": "slack", "event": "posted", "instructions": "Answer."}
    shape = trigger_template_shape_error(template)
    assert shape is not None and "missing scope" in shape
    assert "leave it out" not in shape
    assert trigger_template_error(trigger_template_config(template)) == (
        "scope is empty: name at least one channel"
    )


def test_the_server_request_takes_a_hidden_scope_watch_without_a_scope() -> None:
    from omnigent.server.routes.scheduled_tasks import TriggerTemplateInput

    template = TriggerTemplateInput(source="slack", event="dm_to_me", instructions="Answer.")
    assert trigger_template_error(trigger_template_config(template.model_dump())) is None
