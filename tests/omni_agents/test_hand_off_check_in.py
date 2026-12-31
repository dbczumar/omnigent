"""When a started hand-off's quiet stretch earns a check-in, and how often."""

from __future__ import annotations

import time
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
import sqlalchemy as sa

from omnigent.db.db_models import SqlConversation, SqlConversationItem
from omnigent.entities.conversation import FAILURE_WATCH_ORIGIN, MessageData, NewConversationItem
from omnigent.omni_agents import hand_off_check_in as check_in
from omnigent.omni_agents.hand_off_check_in import (
    CHECK_IN_BACKOFF_AFTER,
    CHECK_IN_BACKOFF_SECONDS,
    CHECK_IN_EVERY_SECONDS,
    CHECK_IN_FIRST_SECONDS,
    CHECK_IN_WHAT,
    PUSH_STALL_SECONDS,
    PUSH_STALL_WHAT,
    _gap,
    _quiet_since,
    due_check_in,
    pending_push,
    push_reported,
)
from omnigent.omni_agents.hand_offs import HAND_OFF_CHAT_LABEL, HAND_OFF_THREAD_LABEL
from omnigent.stores.conversation_store.sqlalchemy_store import SqlAlchemyConversationStore
from omnigent.stores.session_pull_request_store import (
    PullRequestReport,
    SessionPullRequestStore,
)

_THREAD = "a" * 32
_MARKER = "Check-in on hand-off t1."


def test_check_ins_come_every_half_hour_then_back_off() -> None:
    assert _gap(0) == CHECK_IN_FIRST_SECONDS
    assert [_gap(n) for n in range(1, CHECK_IN_BACKOFF_AFTER)] == [CHECK_IN_EVERY_SECONDS] * (
        CHECK_IN_BACKOFF_AFTER - 1
    )
    assert _gap(CHECK_IN_BACKOFF_AFTER) == _gap(50) == CHECK_IN_BACKOFF_SECONDS
    # A week-long quiet hand-off gets a few dozen lines at most.
    elapsed, count = CHECK_IN_FIRST_SECONDS, 0
    while elapsed < 7 * 24 * 3600:
        count += 1
        elapsed += _gap(count)
    assert count < 90


def _say(store: SqlAlchemyConversationStore, chat: str, text: str, *, watch: bool = False) -> None:
    data = MessageData(
        role="user",
        content=[{"type": "input_text", "text": text}],
        origin=FAILURE_WATCH_ORIGIN if watch else None,
    )
    store.append(chat, [NewConversationItem(response_id="r", type="message", data=data)])


@pytest.mark.parametrize("heard", [False, True])
def test_quiet_counts_from_the_agents_last_message_and_its_check_ins(
    db_uri: str, heard: bool
) -> None:
    store = SqlAlchemyConversationStore(db_uri)
    chat = store.create_conversation(title="Omni", agent_id="b" * 32).id
    sent = time.time() - 60
    _say(store, chat, "A person's message doesn't end the quiet.")
    _say(store, chat, f"[System: Hand-off check-in after 20 min]\n…\n{_MARKER}", watch=True)
    # The same text without the watch's origin is the person's, not a check-in.
    _say(store, chat, f"[System: Hand-off check-in after 20 min]\n…\n{_MARKER}")
    if heard:
        _say(store, chat, f"[Message from session {_THREAD}]\nStill on it.")
    quiet = _quiet_since(store, chat, {_THREAD}, _MARKER, sent)
    assert quiet is not None
    since, count = quiet
    assert count == (0 if heard else 1)
    assert since >= sent


_CLAIMS = [
    "Fixed the failed test, pushing now.",
    "No lint errors, pushing next.",
    "The worker hasn't reported yet; it'll push the fix next.",
    "Tests pass. I\u2019ll open a PR shortly.",
    "About to push the branch.",
    "Rebased, will push in a minute.",
    "Opening the pull request now.",
]
_NOT_CLAIMS = [
    "The push was rejected by the remote.",
    "Push is blocked: remote denied",
    "git push origin main returned 403",
    "I pushed back on the design",
    "Done, opened https://github.com/o/r/pull/3",
    "Pushing now. Opened https://github.com/o/r/pull/3 for review.",
    "Created a branch and a PR",
    "PR is ready for review",
    "Pushed the fix to main.",
    "Couldn't push: the hook timed out, so I'll push again after lunch.",
    "Still reading the logs.",
]


@pytest.mark.parametrize("text", _CLAIMS)
def test_a_push_on_its_way_is_a_pending_claim(text: str) -> None:
    assert pending_push(text)


@pytest.mark.parametrize("text", _NOT_CLAIMS)
def test_done_failed_or_unrelated_work_is_no_pending_claim(text: str) -> None:
    assert not pending_push(text)


@pytest.mark.parametrize(
    ("text", "reported"),
    [
        ("push rejected, need creds", True),
        ("The push was rejected: the remote denied it.", True),
        ("git push origin main returned 403", True),
        ("It hasn't been pushed yet.", True),
        ("Couldn't push to the remote.", True),
        ("The push timed out after ten minutes.", True),
        ("! [remote rejected] main -> main (pre-receive hook declined)", True),
        # A stray "hasn't" or "not yet" isn't word that the push didn't happen.
        ("The worker hasn't reported yet; it'll push the fix next.", False),
        ("Not yet sure about the name; pushing next.", False),
        ("Fixed the failed test, pushing now.", False),
        ("I pushed back on the design", False),
    ],
)
def test_word_that_a_push_failed_is_tied_to_the_push(text: str, reported: bool) -> None:
    assert push_reported(text) is reported


_PR = "https://github.com/o/r/pull/7"


class _Events:
    def __init__(self, urls: dict[str, list[str]]) -> None:
        self.urls = urls
        self.reads = 0

    def list_events_of_kind(self, _project: str, ticket_id: str, kind: str, **_: Any) -> Any:
        assert kind == "output"
        self.reads += 1
        return SimpleNamespace(
            items=[
                SimpleNamespace(payload={"type": "pull_request", "url": url})
                for url in self.urls.get(ticket_id, [])
            ]
        )


class _Handoff:
    """A started hand-off whose chat and worker live in a real store; times are set back."""

    def __init__(self, db_uri: str, monkeypatch: pytest.MonkeyPatch, sent_ago: float) -> None:
        self.db_uri = db_uri
        self.store = SqlAlchemyConversationStore(db_uri)
        self.chat = self.store.create_conversation(title="Omni", agent_id="b" * 32).id
        self.worker = self.store.create_conversation(title="Worker", agent_id="c" * 32).id
        self.now = time.time()
        self.sender = SimpleNamespace(
            id=f"s{uuid.uuid4().hex[:8]}",
            project_id="omni",
            title="Fix the login test",
            created_at=self.now - sent_ago,
            labels=[
                {"key": HAND_OFF_CHAT_LABEL, "value": self.chat},
                {"key": HAND_OFF_THREAD_LABEL, "value": _THREAD},
            ],
        )
        self.receiver = SimpleNamespace(id="r1", project_id="deploys", labels=[])
        self.events = _Events({})
        self.factory = SimpleNamespace(tickets=self.events)
        monkeypatch.setattr(check_in, "_workers", lambda _factory, _receiver: {self.worker})
        self.worker_reads = 0
        list_items = self.store.list_items

        def counted(session_id: str, *args: Any, **kwargs: Any) -> Any:
            if session_id == self.worker:
                self.worker_reads += 1
            return list_items(session_id, *args, **kwargs)

        monkeypatch.setattr(self.store, "list_items", counted)

    def worker_says(self, text: str, ago: float) -> None:
        item = self.store.append(
            self.worker,
            [
                NewConversationItem(
                    response_id="w",
                    type="message",
                    data=MessageData(
                        role="assistant",
                        content=[{"type": "output_text", "text": text}],
                        agent="worker",
                    ),
                )
            ],
        )[0]
        at = int(self.now - ago)
        engine = sa.create_engine(self.db_uri)
        try:
            with engine.begin() as connection:
                connection.execute(
                    sa.update(SqlConversationItem)
                    .where(SqlConversationItem.id == item.id)
                    .values(created_at=at)
                )
                connection.execute(
                    sa.update(SqlConversation)
                    .where(SqlConversation.id == self.worker)
                    .values(updated_at=at)
                )
        finally:
            engine.dispose()

    def due(self, later: float = 0) -> Any:
        return due_check_in(
            self.factory,
            self.store,
            self.sender,
            self.receiver,
            agent="Deploys",
            reference="task 4",
            now=self.now + later,
        )


_STALE = PUSH_STALL_SECONDS + 60


def test_a_claimed_push_with_no_pull_request_is_reported_stalled_once(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    hand_off = _Handoff(db_uri, monkeypatch, sent_ago=_STALE + 60)
    hand_off.worker_says("Fixed the failed test, pushing now.", ago=_STALE)
    due = hand_off.due()
    assert due is not None and due.what == PUSH_STALL_WHAT
    assert int(due.quiet_seconds) == _STALE
    assert "said it was pushing" in due.body and "no pull request" in due.body
    assert "Fixed the failed test, pushing now." in due.body
    # It counts as a check-in, so the regular ones wait their gap after it.
    assert due.body.endswith(f"Check-in on hand-off {hand_off.sender.id}.")
    reads = hand_off.worker_reads
    _say(hand_off.store, hand_off.chat, f"[System: Hand-off stalled]\n{due.body}", watch=True)
    assert hand_off.due(later=60) is None
    assert hand_off.worker_reads == reads


@pytest.mark.parametrize(
    "evidence", ["ticket_output", "sender_output", "message_link", "session_link"]
)
def test_any_linked_pull_request_means_no_stall(
    db_uri: str, monkeypatch: pytest.MonkeyPatch, evidence: str
) -> None:
    hand_off = _Handoff(db_uri, monkeypatch, sent_ago=_STALE + 60)
    if evidence == "message_link":
        hand_off.worker_says(f"Opened {_PR} for the first half.", ago=_STALE + 30)
    hand_off.worker_says("No lint errors, pushing next.", ago=_STALE)
    if evidence == "ticket_output":
        hand_off.events.urls["r1"] = [_PR]
    elif evidence == "sender_output":
        hand_off.events.urls[hand_off.sender.id] = [_PR]
    elif evidence == "session_link":
        report = PullRequestReport(
            url=_PR,
            provider="github",
            host="github.com",
            repository="o/r",
            number=7,
            relationship="created",
            first_seen_at=1.0,
            last_seen_at=1.0,
        )
        SessionPullRequestStore(db_uri).apply_report(hand_off.worker, [report])
    assert hand_off.due() is None


@pytest.mark.parametrize(
    ("worker", "chat"),
    [
        ("Pushed the fix to main.", None),
        ("The push was rejected by the remote.", None),
        ("Fixed the failed test, pushing now.", "task 4: push rejected, need creds"),
        (
            "Fixed the failed test, pushing now.",
            f"[Message from session {_THREAD}]\nFix the login test: push is blocked.",
        ),
    ],
)
def test_a_push_already_reported_or_done_is_no_stall(
    db_uri: str, monkeypatch: pytest.MonkeyPatch, worker: str, chat: str | None
) -> None:
    hand_off = _Handoff(db_uri, monkeypatch, sent_ago=_STALE + 60)
    hand_off.worker_says(worker, ago=_STALE)
    if chat is not None:
        _say(hand_off.store, hand_off.chat, chat)
    assert hand_off.due() is None


def test_a_failed_push_reported_for_another_task_is_no_word_on_this_one(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    hand_off = _Handoff(db_uri, monkeypatch, sent_ago=_STALE + 60)
    hand_off.worker_says("Fixed the failed test, pushing now.", ago=_STALE)
    _say(hand_off.store, hand_off.chat, "task 9: push rejected, need creds")
    due = hand_off.due()
    assert due is not None and due.what == PUSH_STALL_WHAT


def test_a_young_claim_is_read_again_only_once_it_could_have_stalled(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    hand_off = _Handoff(db_uri, monkeypatch, sent_ago=_STALE + 60)
    hand_off.worker_says("Rebased, will push in a minute.", ago=60)
    assert hand_off.due() is None
    assert hand_off.worker_reads == 1
    # Passes until the claim is a stall window old read nothing, the PR included.
    for later in (60, 120, PUSH_STALL_SECONDS - 180):
        assert hand_off.due(later=later) is None
    assert hand_off.worker_reads == 1
    assert hand_off.events.reads == 2
    due = hand_off.due(later=PUSH_STALL_SECONDS)
    assert due is not None and due.what == PUSH_STALL_WHAT
    assert hand_off.worker_reads == 2


def test_a_worker_without_a_claim_is_read_once_a_stall_window_at_most(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    hand_off = _Handoff(db_uri, monkeypatch, sent_ago=_STALE + 60)
    hand_off.worker_says("Still reading the logs.", ago=_STALE)
    assert hand_off.due() is None
    # Nothing new on the worker's session: no read while it stays quiet.
    for later in (60, 120, 300):
        assert hand_off.due(later=later) is None
    assert hand_off.worker_reads == 1
    # It writes again: the next read waits a stall window from the last.
    hand_off.worker_says("Rebased, will push in a minute.", ago=-60)
    assert hand_off.due(later=120) is None
    assert hand_off.worker_reads == 1
    assert hand_off.due(later=PUSH_STALL_SECONDS + 120) is not None
    assert hand_off.worker_reads == 2
    assert hand_off.events.reads == 2


@pytest.mark.parametrize("linked", [False, True])
def test_a_check_in_checks_a_claimed_push_before_passing_it_on(
    db_uri: str, monkeypatch: pytest.MonkeyPatch, linked: bool
) -> None:
    hand_off = _Handoff(db_uri, monkeypatch, sent_ago=CHECK_IN_FIRST_SECONDS + 60)
    hand_off.worker_says("No lint errors, pushing next.", ago=60)
    if linked:
        hand_off.events.urls["r1"] = [_PR]
    due = hand_off.due()
    assert due is not None and due.what == CHECK_IN_WHAT
    if linked:
        assert f"Checked: the task has a pull request {_PR}." in due.body
    else:
        assert "Checked: the task has no pull request yet." in due.body
    assert "the engineer says it's nearly ready" in due.body


def test_a_check_in_without_a_claim_adds_no_check(
    db_uri: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    hand_off = _Handoff(db_uri, monkeypatch, sent_ago=CHECK_IN_FIRST_SECONDS + 60)
    hand_off.worker_says("Still reading the logs.", ago=60)
    due = hand_off.due()
    assert due is not None and due.what == CHECK_IN_WHAT
    assert "Checked:" not in due.body and "nearly ready" not in due.body
