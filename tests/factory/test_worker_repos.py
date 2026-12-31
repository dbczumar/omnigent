"""Which repo links a task's worker may be cloned from, and which repo a task names."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from omnigent.factory.ticket_store import EventActor, TicketEvent
from omnigent.factory.worker_repos import agent_repository, task_repository, unsafe_url_reason


@dataclass
class _Ticket:
    labels: list[dict[str, str]] = field(default_factory=list)
    description: str = ""


@dataclass
class _Project:
    config: dict[str, Any]
    id: str = "p1"


def _reply(text: str, position: int) -> TicketEvent:
    return TicketEvent(
        workspace_id=1,
        project_id="p1",
        ticket_id="t1",
        id=f"e{position}",
        position=position,
        kind="comment",
        actor=EventActor(user_id="alice@example.com"),
        payload={"text": text},
        created_at=position,
        notification_state=0,
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/team/app",
        "https://github.com/team/app.git",
        "https://git.example.com:8443/team/app.git",
        "git@github.com:team/app.git",
    ],
)
def test_plain_https_and_ssh_links_may_be_cloned(url: str) -> None:
    assert unsafe_url_reason(url) is None


@pytest.mark.parametrize(
    "url",
    [
        "ext::sh -c touch% /tmp/pwned",
        "ext::sh",
        "file:///tmp/team/app.git",
        "/tmp/team/app.git",
        "../app",
        "-uhttps://git.example.com/team/app.git",
        "--upload-pack=touch",
        "git@-oProxyCommand=touch:team/app.git",
        "https://-x.example.com/team/app.git",
        "https://git.example.com/team/-app.git",
        "https://git.example.com/team/../app.git",
        "https://git.example.com/team/app.git\x00",
        "https://git.example.com/team/app\tgit",
        "https://git.example.com/team app.git",
        "http://git.example.com/team/app.git",
        "",
    ],
)
def test_other_transports_options_and_odd_characters_are_refused(url: str) -> None:
    assert unsafe_url_reason(url) is not None


def test_a_repository_label_the_host_mustnt_clone_says_why() -> None:
    ticket = _Ticket(labels=[{"key": "repository", "value": "file:///tmp/app.git"}])

    repo, why = task_repository(ticket, [])  # type: ignore[arg-type]

    assert repo is None
    assert why == "its repository label: it isn't an https:// or git@ link"


def test_a_reply_with_a_github_page_link_names_the_repo() -> None:
    comments = [_reply("Here: https://github.com/team/app/", 5), _reply("hm", 4)]

    repo, why = task_repository(_Ticket(), comments, asked_at=3)  # type: ignore[arg-type]

    assert why is None and repo is not None
    assert repo.url == "https://github.com/team/app"
    assert repo.repo_name == "app"


def test_a_reply_before_the_ask_or_with_an_unsafe_link_names_none() -> None:
    comments = [
        _reply("git@-oProxyCommand=x:team/app.git", 5),
        _reply("https://github.com/team/app", 2),
    ]

    assert task_repository(_Ticket(), comments, asked_at=3) == (None, None)  # type: ignore[arg-type]


def test_a_pull_request_link_in_a_description_isnt_a_repo() -> None:
    ticket = _Ticket(description="See https://github.com/team/app/pull/12 for context.")

    assert task_repository(ticket, []) == (None, None)  # type: ignore[arg-type]


def test_an_agents_default_repo_the_host_mustnt_clone_is_ignored() -> None:
    unsafe = _Project(config={"repository": {"url": "git@-oProxyCommand=x:team/app.git"}})
    safe = _Project(config={"repository": {"url": "https://github.com/team/app.git"}})

    assert agent_repository(unsafe) is None  # type: ignore[arg-type]
    repo = agent_repository(safe)  # type: ignore[arg-type]
    assert repo is not None and repo.url == "https://github.com/team/app.git"
