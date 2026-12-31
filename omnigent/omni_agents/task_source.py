"""Where an Omni Agent task came from, recorded when it's filed.

A task's source is kept as ticket labels, because a label value holds at most
:data:`LABEL_VALUE_MAX_CHARS` characters and labels need no schema change:

- ``task-source``: the kind, such as ``slack`` or ``chat``;
- ``task-source-meta``: compact JSON of the name, where, who, when and automation;
- ``task-source-url``: the item's link, left out when it's too long to keep whole;
- ``task-source-quote``: the item's opening words.

A ticket filed before sources were recorded has none, and reads as ``None``: its source
is never guessed. Sub-tasks and follow-ups copy their parent's labels.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from omnigent.entities import ScheduledTask

TASK_SOURCE_LABEL = "task-source"
TASK_SOURCE_META_LABEL = "task-source-meta"
TASK_SOURCE_URL_LABEL = "task-source-url"
TASK_SOURCE_QUOTE_LABEL = "task-source-quote"
TASK_SOURCE_LABEL_KEYS = (
    TASK_SOURCE_LABEL,
    TASK_SOURCE_META_LABEL,
    TASK_SOURCE_URL_LABEL,
    TASK_SOURCE_QUOTE_LABEL,
)

#: The board's cap on a label's value (``omnigent.factory.tickets.LABEL_VALUE_MAX_CHARS``).
LABEL_VALUE_MAX_CHARS = 256
#: The longest quote a source keeps; a longer one is cut and ends with an ellipsis.
QUOTE_MAX_CHARS = 250

AGENT_KIND = "agent"
CHAT_KIND = "chat"
PERSON_KIND = "person"
SCHEDULE_KIND = "schedule"

#: Each kind and the name a task row shows for it.
SOURCE_KIND_NAMES: dict[str, str] = {
    "slack": "Slack",
    "gmail": "Gmail",
    "github": "GitHub",
    "pagerduty": "PagerDuty",
    "jira": "Jira",
    "linear": "Linear",
    "google_calendar": "Google Calendar",
    CHAT_KIND: "Chat",
    AGENT_KIND: "Another agent",
    PERSON_KIND: "You",
    SCHEDULE_KIND: "Schedule",
}

#: A person's source as it reads on a board other than the one they filed it on.
SHARED_PERSON_NAME = "Someone"

# The longest each text field starts at in the meta label, before the whole is fitted.
_FIELD_MAX_CHARS = {"name": 60, "where": 80, "who": 80, "automation_name": 80}
_ELLIPSIS = "…"


def _clean(value: str | None) -> str | None:
    """*value* on one line with its spacing collapsed, or ``None`` when blank."""
    if value is None:
        return None
    tidy = " ".join(value.split())
    return tidy or None


def _cut(value: str, max_chars: int) -> str:
    if len(value) <= max_chars:
        return value
    return value[: max(max_chars - 1, 0)].rstrip() + _ELLIPSIS


@dataclass(frozen=True)
class TaskSource:
    """One task's source, as the Tasks list shows it."""

    kind: str
    name: str
    where: str | None = None
    who: str | None = None
    when: int | None = None
    url: str | None = None
    quote: str | None = None
    automation_id: str | None = None
    automation_name: str | None = None

    def with_item(
        self, *, url: str | None = None, who: str | None = None, quote: str | None = None
    ) -> TaskSource:
        """This source with the item's *url*, author (*who*) and *quote*, where given."""
        return TaskSource(
            kind=self.kind,
            name=self.name,
            where=self.where,
            who=_clean(who) or self.who,
            when=self.when,
            url=(url or "").strip() or self.url,
            quote=_clean(quote) or self.quote,
            automation_id=self.automation_id,
            automation_name=self.automation_name,
        )

    def labels(self) -> list[dict[str, str]]:
        """The ticket labels that record this source, each within the board's cap."""
        labels = [
            {"key": TASK_SOURCE_LABEL, "value": self.kind},
            {"key": TASK_SOURCE_META_LABEL, "value": self._meta()},
        ]
        url = (self.url or "").strip()
        # A link cut to fit would point somewhere else, so a long one is left out.
        if url and len(url) <= LABEL_VALUE_MAX_CHARS:
            labels.append({"key": TASK_SOURCE_URL_LABEL, "value": url})
        quote = _clean(self.quote)
        if quote:
            labels.append({"key": TASK_SOURCE_QUOTE_LABEL, "value": _cut(quote, QUOTE_MAX_CHARS)})
        return labels

    def _meta(self) -> str:
        fields: dict[str, Any] = {
            "name": _clean(self.name),
            "where": _clean(self.where),
            "who": _clean(self.who),
            "when": self.when,
            "automation_id": self.automation_id,
            "automation_name": _clean(self.automation_name),
        }
        meta = {key: value for key, value in fields.items() if value is not None}
        for key, max_chars in _FIELD_MAX_CHARS.items():
            if key in meta:
                meta[key] = _cut(meta[key], max_chars)
        encoded = _encode(meta)
        # Escaped characters can still run it over, so the longest text gives way.
        while len(encoded) > LABEL_VALUE_MAX_CHARS:
            texts = [key for key in _FIELD_MAX_CHARS if key in meta]
            if not texts:
                meta.pop("automation_id", None)
                encoded = _encode(meta)
                break
            longest = max(texts, key=lambda key: len(meta[key]))
            shorter = len(meta[longest]) - (len(encoded) - LABEL_VALUE_MAX_CHARS) - 1
            if shorter < 1:
                del meta[longest]
            else:
                meta[longest] = _cut(meta[longest], shorter)
            encoded = _encode(meta)
        return encoded


def _encode(meta: Mapping[str, Any]) -> str:
    return json.dumps(meta, separators=(",", ":"), ensure_ascii=False)


def kind_name(kind: str) -> str:
    return SOURCE_KIND_NAMES.get(kind, kind)


def source_labels(source: TaskSource | None) -> list[dict[str, str]]:
    """The labels recording *source*; none without one."""
    return source.labels() if source is not None else []


def task_source(labels: Iterable[Mapping[str, Any]]) -> dict[str, Any] | None:
    """The source a ticket's labels record, as ``GET /v1/factory/tasks`` returns it.

    ``None`` when they record none, as for a task filed before sources were kept.
    """
    values = {
        label.get("key"): label.get("value") or ""
        for label in labels
        if label.get("key") in TASK_SOURCE_LABEL_KEYS
    }
    kind = values.get(TASK_SOURCE_LABEL)
    if not kind:
        return None
    try:
        meta = json.loads(values.get(TASK_SOURCE_META_LABEL) or "{}")
    except ValueError:
        meta = {}
    if not isinstance(meta, dict):
        meta = {}

    def text(key: str) -> str | None:
        value = meta.get(key)
        return value if isinstance(value, str) and value else None

    when = meta.get("when")
    automation_id = text("automation_id")
    return {
        "kind": kind,
        "name": text("name") or kind_name(kind),
        "where": text("where"),
        "who": text("who"),
        "when": when if isinstance(when, int) and not isinstance(when, bool) else None,
        "url": values.get(TASK_SOURCE_URL_LABEL) or None,
        "quote": values.get(TASK_SOURCE_QUOTE_LABEL) or None,
        "automation": (
            {"id": automation_id, "name": text("automation_name")}
            if automation_id is not None
            else None
        ),
    }


def task_source_kind(labels: Iterable[Mapping[str, Any]]) -> str | None:
    return next(
        (label.get("value") or None for label in labels if label.get("key") == TASK_SOURCE_LABEL),
        None,
    )


def inherited_source_labels(
    parent_labels: Iterable[Mapping[str, Any]],
) -> list[dict[str, str]]:
    """The source labels a sub-task or follow-up copies from its parent's labels."""
    copied = [
        {"key": str(label["key"]), "value": str(label.get("value") or "")}
        for label in parent_labels
        if label.get("key") in TASK_SOURCE_LABEL_KEYS
    ]
    return copied if any(label["key"] == TASK_SOURCE_LABEL for label in copied) else []


def shared_source_labels(
    parent_labels: Iterable[Mapping[str, Any]],
) -> list[dict[str, str]]:
    """The source labels a ticket filed on another board copies from its parent's.

    Who asked and what they said stay on their own board, as does a chat's or person's link.
    A person's "You" would name whoever reads the other board, so it becomes "Someone" there.
    """
    source = task_source(parent_labels)
    if source is None:
        return []
    automation = source["automation"] or {}
    private_link = source["kind"] in ("chat", "person")
    return TaskSource(
        kind=source["kind"],
        name=SHARED_PERSON_NAME if source["kind"] == PERSON_KIND else source["name"],
        where=source["where"],
        when=source["when"],
        url=None if private_link else source["url"],
        automation_id=automation.get("id"),
        automation_name=automation.get("name"),
    ).labels()


def has_source(labels: Iterable[Mapping[str, Any]]) -> bool:
    return any(label.get("key") == TASK_SOURCE_LABEL for label in labels)


def automation_source(
    task: ScheduledTask,
    *,
    when: int | None,
    url: str | None = None,
    who: str | None = None,
    quote: str | None = None,
) -> TaskSource:
    """A task an automation filed: the service its trigger watches, else ``schedule``."""
    from omnigent.server.scheduled.schedule import trigger_service_name

    service = trigger_service_name(task.prompt)
    kind = _service_kind(service) if service is not None else None
    return TaskSource(
        kind=kind or SCHEDULE_KIND,
        name=kind_name(kind or SCHEDULE_KIND),
        where=_trigger_scope(task.prompt) if kind is not None else None,
        when=when,
        automation_id=task.id,
        automation_name=task.name,
    ).with_item(url=url, who=who, quote=quote)


def agent_source(agent: str | None, *, when: int | None) -> TaskSource:
    """A task another agent asked for, named for that agent when it's known."""
    name = _clean(agent)
    return TaskSource(kind=AGENT_KIND, name=name or kind_name(AGENT_KIND), who=name, when=when)


def chat_source(person: str | None, *, when: int | None, quote: str | None) -> TaskSource:
    """A task a person gave the agent in its chat, with what they said when it's known."""
    return TaskSource(
        kind=CHAT_KIND, name=kind_name(CHAT_KIND), who=person, when=when, quote=_clean(quote)
    )


def person_source(user_id: str | None, *, when: int | None) -> TaskSource:
    """A task a person filed themselves, from the Tasks page."""
    return TaskSource(kind=PERSON_KIND, name=kind_name(PERSON_KIND), who=user_id, when=when)


def _service_kind(service: str) -> str | None:
    from omnigent.server.scheduled.trigger_templates import TRIGGER_SOURCES, TRIGGER_TEMPLATES

    return next(
        (source for source in TRIGGER_SOURCES if TRIGGER_TEMPLATES[source]["service"] == service),
        None,
    )


_TRIGGER_HEADER_PREFIX = "<!-- omnigent-trigger v"


def _trigger_scope(prompt: str) -> str | None:
    """What a trigger automation watches in its service, such as a channel or a repo.

    Read from the trigger form's saved header. A scope that names people, as a Slack DM
    trigger's sender does, isn't a place, so it's left out.
    """
    from omnigent.server.scheduled.trigger_templates import TRIGGER_TEMPLATES

    if not prompt.startswith(_TRIGGER_HEADER_PREFIX):
        return None
    first_line = prompt.split("\n", 1)[0].removesuffix(" -->")
    _version, _, encoded = first_line[len(_TRIGGER_HEADER_PREFIX) :].partition(" ")
    try:
        config = json.loads(encoded)
    except ValueError:
        return None
    if not isinstance(config, dict):
        return None
    template = TRIGGER_TEMPLATES.get(str(config.get("source")))
    scope = config.get("scope")
    if template is None or not isinstance(scope, str):
        return None
    event = next((item for item in template["events"] if item["id"] == config.get("event")), None)
    if event is not None and "scope_label" in event:
        return None
    return _clean(scope)
