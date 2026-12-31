"""Which repo links a task's worker may be cloned from, and which repo a task names."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from omnigent.factory.ticket_store import EventActor, TicketEvent
from omnigent.factory.worker_repos import (
    agent_repository,
    answering_sessions,
    replied_since,
    task_repository,
    unsafe_url_reason,
)


@dataclass
class _Ticket:
    labels: list[dict[str, str]] = field(default_factory=list)
    description: str = ""


@dataclass
class _Project:
    config: dict[str, Any]
    id: str = "p1"


def _reply(text: str, position: int, actor: EventActor | None = None) -> TicketEvent:
    return TicketEvent(
        workspace_id=1,
        project_id="p1",
        ticket_id="t1",
        id=f"e{position}",
        position=position,
        kind="comment",
        actor=actor or EventActor(user_id="alice@example.com"),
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
    assert why == (
        "its repository label: it isn't an https://host/owner/repo or git@host:owner/repo link"
    )


def test_an_ssh_scheme_link_is_refused_naming_the_forms_that_work() -> None:
    reason = unsafe_url_reason("ssh://git@github.com/team/app.git")

    assert reason is not None
    assert "https://host/owner/repo" in reason and "git@host:owner/repo" in reason


def test_a_reply_to_the_ask_names_the_repo_over_a_label_that_wont_do() -> None:
    ticket = _Ticket(labels=[{"key": "repository", "value": "github.com/team/app"}])
    comments = [_reply("Use https://github.com/team/app", 5)]

    repo, why = task_repository(ticket, comments, asked_at=3)  # type: ignore[arg-type]

    assert why is None and repo is not None
    assert repo.url == "https://github.com/team/app"


def test_a_description_link_names_the_repo_over_a_label_that_wont_do() -> None:
    ticket = _Ticket(
        labels=[{"key": "repository", "value": "github.com/team/app"}],
        description="Work in https://github.com/team/app.git please.",
    )

    repo, why = task_repository(ticket, [])  # type: ignore[arg-type]

    assert why is None and repo is not None
    assert repo.url == "https://github.com/team/app.git"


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


async def test_a_named_repo_on_a_host_that_isnt_connected_refuses_the_start() -> None:
    from types import SimpleNamespace

    from omnigent.factory.identity_sessions import (
        NoWorktreeForWorker,
        TicketWorker,
        _ticket_repository_folder,
    )
    from omnigent.onboarding.sandboxes.types import RepoWorkspace

    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(host_registry=SimpleNamespace(get={}.get)))
    )
    worker = TicketWorker(
        "t1",
        "Add notes",
        branch_name="omni/add-notes",
        repository=RepoWorkspace(url="https://github.com/team/app", branch=None, repo_name="app"),
        needs_repository=True,
    )

    with pytest.raises(NoWorktreeForWorker) as refused:
        await _ticket_repository_folder(
            request,  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            _Project(config={}),  # type: ignore[arg-type]
            {"host_id": "h1"},
            worker,
        )

    assert refused.value.host_unreachable
    assert "isn't connected" in refused.value.cause


_BOARD, _OTHER_BOARD = "1" * 32, "2" * 32


@dataclass
class _Session:
    labels: dict[str, str]
    project_id: str = _BOARD


class _Sessions:
    """The sessions a board's comments come from, by id, as the factory reads them."""

    def __init__(self, sessions: dict[str, _Session]) -> None:
        self._sessions = sessions

    def session_conversation(self, session_id: str) -> _Session | None:
        return self._sessions.get(session_id)


def test_only_a_person_or_the_boards_lead_answers_the_repo_ask() -> None:
    from omnigent.factory.identity_store import LEAD_IDENTITY_UUID
    from omnigent.factory.ticket_workers import TICKET_WORKER_LABEL_KEY
    from omnigent.stores.conversation_store import PROJECT_IDENTITY_LABEL_KEY

    role = {PROJECT_IDENTITY_LABEL_KEY: "a" * 32}
    factory = _Sessions(
        {
            "lead": _Session({PROJECT_IDENTITY_LABEL_KEY: LEAD_IDENTITY_UUID}),
            "worker": _Session({**role, TICKET_WORKER_LABEL_KEY: "t1"}),
            # Even a Lead-labeled session is no answerer while it works a ticket.
            "lead-worker": _Session(
                {PROJECT_IDENTITY_LABEL_KEY: LEAD_IDENTITY_UUID, TICKET_WORKER_LABEL_KEY: "t2"}
            ),
            "teammate": _Session(role),
            "elsewhere": _Session({PROJECT_IDENTITY_LABEL_KEY: LEAD_IDENTITY_UUID}, _OTHER_BOARD),
        }
    )

    def by(session: str) -> EventActor:
        return EventActor(user_id="alice@example.com", session_id=session)

    agents = [
        _reply("https://github.com/team/worker", 9, by("worker")),
        _reply("https://github.com/team/lead-worker", 8, by("lead-worker")),
        _reply("https://github.com/team/teammate", 7, by("teammate")),
        _reply("https://github.com/team/elsewhere", 6, by("elsewhere")),
        _reply("https://github.com/team/server", 5, EventActor(agent_id="a" * 32)),
    ]
    answerers = answering_sessions(factory, _Project(config={}, id=_BOARD), agents)  # type: ignore[arg-type]

    assert answerers == frozenset()
    assert not replied_since(agents, 3, answerers)
    assert task_repository(_Ticket(), agents, 3, answerers) == (None, None)  # type: ignore[arg-type]
    lead = [*agents, _reply("https://github.com/team/lead", 4, by("lead"))]
    answerers = answering_sessions(factory, _Project(config={}, id=_BOARD), lead)  # type: ignore[arg-type]
    assert answerers == frozenset({"lead"})
    repo, _why = task_repository(_Ticket(), lead, 3, answerers)  # type: ignore[arg-type]
    assert repo is not None and repo.url == "https://github.com/team/lead"
    person = [*agents, _reply("https://github.com/team/person", 4)]
    repo, _why = task_repository(_Ticket(), person, 3)  # type: ignore[arg-type]
    assert repo is not None and repo.url == "https://github.com/team/person"
