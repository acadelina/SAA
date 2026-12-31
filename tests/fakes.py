"""Test doubles for the consumer's Redis and storage interfaces, and for the LLM."""

from __future__ import annotations

import copy
import json
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from shifting_hulls.interfaces import (
    InsertOutcome,
    PendingRecord,
    StreamRecord,
)


@dataclass
class FakeStreamSource:
    """Return prepared batches, one per call, then empty batches.

    Pending batches simulate entries this consumer read but did not ack.
    Stale batches simulate entries claimed from another consumer.
    """

    batches: list[list[StreamRecord]]
    pending_batches: list[list[PendingRecord]] = field(default_factory=list)
    stale_batches: list[list[PendingRecord]] = field(default_factory=list)
    acks: list[tuple[str, str]] = field(default_factory=list)
    calls: int = field(default=0, init=False)
    pending_calls: int = field(default=0, init=False)
    claim_calls: int = field(default=0, init=False)

    def read(
        self, streams: Sequence[str], block_ms: int, count: int
    ) -> list[StreamRecord]:
        if self.calls >= len(self.batches):
            return []
        batch = self.batches[self.calls]
        self.calls += 1
        return list(batch)

    def read_pending(
        self, streams: Sequence[str], count: int
    ) -> list[PendingRecord]:
        if self.pending_calls >= len(self.pending_batches):
            return []
        batch = self.pending_batches[self.pending_calls]
        self.pending_calls += 1
        return list(batch)

    def claim_stale(
        self, streams: Sequence[str], min_idle_ms: int, count: int
    ) -> list[PendingRecord]:
        if self.claim_calls >= len(self.stale_batches):
            return []
        batch = self.stale_batches[self.claim_calls]
        self.claim_calls += 1
        return list(batch)

    def ack(self, stream: str, entry_id: str) -> None:
        self.acks.append((stream, entry_id))

    def close(self) -> None:
        pass


@dataclass
class FakeStore:
    """In-memory store with the same contract as PostgreSQL.

    Raw rows are keyed on (stream, entry_id) and clean rows on (stream, clean
    key). A transaction snapshots the tables and restores them if the block
    raises, so atomicity can be tested without a database.
    """

    raw: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    raw_hashes: dict[tuple[str, str], str] = field(default_factory=dict)
    clean: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    quarantine: dict[tuple[str, str], tuple[dict[str, Any], str]] = field(
        default_factory=dict
    )
    transactions: int = field(default=0, init=False)
    fail_clean_next: bool = field(default=False, init=False)
    fail_quarantine_next: bool = field(default=False, init=False)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        snapshot = (
            dict(self.raw),
            dict(self.raw_hashes),
            dict(self.clean),
            dict(self.quarantine),
        )
        try:
            yield
        except Exception:
            self.raw, self.raw_hashes, self.clean, self.quarantine = snapshot
            raise
        self.transactions += 1

    def insert_raw(
        self,
        stream: str,
        entry_id: str,
        payload_sha256: str,
        payload: Mapping[str, Any],
    ) -> InsertOutcome:
        key = (stream, entry_id)
        if key in self.raw:
            if self.raw_hashes[key] == payload_sha256:
                return InsertOutcome.duplicate
            return InsertOutcome.conflict
        self.raw[key] = dict(payload)
        self.raw_hashes[key] = payload_sha256
        return InsertOutcome.inserted

    def insert_clean(
        self, stream: str, message_id: str, row: Mapping[str, Any]
    ) -> InsertOutcome:
        if self.fail_clean_next:
            self.fail_clean_next = False
            raise RuntimeError("simulated clean insert failure")
        key = (stream, message_id)
        if key not in self.clean:
            self.clean[key] = dict(row)
            return InsertOutcome.inserted
        if self.clean[key] == dict(row):
            return InsertOutcome.duplicate
        return InsertOutcome.conflict

    def insert_quarantine(
        self,
        stream: str,
        message_id: str,
        payload: Mapping[str, Any],
        reason: str,
    ) -> None:
        if self.fail_quarantine_next:
            self.fail_quarantine_next = False
            raise RuntimeError("simulated quarantine failure")
        self.quarantine.setdefault((stream, message_id), (dict(payload), reason))

    def close(self) -> None:
        pass


# -- The LLM ---------------------------------------------------------------------

#: The model id the fake LLM answers as, and the settings that ask for it.
FAKE_MODEL = "fake-model"


def llm_reply(
    *calls: tuple[str, Any],
    content: str = "",
    finish_reason: str | None = None,
    model: str = FAKE_MODEL,
) -> SimpleNamespace:
    """A chat completion with the given ``(tool, arguments)`` calls; a str is sent as is."""
    tool_calls = [
        SimpleNamespace(
            id=f"call-{number}",
            type="function",
            function=SimpleNamespace(
                name=name,
                arguments=arguments if isinstance(arguments, str) else json.dumps(arguments),
            ),
        )
        for number, (name, arguments) in enumerate(calls, start=1)
    ]
    message = SimpleNamespace(content=content, tool_calls=tool_calls or None)
    finish = finish_reason or ("tool_calls" if tool_calls else "stop")
    choice = SimpleNamespace(message=message, finish_reason=finish)
    return SimpleNamespace(model=model, choices=[choice], usage=None)


class FakeChatCompletions:
    """Plays back scripted replies (or raises scripted errors) and keeps every request."""

    def __init__(self, replies: Sequence[Any]) -> None:
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []

    def _next(self, request: dict[str, Any]) -> Any:
        self.requests.append(copy.deepcopy(request))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply(request) if callable(reply) else reply


class FakeAsyncLLM(FakeChatCompletions):
    """An ``AsyncOpenAI`` stand-in: ``client.chat.completions.create`` is async."""

    def __init__(self, replies: Sequence[Any]) -> None:
        super().__init__(replies)
        self.chat = SimpleNamespace(completions=self)

    async def create(self, **request: Any) -> Any:
        return self._next(request)


class FakeSyncLLM(FakeChatCompletions):
    """An ``OpenAI`` stand-in."""

    def __init__(self, replies: Sequence[Any]) -> None:
        super().__init__(replies)
        self.chat = SimpleNamespace(completions=self)

    def create(self, **request: Any) -> Any:
        return self._next(request)


def shortlist_then_top_k(request: dict[str, Any]) -> SimpleNamespace:
    """A model that reads the shortlist and submits its first K eligible hulls.

    Asks for the shortlist when no tool has answered yet; its plans therefore
    equal the scorer's, like the stub agent's.
    """
    last = request["messages"][-1]
    if last["role"] != "tool":
        return llm_reply(("get_shortlist", {"m": 1000, "eligible_only": True}))
    shortlist = json.loads(last["content"])
    items = [
        {"imo": hull["imo"], "reason": f"rank {hull['rank']}"}
        for hull in shortlist["hulls"]
        if hull["eligible"]
    ][: shortlist["budget"]]
    return llm_reply(("submit_inspection_plan", {"items": items}))
