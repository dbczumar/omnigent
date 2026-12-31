"""Which repo links a task's worker may be cloned from, and which repo a task names."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from omnigent.factory.signoffs import NEEDS_HUMAN_LABEL
from omnigent.factory.ticket_store import EventActor, TicketEvent
from omnigent.factory.worker_repos import (
    NO_REPOSITORY_ASK,
    agent_repository,
    answering_sessions,
    replied_since,
    repository_ask_answered,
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
    ticket = _Ticket(labels=[{"key": "repository", "value": "team/app"}])
    comments = [_reply("Use https://github.com/team/app", 5)]

    repo, why = task_repository(ticket, comments, asked_at=3)  # type: ignore[arg-type]

    assert why is None and repo is not None
    assert repo.url == "https://github.com/team/app"


def test_a_description_link_names_the_repo_over_a_label_that_wont_do() -> None:
    ticket = _Ticket(
        labels=[{"key": "repository", "value": "team/app"}],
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


@pytest.mark.parametrize(
    ("description", "branch"),
    [
        ("Repo: github.com/team/app on branch main.", "main"),
        ("Work in github.com/team/app.git, branch: release", "release"),
        ("Fix the docs in (github.com/team/app/).", None),
    ],
)
def test_a_repo_link_with_no_scheme_in_a_description_names_the_repo(
    description: str, branch: str | None
) -> None:
    repo, why = task_repository(_Ticket(description=description), [])  # type: ignore[arg-type]

    assert why is None and repo is not None
    assert repo.url.removesuffix(".git") == "https://github.com/team/app"
    assert repo.branch == branch


def test_a_full_repo_link_outweighs_a_bare_path_in_a_description() -> None:
    description = "Fix https://github.com/team/app per docs.python.org/3/library first."
    repo, why = task_repository(_Ticket(description=description), [])  # type: ignore[arg-type]

    assert why is None and repo is not None and repo.url == "https://github.com/team/app"
    two = "Port https://github.com/team/app to https://github.com/team/new."
    assert task_repository(_Ticket(description=two), []) == (None, None)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "description",
    [
        "Follow https://docs.example.com/guides/export and fix github.com/team/app.",
        "Fix git@github.com:team/app.git as https://wiki.example.com/team/notes says.",
        "Per https://docs.example.com/a/b, update gitlab.com/team/app.",
    ],
)
def test_a_forge_repo_outweighs_a_full_link_elsewhere_in_a_description(description: str) -> None:
    repo, why = task_repository(_Ticket(description=description), [])  # type: ignore[arg-type]

    assert why is None and repo is not None
    assert repo.repo_name == "app"


@pytest.mark.parametrize(
    "description",
    [
        "Port github.com/team/app to gitlab.com/team/new per https://docs.example.com/a/b.",
        "Port github.com/team/app to https://gitlab.com/team/new per https://docs.example.com/a/b.",
        "Compare https://docs.example.com/guides/export with https://wiki.example.com/team/notes.",
    ],
)
def test_two_forge_repos_or_two_links_off_any_forge_name_neither(description: str) -> None:
    assert task_repository(_Ticket(description=description), []) == (None, None)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "description",
    [
        "Fix github.com/team/app (clone https://github.com/team/app.git).",
        "Fix GitHub.com/team/app, see https://github.com/team/app/.",
        "Fix git@github.com:team/app.git, mirrored at github.com/team/app.",
    ],
)
def test_one_repo_written_two_ways_is_one_repo(description: str) -> None:
    repo, why = task_repository(_Ticket(description=description), [])  # type: ignore[arg-type]

    assert why is None and repo is not None and repo.repo_name == "app"


@pytest.mark.parametrize(
    "description",
    [
        "Fix https://github.com/team/app; make a token at github.com/settings/tokens.",
        "Fix https://git.corp.example/team/app.git; make a token at github.com/settings/tokens.",
        "Fix https://git.corp.example/team/app.git per docs.python.org/3/library first.",
    ],
)
def test_a_forge_site_page_or_bare_path_doesnt_outweigh_a_full_repo_link(
    description: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnigent.git_providers import reset_for_tests

    for name in ("GH_HOST", "GITLAB_HOST", "GLAB_HOST"):
        monkeypatch.delenv(name, raising=False)
    reset_for_tests()

    repo, why = task_repository(_Ticket(description=description), [])  # type: ignore[arg-type]

    assert why is None and repo is not None and repo.repo_name == "app"


def test_a_provider_host_with_a_port_is_a_code_host(monkeypatch: pytest.MonkeyPatch) -> None:
    from omnigent.git_providers import reset_for_tests

    monkeypatch.setenv("OMNIGENT_GIT_PROVIDER_GITLAB_HOSTS", "gitlab.corp.example:8443")
    monkeypatch.delenv("GITLAB_HOST", raising=False)
    monkeypatch.delenv("GLAB_HOST", raising=False)
    reset_for_tests()
    description = (
        "Per https://docs.example.com/a/b, fix https://gitlab.corp.example:8443/team/app."
    )

    repo, why = task_repository(_Ticket(description=description), [])  # type: ignore[arg-type]

    assert why is None and repo is not None and repo.repo_name == "app"


@pytest.mark.parametrize(
    "description",
    [
        "See github.com/team/app/pull/3 for context.",
        "It's team/app.",
        "Read docs/guide/setup.md first.",
        "github.com/-x/app",
    ],
)
def test_a_pull_request_path_or_owner_repo_with_no_host_isnt_a_repo(description: str) -> None:
    assert task_repository(_Ticket(description=description), []) == (None, None)  # type: ignore[arg-type]


def test_a_repository_label_or_reply_with_no_scheme_names_the_repo() -> None:
    labeled = _Ticket(labels=[{"key": "repository", "value": "github.com/team/app#dev"}])
    replied = [_reply("github.com/team/app", 5)]

    by_label, label_why = task_repository(labeled, [])  # type: ignore[arg-type]
    by_reply, reply_why = task_repository(_Ticket(), replied, asked_at=3)  # type: ignore[arg-type]

    assert label_why is None and by_label is not None
    assert (by_label.url, by_label.branch) == ("https://github.com/team/app", "dev")
    assert reply_why is None and by_reply is not None
    assert by_reply.url == "https://github.com/team/app"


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


def test_a_clear_of_the_repo_ask_answers_it_only_from_a_person_or_the_lead() -> None:
    def cleared_by(actor: EventActor) -> TicketEvent:
        event = _reply("", 6, actor)
        return TicketEvent(
            **{**event.__dict__, "kind": "updated", "payload": {"changes": {"labels": []}}}
        )

    person = EventActor(user_id="alice@example.com")
    worker = EventActor(user_id="alice@example.com", session_id="worker")
    lead = EventActor(user_id="alice@example.com", session_id="lead")

    def answered(actor: EventActor) -> bool:
        return repository_ask_answered([], [], 3, {"lead"}, [cleared_by(actor)])

    assert answered(person) and answered(lead)
    assert not answered(worker)
    # A clear before the ask, or none seen, answers nothing.
    assert not repository_ask_answered([], [], 7, {"lead"}, [cleared_by(person)])


def test_a_later_label_edit_doesnt_hide_who_cleared_the_repo_ask() -> None:
    asking = [{"key": NEEDS_HUMAN_LABEL, "value": f"{NO_REPOSITORY_ASK} which?"}]
    stuck = [{"key": "stuck", "value": "no host"}]

    def edit(position: int, labels: list[dict[str, str]], actor: EventActor) -> TicketEvent:
        event = _reply("", position, actor)
        return TicketEvent(
            **{**event.__dict__, "kind": "updated", "payload": {"changes": {"labels": labels}}}
        )

    person = EventActor(user_id="alice@example.com")
    server = EventActor(user_id="alice@example.com", session_id="server")
    worker = EventActor(user_id="alice@example.com", session_id="worker")
    # Newest first: the server's later stuck flag comes before the person's clear.
    cleared_then_flagged = [edit(9, stuck, server), edit(6, [], person), edit(4, asking, server)]
    assert repository_ask_answered([], [], 3, (), cleared_then_flagged)
    # A worker's clear stays a worker's, whoever edits the labels after it.
    worker_cleared = [edit(9, stuck, person), edit(6, [], worker)]
    assert not repository_ask_answered([], [], 3, (), worker_cleared)
    # Asked again and cleared again: the last clear is the one that counts.
    reasked = [edit(9, [], worker), edit(7, asking, server), edit(6, [], person)]
    assert not repository_ask_answered([], [], 3, (), reasked)
