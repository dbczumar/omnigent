"""Pins the Python trigger renderer to prompts the web form generated, plus config validation."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import pytest

from omnigent.server.scheduled.trigger_templates import (
    default_link_back,
    encode_trigger_prompt,
    trigger_config_error,
    trigger_fingerprint,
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


def test_other_sources_are_refused_for_now() -> None:
    jira = _pagerduty_config(source="jira", event="created")
    assert trigger_config_error(jira, INSTRUCTIONS_MAX) == (
        "only pagerduty can be watched from chat for now"
    )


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
