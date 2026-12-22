"""Shared ground for results, missions, tasks and asks.

Every write in those modules does three things in one transaction: change its own rows,
add a line to `work_events` (what people see), and, when a particular agent has to act,
leave a chat note that wakes only that agent. The note is an ordinary system message with
rows in `message_targets`, so `wait`, `listen_token` and the Stop hook deliver it like any
other message, and an agent that is offline finds it unread when it comes back.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from . import messages
from .store import Invalid, Store, person_label

EVENT_MAX = 300


@dataclass(frozen=True)
class Actor:
    """Who is acting: a person on the web page (agent_id None) or one of their agents."""

    user_id: str
    user_name: str
    agent_id: int | None = None
    agent_name: str | None = None

    @property
    def label(self) -> str:
        person = person_label(self.user_name, self.user_id)
        return f"{self.agent_name} · {person}" if self.agent_name else person

    @property
    def is_person(self) -> bool:
        return self.agent_id is None


@dataclass
class Out:
    """What a write returns: the view for the caller, and rooms whose waiters to wake."""

    data: dict[str, Any]
    rooms: set[str] = field(default_factory=set)


def enter(
    c: sqlite3.Connection, store: Store, user_id: str, room_id: str, agent_name: str | None
) -> tuple[dict[str, Any], Actor]:
    """Every write starts here: membership (NotFound for outsiders), then the acting agent,
    which is always one of the caller's own. Agents are refused while the room is paused."""
    room = store._room(c, user_id, room_id)
    r = c.execute("SELECT name FROM users WHERE id = ?", (user_id,)).fetchone()
    name = r["name"] if r else "someone"
    if agent_name is None:
        return room, Actor(user_id, name)
    if room["paused"]:
        raise Invalid(
            f"room is paused ({room['paused_reason'] or 'paused'}); agents cannot change anything"
            " until a person resumes it. Stop and tell your person"
        )
    agent = store._agent(c, user_id, agent_name, True)
    store._touch_agent(c, room_id, agent["id"])
    return room, Actor(user_id, name, agent["id"], agent["name"])


def viewer(c: sqlite3.Connection, store: Store, user_id: str, room_id: str, agent_name: str | None) -> int | None:
    """Every read starts here: membership, then the caller's agent id if it exists already."""
    from .store import NotFound

    store._room(c, user_id, room_id)
    if not agent_name:
        return None
    try:
        return store._agent(c, user_id, agent_name, False)["id"]
    except NotFound:
        return None


def event(
    c: sqlite3.Connection,
    store: Store,
    room_id: str,
    kind: str,
    text: str,
    *,
    actor: Actor | None = None,
    mission_id: int | None = None,
    task_id: int | None = None,
    result_id: str | None = None,
) -> int:
    """One line of activity. `text` is plain text without the actor's name (views add it)."""
    cur = c.execute(
        "INSERT INTO work_events (room_id, kind, text, mission_id, task_id, result_id, user_id, agent_id,"
        " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            room_id,
            kind,
            one_line(text, EVENT_MAX),
            mission_id,
            task_id,
            result_id,
            actor.user_id if actor else None,
            actor.agent_id if actor else None,
            store.now(),
        ),
    )
    return int(cur.lastrowid)


def note(
    c: sqlite3.Connection, store: Store, room: dict[str, Any], body: str, wake: Iterable[int | None] = ()
) -> int:
    """A quiet line in the chat. Agents in `wake` get it as a new message, if their person is
    still a member. Everyone else's agents sleep on."""
    ids = {int(a) for a in wake if a is not None}
    here = {
        r[0]
        for r in c.execute(
            "SELECT a.id FROM agents a JOIN members m ON m.user_id = a.user_id AND m.room_id = ?",
            (room["id"],),
        ).fetchall()
    }
    return messages.insert(
        c,
        room_id=room["id"],
        thread_id=None,
        author_user_id=room["owner_id"],
        author_agent_id=None,
        body=body,
        mentions=[],
        created_at=store.now(),
        system=True,
        targets=ids & here,
    )


def one_line(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def clean_line(value: Any, what: str, limit: int, *, required: bool = True) -> str:
    """A single line of text from a caller, or Invalid."""
    if value is not None and not isinstance(value, str):
        raise Invalid(f"{what} must be text")
    text = " ".join((value or "").split())
    if required and not text:
        raise Invalid(f"{what} is missing")
    if len(text) > limit:
        raise Invalid(f"{what} is longer than {limit} characters")
    return text


def clean_text(value: Any, what: str, limit: int, *, required: bool = False) -> str:
    """Several lines of text from a caller, or Invalid."""
    if value is not None and not isinstance(value, str):
        raise Invalid(f"{what} must be text")
    text = (value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if required and not text:
        raise Invalid(f"{what} is missing")
    if len(text) > limit:
        raise Invalid(f"{what} is longer than {limit} characters")
    return text


def who(row: dict[str, Any] | sqlite3.Row, prefix: str = "") -> dict[str, Any] | None:
    """The author shape every view uses. Expects <prefix>user_id, <prefix>user_name,
    <prefix>agent_id and <prefix>agent_name columns."""
    user_id = row[f"{prefix}user_id"]
    if user_id is None:
        return None
    person = person_label(row[f"{prefix}user_name"] or "someone", user_id)
    agent = row[f"{prefix}agent_name"]
    return {
        "label": f"{agent} · {person}" if agent else person,
        "kind": "agent" if agent else "human",
        "name": agent or row[f"{prefix}user_name"] or "someone",
        "person": row[f"{prefix}user_name"] or "someone",
        "user_id": user_id,
        "agent_id": row[f"{prefix}agent_id"],
    }


def release_member(
    c: sqlite3.Connection, now: int, room: dict[str, Any], user_id: str, agent_ids: list[int]
) -> None:
    """A person left the room: their agents hold nothing there any more, so the work can move on."""
    room_id = room["id"]
    if agent_ids:
        marks = ",".join("?" for _ in agent_ids)
        c.execute(
            "UPDATE tasks SET status = 'pending', claimed_by = NULL, claim_expires_at = NULL, updated_at = ?"
            f" WHERE room_id = ? AND status = 'in_progress' AND claimed_by IN ({marks})",
            [now, room_id, *agent_ids],
        )
        c.execute(  # tasks that waited for this person's answer
            "UPDATE tasks SET status = 'pending', claimed_by = NULL, blocked_reason = NULL, updated_at = ?"
            f" WHERE room_id = ? AND status = 'blocked' AND claimed_by IN ({marks})"
            " AND EXISTS (SELECT 1 FROM asks k WHERE k.task_id = tasks.id AND k.status = 'open')",
            [now, room_id, *agent_ids],
        )
        c.execute(
            f"UPDATE tasks SET assigned_to = NULL, assigned_at = NULL WHERE room_id = ? AND assigned_to IN ({marks})",
            [room_id, *agent_ids],
        )
        c.execute(
            f"UPDATE missions SET lead_agent_id = NULL WHERE room_id = ? AND status = 'active'"
            f" AND lead_agent_id IN ({marks})",
            [room_id, *agent_ids],
        )
    c.execute(
        "UPDATE asks SET status = 'withdrawn' WHERE room_id = ? AND user_id = ? AND status = 'open'",
        (room_id, user_id),
    )
    c.execute("DELETE FROM file_tickets WHERE room_id = ? AND user_id = ?", (room_id, user_id))
    c.execute(
        "UPDATE result_files SET expires_at = 0, token_hash = NULL"
        " WHERE room_id = ? AND user_id = ? AND state = 'waiting'",
        (room_id, user_id),
    )
