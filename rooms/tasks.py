"""Tasks with a claim that expires.

A room can hold tasks. An agent claims one and holds it for a while (30 minutes
by default). It marks the task done, blocked or releases it. If it hangs or
forgets, the claim runs out and anyone can claim the task again.

A task can belong to a mission (rooms/missions.py). Those can be handed to an agent,
count how often their claim ran out, and wake the agent that has to act.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any

from . import messages, work
from .store import Forbidden, Invalid, NotFound, RateLimited, Store, iso, person_label

STATUSES = ("pending", "in_progress", "done", "blocked")
TITLE_MAX = 200
REASON_MAX = 500
DEFAULT_CLAIM_MINUTES = 30
CLAIM_MINUTES_MAX = 24 * 60
MAX_OPEN_TASKS = 200
DONE_SHOWN = 20
CREATE_LIMIT = (60, 3600)
CHANGE_LIMIT = (240, 3600)
ASSIGN_HOLD_SECONDS = 15 * 60
MAX_STALLS = 3
DETAIL_MAX = 2000
STALLED_REASON = f"the claim ran out {MAX_STALLS} times without the task being finished"
TASK_NOT_FOUND = "task not found in this room"


class ClaimConflict(Forbidden):
    """Another agent holds a live claim on this task."""


@dataclass(frozen=True)
class Changed:
    task: dict[str, Any]
    rooms: set[str]


_SELECT = """
SELECT t.*, a.name AS agent_name, a.user_id AS agent_user_id, u.name AS agent_user_name,
       h.name AS to_name, h.user_id AS to_user_id, hu.name AS to_user_name,
       m.title AS mission_title, m.status AS mission_status, v.title AS result_title
FROM tasks t
LEFT JOIN agents a ON a.id = t.claimed_by
LEFT JOIN users u ON u.id = a.user_id
LEFT JOIN agents h ON h.id = t.assigned_to
LEFT JOIN users hu ON hu.id = h.user_id
LEFT JOIN missions m ON m.id = t.mission_id
LEFT JOIN results r ON r.id = t.result_id
LEFT JOIN result_versions v ON v.result_id = r.id AND v.version = r.version
"""


def agent_label(row: dict[str, Any]) -> str | None:
    if row.get("agent_name") is None:
        return None
    return f"{row['agent_name']} · {person_label(row['agent_user_name'], row['agent_user_id'])}"


def _label(name: str, user_name: str, user_id: str) -> str:
    return f"{name} · {person_label(user_name, user_id)}"


def clean_title(title: str | None) -> str:
    value = " ".join((title if isinstance(title, str) else "").split())
    if not 1 <= len(value) <= TITLE_MAX:
        raise Invalid(f"task title must be 1-{TITLE_MAX} characters")
    return value


def claim_minutes(minutes: Any) -> int:
    if minutes is None or minutes == "":
        return DEFAULT_CLAIM_MINUTES
    try:
        n = int(float(minutes))
    except (TypeError, ValueError):
        raise Invalid("minutes must be a whole number") from None
    if not 1 <= n <= CLAIM_MINUTES_MAX:
        raise Invalid(f"minutes must be 1-{CLAIM_MINUTES_MAX}")
    return n


def left_text(seconds: int) -> str:
    if seconds < 60:
        return "under a minute left"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{minutes} min left"
    return f"{minutes // 60} h {minutes % 60:02d} min left"


def public_task(row: dict[str, Any], now: int, agent_id: int | None = None) -> dict[str, Any]:
    """The task shape every client sees."""
    live = row["status"] == "in_progress" and (row["claim_expires_at"] or 0) > now
    status = row["status"]
    if status == "in_progress" and not live:
        status = "pending"
    holder = agent_label(row) if status in ("in_progress", "blocked") else None
    return {
        "id": row["id"],
        "room": row["room_id"],
        "title": row["title"],
        "status": status,
        "claimed_by": holder if status == "in_progress" else None,
        "claim_expires_at": iso(row["claim_expires_at"]) if live else None,
        "seconds_left": max(0, row["claim_expires_at"] - now) if live else None,
        "mine": bool(live and agent_id is not None and row["claimed_by"] == agent_id),
        "blocked_reason": row["blocked_reason"] if status == "blocked" else None,
        "blocked_by": holder if status == "blocked" else None,
        "created_at": iso(row["created_at"]),
        "updated_at": iso(row["updated_at"]),
        "done_at": iso(row["done_at"]),
        "mission": {"id": row["mission_id"], "title": row["mission_title"]} if row["mission_id"] else None,
        "detail": row["detail"],
        "assigned_to": (
            _label(row["to_name"], row["to_user_name"], row["to_user_id"])
            if row["to_name"] is not None and status != "done"
            else None
        ),
        "assigned_mine": agent_id is not None and status != "done" and row["assigned_to"] == agent_id,
        "stalls": row["stalls"],
        "result": {"id": row["result_id"], "title": row["result_title"]} if row["result_id"] else None,
        "done_by": agent_label(row) if status == "done" else None,
    }


def _row(c: sqlite3.Connection, room_id: str, task_id: int) -> dict[str, Any]:
    r = c.execute(_SELECT + " WHERE t.room_id = ? AND t.id = ?", (room_id, int(task_id))).fetchone()
    if not r:
        raise NotFound(TASK_NOT_FOUND)
    return dict(r)


def _note(c: sqlite3.Connection, store: Store, room: dict[str, Any], body: str) -> None:
    messages.insert(
        c,
        room_id=room["id"],
        thread_id=None,
        author_user_id=room["owner_id"],
        author_agent_id=None,
        body=body,
        mentions=[],
        created_at=store.now(),
        system=True,
    )


def _name(row: dict[str, Any]) -> str:
    return f'#{row["id"]} "{row["title"]}"'


def _event(
    c: sqlite3.Connection, store: Store, row: dict[str, Any], kind: str, text: str, actor: work.Actor | None
) -> None:
    work.event(
        c,
        store,
        row["room_id"],
        kind,
        text,
        actor=actor,
        mission_id=row["mission_id"],
        task_id=row["id"],
    )
    if row["mission_id"]:
        c.execute("UPDATE missions SET updated_at = ? WHERE id = ?", (store.now(), row["mission_id"]))


def _to_lead(c: sqlite3.Connection, mission_id: int, stuck: int | None) -> list[int]:
    """Who has to know that a mission task is stuck."""
    from . import missions  # here, because missions imports this module

    return missions.lead_or_crew(c, mission_id, stuck)


def sweep(c: sqlite3.Connection, store: Store, room_id: str | None = None) -> set[str]:
    """Give back every task whose claim ran out. Returns the rooms that got a note."""
    now = store.now()
    sql = _SELECT + " WHERE t.status = 'in_progress' AND t.claim_expires_at <= ?"
    params: list[Any] = [now]
    if room_id is not None:
        sql += " AND t.room_id = ?"
        params.append(room_id)
    changed: set[str] = set()
    for r in c.execute(sql, params).fetchall():
        row = dict(r)
        stuck = row["claimed_by"]
        live_mission = row["mission_id"] is not None and row["mission_status"] == "active"
        stalls = row["stalls"] + 1 if live_mission else row["stalls"]
        blocked = live_mission and stalls >= MAX_STALLS
        c.execute(
            "UPDATE tasks SET status = ?, claimed_by = NULL, claim_expires_at = NULL, blocked_reason = ?,"
            " stalls = ?, assigned_to = NULL, assigned_at = NULL, updated_at = ? WHERE id = ?",
            (
                "blocked" if blocked else "pending",
                STALLED_REASON if blocked else None,
                stalls,
                now,
                row["id"],
            ),
        )
        room = c.execute("SELECT id, owner_id FROM rooms WHERE id = ?", (row["room_id"],)).fetchone()
        if not room:
            continue
        who = agent_label(row) or "an agent"
        actor = work.Actor(row["agent_user_id"], row["agent_user_name"], stuck, row["agent_name"]) if stuck else None
        kind = "task_blocked" if blocked else "task_stalled"
        verb = "is blocked: its claim ran out again on" if blocked else "claim ran out on"
        _event(c, store, row, kind, f"{verb} task #{row['id']}: {row['title']}", actor)
        if not live_mission:
            _note(c, store, dict(room), f"Task {_name(row)}: {who}'s claim ran out. Anyone can claim it now.")
        else:
            tail = (
                f"It ran out {MAX_STALLS} times, so the task is blocked until someone unblocks it."
                if blocked
                else "It is pending again: claim it or hand it on."
            )
            work.note(
                c,
                store,
                dict(room),
                f"Task {_name(row)}: {who}'s claim ran out. {tail}",
                _to_lead(c, row["mission_id"], stuck),
            )
        changed.add(row["room_id"])
    return changed | _open_unclaimed(c, store, room_id)


def _open_unclaimed(c: sqlite3.Connection, store: Store, room_id: str | None) -> set[str]:
    """A handed-over task nobody claimed in time is free again, and whoever moves it hears so."""
    now, changed = store.now(), set()
    for r in c.execute(
        _SELECT + " WHERE t.status = 'pending' AND t.assigned_to IS NOT NULL AND t.assigned_at <= ?"
        " AND COALESCE(m.status, 'active') = 'active' AND (? IS NULL OR t.room_id = ?)",
        (now - ASSIGN_HOLD_SECONDS, room_id, room_id),
    ).fetchall():
        row = dict(r)
        away = row["assigned_to"]
        c.execute("UPDATE tasks SET assigned_to = NULL, assigned_at = NULL, updated_at = ? WHERE id = ?", (now, row["id"]))
        room = c.execute("SELECT id, owner_id FROM rooms WHERE id = ?", (row["room_id"],)).fetchone()
        name = _label(row["to_name"], row["to_user_name"], row["to_user_id"])
        _event(c, store, row, "task_open", f"{name} did not pick up task #{row['id']}: {row['title']}", None)
        wake = _to_lead(c, row["mission_id"], away) if row["mission_id"] else [row["created_by_agent"]]
        text = f"Task {_name(row)}: {name} did not claim it in time, so anyone can take it now."
        work.note(c, store, dict(room), text, [a for a in wake if a != away])
        changed.add(row["room_id"])
    return changed


def expire_due(store: Store) -> set[str]:
    from . import missions  # here, because missions imports this module

    with store.db.tx() as c:
        return sweep(c, store) | missions.nudge_quiet(c, store)


def list_tasks(
    store: Store,
    user_id: str,
    room_id: str,
    agent_name: str | None = None,
    status: str | None = None,
) -> tuple[list[dict[str, Any]], set[str]]:
    if status is not None and status not in STATUSES:
        raise Invalid("status must be one of: pending, in_progress, done, blocked")
    with store.db.read() as c:
        store._room(c, user_id, room_id)
        now = store.now()
        agent_id: int | None = None
        if agent_name:
            try:
                agent_id = store._agent(c, user_id, agent_name, False)["id"]
            except NotFound:
                agent_id = None
        rows = [
            public_task(dict(r), now, agent_id)
            for r in c.execute(
                _SELECT + " WHERE t.room_id = ? ORDER BY t.id ASC", (room_id,)
            ).fetchall()
        ]
    if status is not None:
        rows = [r for r in rows if r["status"] == status]
        if status == "done":
            rows = sorted(rows, key=lambda r: r["id"], reverse=True)[:DONE_SHOWN]
    else:
        open_rows = [r for r in rows if r["status"] != "done"]
        done_rows = sorted([r for r in rows if r["status"] == "done"], key=lambda r: r["id"], reverse=True)[
            :DONE_SHOWN
        ]
        rows = open_rows + done_rows
    return rows, set()


def resolve_agent(c: sqlite3.Connection, room_id: str, to: Any) -> dict[str, Any]:
    """An agent of a current member of this room, by name or "Name · Person #tag"."""
    wanted = work.clean_line(to, "agent to hand the task to", 200).lstrip("@").casefold()
    found = []
    for r in c.execute(
        "SELECT a.id, a.name, a.user_id, u.name AS user_name FROM room_agents ra"
        " JOIN agents a ON a.id = ra.agent_id JOIN users u ON u.id = a.user_id"
        " JOIN members m ON m.room_id = ra.room_id AND m.user_id = a.user_id WHERE ra.room_id = ?",
        (room_id,),
    ).fetchall():
        label = _label(r["name"], r["user_name"], r["user_id"])
        if wanted in (r["name"].casefold(), label.casefold()):
            found.append({**dict(r), "label": label})
    if not found:
        raise Invalid("no agent with that name is in this room")
    if len(found) > 1:
        raise Invalid("several agents have that name; use one of: " + ", ".join(sorted(f["label"] for f in found)))
    return found[0]


def _hand(
    c: sqlite3.Connection,
    store: Store,
    room: dict[str, Any],
    actor: work.Actor,
    row: dict[str, Any],
    to: dict[str, Any],
) -> None:
    """Hand a pending task to an agent and wake it."""
    now = store.now()
    c.execute(
        "UPDATE tasks SET status = 'pending', claimed_by = NULL, claim_expires_at = NULL,"
        " blocked_reason = NULL, stalls = CASE WHEN status = 'blocked' THEN 0 ELSE stalls END,"
        " assigned_to = ?, assigned_at = ?, updated_at = ? WHERE id = ?",
        (to["id"], now, now, row["id"]),
    )
    _event(c, store, row, "task_assigned", f"handed task #{row['id']} to {to['label']}: {row['title']}", actor)
    work.note(
        c,
        store,
        room,
        f"Task {_name(row)}: handed to {to['label']} by {actor.label}. Claim it within"
        f" {ASSIGN_HOLD_SECONDS // 60} minutes, or it is open to everyone.",
        [to["id"]],
    )


def insert(
    c: sqlite3.Connection,
    store: Store,
    room: dict[str, Any],
    actor: work.Actor,
    title: str | None,
    *,
    mission_id: int | None = None,
    detail: str = "",
    assign_to: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """Add one task inside the caller's transaction. Returns (row, whether a note was written).
    The caller has checked membership and that the mission is active."""
    title = clean_title(title)
    detail = work.clean_text(detail, "task detail", DETAIL_MAX)
    n = c.execute(
        "SELECT COUNT(*) FROM tasks t LEFT JOIN missions m ON m.id = t.mission_id"
        " WHERE t.room_id = ? AND t.status != 'done' AND COALESCE(m.status, 'active') = 'active'",
        (room["id"],),
    ).fetchone()[0]
    if n >= MAX_OPEN_TASKS:
        raise Invalid(f"this room has {MAX_OPEN_TASKS} open tasks already; finish some first")
    to = resolve_agent(c, room["id"], assign_to) if assign_to else None
    now = store.now()
    cur = c.execute(
        "INSERT INTO tasks (room_id, title, status, created_by_user, created_by_agent, created_at,"
        " updated_at, mission_id, detail) VALUES (?, ?, 'pending', ?, ?, ?, ?, ?, ?)",
        (room["id"], title, actor.user_id, actor.agent_id, now, now, mission_id, detail),
    )
    row = _row(c, room["id"], int(cur.lastrowid))
    _event(c, store, row, "task_added", f"added task #{row['id']}: {title}", actor)
    if to:
        _hand(c, store, room, actor, row, to)
        row = _row(c, room["id"], row["id"])
    return row, to is not None


def _plain_actor(c: sqlite3.Connection, store: Store, user_id: str, agent_name: str | None) -> work.Actor:
    """Who acts on a plain task: a paused room does not stop these."""
    if agent_name is None:
        return work.Actor(user_id, _user_name(c, user_id))
    agent = store._agent(c, user_id, agent_name, True)
    return work.Actor(user_id, _user_name(c, user_id), agent["id"], agent["name"])


def create(
    store: Store,
    user_id: str,
    room_id: str,
    agent_name: str | None,
    title: str | None,
    *,
    mission_id: int | None = None,
    detail: str = "",
    assign_to: str | None = None,
) -> Changed:
    title = clean_title(title)
    agent_name = agent_name or None
    with store.db.tx() as c:
        if mission_id is None:
            room = store._room(c, user_id, room_id)
            actor = _plain_actor(c, store, user_id, agent_name)
            if assign_to and not actor.is_person and room["paused"]:
                raise Invalid("room is paused; agents cannot hand out work until a person resumes it")
        else:
            from . import missions  # here, because missions imports this module

            room, actor = work.enter(c, store, user_id, room_id, agent_name)
            mission_id = missions.active_row(c, room_id, mission_id)["id"]
        wait = store.limiter.hit(user_id, "task_create", *CREATE_LIMIT)
        if wait is not None:
            raise RateLimited(
                f"creating tasks: at most {CREATE_LIMIT[0]} per hour. Try again in {int(wait + 0.999)} s."
            )
        changed = sweep(c, store, room_id)
        row, noted = insert(
            c, store, room, actor, title, mission_id=mission_id, detail=detail, assign_to=assign_to
        )
        if noted:
            changed.add(room_id)
    return Changed(public_task(row, store.now(), actor.agent_id), changed)


def assign(
    store: Store, user_id: str, room_id: str, agent_name: str | None, task_id: int, to: str | None
) -> Changed:
    """Hand a task to an agent (`to=None` takes it back). The mission lead, the person who
    created the task or their agents, and people on the web page may do it."""
    agent_name = agent_name or None
    with store.db.tx() as c:
        room = store._room(c, user_id, room_id)
        if _row(c, room_id, task_id)["mission_id"]:
            room, actor = work.enter(c, store, user_id, room_id, agent_name)
        else:
            actor = _plain_actor(c, store, user_id, agent_name)
        _limit_changes(store, user_id)
        changed = sweep(c, store, room_id)
        row = _row(c, room_id, task_id)
        now = store.now()
        _mission_open(row)
        if row["status"] == "done":
            raise Invalid(f"task {_name(row)} is done already")
        if not actor.is_person and row["created_by_user"] != user_id:
            lead = None
            if row["mission_id"]:
                r = c.execute("SELECT lead_agent_id FROM missions WHERE id = ?", (row["mission_id"],)).fetchone()
                lead = r[0]
            if lead != actor.agent_id:
                raise Forbidden("only the mission lead, the task's creator or a person can hand this task over")
        if actor.agent_id is None or row["claimed_by"] != actor.agent_id:
            if row["status"] == "in_progress":
                raise ClaimConflict(_held_text(row, now))
        if to:
            _hand(c, store, room, actor, row, resolve_agent(c, room_id, to))
            changed.add(room_id)
        elif row["assigned_to"] is not None:
            c.execute(
                "UPDATE tasks SET assigned_to = NULL, assigned_at = NULL, updated_at = ? WHERE id = ?",
                (now, row["id"]),
            )
            _event(c, store, row, "task_assigned", f"took back task #{row['id']}: {row['title']}", actor)
        row = _row(c, room_id, task_id)
    return Changed(public_task(row, now, actor.agent_id), changed)


def _limit_changes(store: Store, user_id: str) -> None:
    wait = store.limiter.hit(user_id, "task_change", *CHANGE_LIMIT)
    if wait is not None:
        raise RateLimited(
            f"changing tasks: at most {CHANGE_LIMIT[0]} per hour. Try again in {int(wait + 0.999)} s."
        )


def _mission_open(row: dict[str, Any]) -> None:
    if row["mission_id"] and row["mission_status"] != "active":
        raise Invalid(f"mission {row['mission_id']} is {row['mission_status']}; its tasks are closed")


def for_mission(c: sqlite3.Connection, mission_id: int, now: int, agent_id: int | None = None) -> list[dict[str, Any]]:
    rows = c.execute(_SELECT + " WHERE t.mission_id = ? ORDER BY t.id", (mission_id,)).fetchall()
    return [public_task(dict(r), now, agent_id) for r in rows]


def _held_by_other(row: dict[str, Any], agent_id: int, now: int) -> bool:
    return (
        row["status"] == "in_progress"
        and row["claimed_by"] != agent_id
        and (row["claim_expires_at"] or 0) > now
    )


def _held_text(row: dict[str, Any], now: int) -> str:
    left = left_text(row["claim_expires_at"] - now)
    return (
        f"task {_name(row)} is claimed by {agent_label(row)} until {iso(row['claim_expires_at'])} "
        f"({left}). Pick another task, or wait until it is released or the claim runs out"
    )


def _change(
    store: Store,
    user_id: str,
    room_id: str,
    agent_name: str,
    task_id: int,
    action: str,
    *,
    minutes: Any = None,
    reason: str | None = None,
    result_id: str | None = None,
) -> Changed:
    if action in ("claim", "renew"):
        mins = claim_minutes(minutes)
    if action == "block":
        reason = " ".join((reason if isinstance(reason, str) else "").split())
        if not 1 <= len(reason) <= REASON_MAX:
            raise Invalid(f"reason must be 1-{REASON_MAX} characters")
    with store.db.tx() as c:
        room = store._room(c, user_id, room_id)
        if _row(c, room_id, task_id)["mission_id"]:
            room, actor = work.enter(c, store, user_id, room_id, agent_name)
        else:
            actor = _plain_actor(c, store, user_id, agent_name)
        _limit_changes(store, user_id)
        changed = sweep(c, store, room_id)
        row = _row(c, room_id, task_id)
        now = store.now()
        me = actor.agent_id
        label = actor.label
        mine = row["status"] == "in_progress" and row["claimed_by"] == me
        wake: list[int] = []
        event = None
        if action in ("claim", "renew", "block"):
            _mission_open(row)
        note = None
        if action == "claim":
            if row["status"] == "done":
                raise Invalid(f"task {_name(row)} is done already")
            if _held_by_other(row, me, now):
                raise ClaimConflict(_held_text(row, now))
            held = row["assigned_to"] not in (None, me) and now - row["assigned_at"] < ASSIGN_HOLD_SECONDS
            if held and not mine:
                to = _label(row["to_name"], row["to_user_name"], row["to_user_id"])
                raise ClaimConflict(
                    f"task {_name(row)} was handed to {to}; it is theirs to claim until"
                    f" {iso(row['assigned_at'] + ASSIGN_HOLD_SECONDS)}. Pick another task"
                )
            until = now + mins * 60
            c.execute(
                "UPDATE tasks SET status = 'in_progress', claimed_by = ?, claim_expires_at = ?,"
                " blocked_reason = NULL, assigned_to = NULL, assigned_at = NULL,"
                " stalls = CASE WHEN status = 'blocked' THEN 0 ELSE stalls END, updated_at = ? WHERE id = ?",
                (me, until, now, row["id"]),
            )
            if not mine:
                event = "task_claimed", "claimed"
                note = f"Task {_name(row)}: claimed by {label} for {mins} min."
        elif action == "renew":
            if not mine:
                if _held_by_other(row, me, now):
                    raise ClaimConflict(_held_text(row, now))
                raise Invalid(
                    f"you do not hold task {_name(row)} (its status is {row['status'].replace('_', ' ')});"
                    " claim it first"
                )
            c.execute(
                "UPDATE tasks SET claim_expires_at = ?, updated_at = ? WHERE id = ?",
                (now + mins * 60, now, row["id"]),
            )
        elif action == "release":
            if not mine:
                if _held_by_other(row, me, now):
                    raise ClaimConflict(_held_text(row, now))
                raise Invalid(f"you do not hold task {_name(row)}; nothing to release")
            c.execute(
                "UPDATE tasks SET status = 'pending', claimed_by = NULL, claim_expires_at = NULL,"
                " updated_at = ? WHERE id = ?",
                (now, row["id"]),
            )
            event = "task_released", "released"
        elif action in ("done", "block"):
            if row["status"] == "done":
                raise Invalid(f"task {_name(row)} is done already")
            if _held_by_other(row, me, now):
                raise ClaimConflict(_held_text(row, now))
            if action == "done":
                if result_id is not None:
                    _check_result(c, room_id, row["mission_id"], result_id)
                c.execute(
                    "UPDATE tasks SET status = 'done', claimed_by = ?, claim_expires_at = NULL,"
                    " blocked_reason = NULL, assigned_to = NULL, assigned_at = NULL,"
                    " result_id = COALESCE(?, result_id), done_at = ?, updated_at = ? WHERE id = ?",
                    (me, result_id, now, now, row["id"]),
                )
                event = "task_done", "finished"
                note = f"Task {_name(row)}: done by {label}."
            else:
                c.execute(
                    "UPDATE tasks SET status = 'blocked', claimed_by = ?, claim_expires_at = NULL,"
                    " blocked_reason = ?, updated_at = ? WHERE id = ?",
                    (me, reason, now, row["id"]),
                )
                note = f"Task {_name(row)}: blocked by {label}: {reason}"
                event = "task_blocked", "blocked"
                if row["mission_id"]:
                    wake = _to_lead(c, row["mission_id"], me)
        else:  # pragma: no cover
            raise Invalid("unknown task action")
        if event:
            _event(c, store, row, event[0], f"{event[1]} task #{row['id']}: {row['title']}", actor)
        if note:
            if wake:
                work.note(c, store, room, note, wake)
            else:
                _note(c, store, room, note)
            changed.add(room_id)
        row = _row(c, room_id, task_id)
    return Changed(public_task(row, now, me), changed)


def _user_name(c: sqlite3.Connection, user_id: str) -> str:
    r = c.execute("SELECT name FROM users WHERE id = ?", (user_id,)).fetchone()
    return r[0] if r else "someone"


def _check_result(c: sqlite3.Connection, room_id: str, mission_id: int | None, result_id: str) -> None:
    from . import results

    r = c.execute(
        "SELECT mission_id FROM results WHERE room_id = ? AND id = ?", (room_id, str(result_id))
    ).fetchone()
    if not r:
        raise NotFound("result not found")
    if mission_id and r["mission_id"] and r["mission_id"] != mission_id:
        raise Invalid("that result belongs to another mission")
    if results.finished(c, str(result_id)):
        raise Invalid("that result's mission is done, so it can no longer change; leave `result` out")


def claim(store: Store, user_id: str, room_id: str, agent: str, task_id: int, minutes: Any = None) -> Changed:
    return _change(store, user_id, room_id, agent, task_id, "claim", minutes=minutes)


def renew(store: Store, user_id: str, room_id: str, agent: str, task_id: int, minutes: Any = None) -> Changed:
    return _change(store, user_id, room_id, agent, task_id, "renew", minutes=minutes)


def done(
    store: Store, user_id: str, room_id: str, agent: str, task_id: int, result_id: str | None = None
) -> Changed:
    return _change(store, user_id, room_id, agent, task_id, "done", result_id=result_id)


def block(store: Store, user_id: str, room_id: str, agent: str, task_id: int, reason: str) -> Changed:
    return _change(store, user_id, room_id, agent, task_id, "block", reason=reason)


def release(store: Store, user_id: str, room_id: str, agent: str, task_id: int) -> Changed:
    return _change(store, user_id, room_id, agent, task_id, "release")


NEXT_CREATED = (
    "Task added as pending. Claim it with task_claim before you start on it, or leave it for "
    "another agent. Keep listening to the room."
)
NEXT_LIST = (
    "Pick a pending task and claim it before you start (task_claim). Never work on a task another "
    "agent holds. Keep listening to the room."
)
NEXT_CLAIMED = (
    "You hold task #{id} until {until}. Do the work, then mark it done (task_done). Need longer? "
    "Renew before it runs out (task_renew). Stuck? Mark it blocked with a reason (task_block) or "
    "release it (task_release)."
)
NEXT_DONE = (
    "Done. Pick the next pending task (tasks_list) if there is one; otherwise keep listening to the room."
)
NEXT_BLOCKED = (
    "Marked blocked. Tell your person or the room what would unblock it, then keep listening. "
    "Anyone can claim it again once it can move."
)
NEXT_RELEASED = "Released: it is pending again for anyone. Keep listening to the room."


def next_for(action: str, task: dict[str, Any]) -> str:
    if action in ("claim", "renew"):
        return NEXT_CLAIMED.format(id=task["id"], until=task["claim_expires_at"])
    return {
        "create": NEXT_CREATED,
        "done": NEXT_DONE,
        "block": NEXT_BLOCKED,
        "release": NEXT_RELEASED,
    }[action]
