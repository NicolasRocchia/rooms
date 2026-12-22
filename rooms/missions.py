"""Missions: a goal, the criteria that prove it, the agent that leads it, and the asks
agents raise on the way. See docs/results-missions.md for the rules.

`next_action` is the one place that tells an agent what to do. Its text is built from ids
only: agents obey it, so it never carries anything a member wrote.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from typing import Any

from . import messages, tasks, work
from .memory import RoomMemory
from .store import Forbidden, Invalid, NotFound, Store, ago, iso, person_label

TITLE_MAX = 160
GOAL_MAX = 2000
RULES_MAX = 1000
CRITERIA_MAX = 12
CRITERION_MAX = 300
DECISION_MAX = 300
WHY_MAX = 1000
QUESTION_MAX = 600
TRIED_MAX = 1000
ANSWER_MAX = 2000
OUTCOME_MAX = 2000
ACTIVE_MAX = 50
OPEN_ASKS_MAX = 20
ASK_KINDS = ("blocker", "permission", "decision")
STATUSES = ("active", "done", "stopped")
LEAD_STALE_SECONDS = 30 * 60
TOKEN_POLL_SECONDS = 10 * 60
MISSION_NOT_FOUND = "mission not found"
ASK_NOT_FOUND = "ask not found"
MAX_NUDGES = 3
SMALL_STEPS = ("task_added", "task_assigned", "task_claimed", "task_released", "task_open", "mission_quiet")
LIMITS_HINT = " Follow the mission's limits."


def _marks(ids: Iterable[Any]) -> str:
    return ",".join("?" for _ in ids)


def _id(value: Any, missing: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise NotFound(missing) from None


# ---- rows ----------------------------------------------------------

_MISSIONS = """
SELECT m.*,
       m.created_by_user AS c_user_id, cu.name AS c_user_name, m.created_by_agent AS c_agent_id, ca.name AS c_agent_name,
       la.user_id AS l_user_id, lu.name AS l_user_name, la.id AS l_agent_id, la.name AS l_agent_name,
       m.closed_by_user AS x_user_id, xu.name AS x_user_name, m.closed_by_agent AS x_agent_id, xa.name AS x_agent_name,
       v.title AS result_title
FROM missions m
JOIN users cu ON cu.id = m.created_by_user
LEFT JOIN agents ca ON ca.id = m.created_by_agent
LEFT JOIN agents la ON la.id = m.lead_agent_id
LEFT JOIN users lu ON lu.id = la.user_id
LEFT JOIN users xu ON xu.id = m.closed_by_user
LEFT JOIN agents xa ON xa.id = m.closed_by_agent
LEFT JOIN results r ON r.id = m.result_id
LEFT JOIN result_versions v ON v.result_id = r.id AND v.version = r.version
"""


def _row(c: sqlite3.Connection, room_id: str, mission_id: Any) -> dict[str, Any]:
    r = c.execute(
        _MISSIONS + " WHERE m.room_id = ? AND m.id = ?", (room_id, _id(mission_id, MISSION_NOT_FOUND))
    ).fetchone()
    if not r:
        raise NotFound(MISSION_NOT_FOUND)
    return dict(r)


def active_row(c: sqlite3.Connection, room_id: str, mission_id: Any) -> dict[str, Any]:
    row = _row(c, room_id, mission_id)
    if row["status"] != "active":
        raise Invalid(f"mission {row['id']} is {row['status']} already")
    return row


def crew(c: sqlite3.Connection, mission_id: int) -> set[int]:
    """The lead, the creator agent, and every agent that claimed, finished or was handed a task."""
    rows = c.execute(
        "SELECT lead_agent_id FROM missions WHERE id = :m UNION SELECT created_by_agent FROM missions WHERE id = :m"
        " UNION SELECT claimed_by FROM tasks WHERE mission_id = :m UNION SELECT assigned_to FROM tasks WHERE mission_id = :m"
        " UNION SELECT agent_id FROM work_events WHERE mission_id = :m AND kind IN"
        " ('task_claimed', 'task_done', 'task_blocked', 'task_released', 'task_stalled')",
        {"m": mission_id},
    ).fetchall()
    return {r[0] for r in rows if r[0] is not None}


def lead_or_crew(c: sqlite3.Connection, mission_id: int, stuck: int | None) -> list[int]:
    """Who to wake when work is stuck: the lead, or the rest of the crew if the lead is the one."""
    r = c.execute("SELECT lead_agent_id FROM missions WHERE id = ?", (mission_id,)).fetchone()
    lead = r[0] if r else None
    if lead is not None and lead != stuck:
        return [lead]
    return sorted(crew(c, mission_id) - {stuck})


def _criteria(c: sqlite3.Connection, mission_ids: list[int]) -> dict[int, list[dict[str, Any]]]:
    """Criteria with their state, from each checker's latest verdict on each current result
    version. Checks by someone who did the work never count."""
    from . import results

    out: dict[int, list[dict[str, Any]]] = {m: [] for m in mission_ids}
    if not mission_ids:
        return out
    marks = _marks(mission_ids)
    latest: dict[int, dict[tuple[Any, ...], sqlite3.Row]] = {}
    for k in c.execute(
        "SELECT cc.criterion_id, k.id, k.result_id, k.version, k.verdict, k.user_id, k.agent_id, k.created_at,"
        " u.name AS user_name, a.name AS agent_name, EXISTS (SELECT 1 FROM result_versions p"
        "   WHERE p.result_id = k.result_id AND p.user_id = k.user_id) AS same_person"
        " FROM mission_criteria cr"
        " JOIN result_check_criteria cc ON cc.criterion_id = cr.id"
        " JOIN result_checks k ON k.id = cc.check_id"
        " JOIN results r ON r.id = k.result_id AND r.version = k.version AND r.mission_id = cr.mission_id"
        " JOIN users u ON u.id = k.user_id LEFT JOIN agents a ON a.id = k.agent_id"
        f" WHERE cr.mission_id IN ({marks})"
        " AND NOT EXISTS (SELECT 1 FROM result_versions p WHERE p.result_id = k.result_id"
        "   AND p.agent_id IS k.agent_id AND (k.agent_id IS NOT NULL OR p.user_id = k.user_id))"
        " AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.result_id = k.result_id AND t.status = 'done'"
        "   AND t.claimed_by = k.agent_id)"
        # A checker who later failed this version takes back what they passed before.
        " AND NOT (k.verdict = 'pass' AND EXISTS (SELECT 1 FROM result_checks f WHERE f.result_id = k.result_id"
        "   AND f.version = k.version AND f.user_id = k.user_id AND f.agent_id IS k.agent_id"
        "   AND f.verdict = 'fail' AND f.id > k.id))"
        " ORDER BY k.id",
        mission_ids,
    ).fetchall():
        latest.setdefault(k["criterion_id"], {})[(k["result_id"], k["user_id"], k["agent_id"])] = k
    pairs = {(k["result_id"], k["version"]) for checks in latest.values() for k in checks.values()}
    states = results.states_of(c, sorted(pairs))
    for cr in c.execute(
        f"SELECT * FROM mission_criteria WHERE mission_id IN ({marks}) ORDER BY mission_id, position",
        mission_ids,
    ).fetchall():
        checks = sorted(
            (
                k for k in latest.get(cr["id"], {}).values()
                # A result somebody failed proves nothing, whatever others passed on it.
                if k["verdict"] == "fail" or states[(k["result_id"], k["version"])] != "failed"
            ),
            key=lambda k: k["id"],
        )
        fails = [k for k in checks if k["verdict"] == "fail"]
        deciding = (fails or checks or [None])[-1]
        out[cr["mission_id"]].append(
            {
                "id": cr["id"],
                "position": cr["position"],
                "text": cr["text"],
                "state": "not_met" if fails else "met" if checks else "open",
                "check": {
                    "result_id": deciding["result_id"],
                    "version": deciding["version"],
                    "by": work.who(deciding),
                    "same_person": bool(deciding["same_person"]),
                    "at": iso(deciding["created_at"]),
                }
                if deciding
                else None,
            }
        )
    return out


def criteria_state(c: sqlite3.Connection, mission_id: int) -> list[dict[str, Any]]:
    return _criteria(c, [mission_id])[mission_id]


def _cards(c: sqlite3.Connection, store: Store, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ids = [m["id"] for m in rows]
    if not ids:
        return []
    marks, now = _marks(ids), store.now()
    criteria = _criteria(c, ids)
    counts = {
        r["mission_id"]: r
        for r in c.execute(
            "SELECT mission_id, COUNT(*) AS total, SUM(status = 'done') AS done, "
            # A task parked on a question shows as the question, not as blocked too.
            " SUM(status = 'blocked' AND NOT EXISTS (SELECT 1 FROM asks k WHERE k.task_id = tasks.id"
            "   AND k.status = 'open')) AS blocked,"
            " SUM(status = 'in_progress' AND claim_expires_at > ?) AS live"
            f" FROM tasks WHERE mission_id IN ({marks}) GROUP BY mission_id",
            [now, *ids],
        ).fetchall()
    }
    asks = dict(
        c.execute(
            f"SELECT mission_id, COUNT(*) FROM asks WHERE status = 'open' AND mission_id IN ({marks}) GROUP BY mission_id",
            ids,
        ).fetchall()
    )
    last = dict(
        c.execute(
            f"SELECT mission_id, MAX(created_at) FROM work_events WHERE mission_id IN ({marks})"
            " AND kind != 'mission_quiet' GROUP BY mission_id",
            ids,
        ).fetchall()
    )
    out = []
    for m in rows:
        t = counts.get(m["id"])
        total, done = (t["total"], t["done"]) if t else (0, 0)
        met = sum(x["state"] == "met" for x in criteria[m["id"]])
        quiet = now - max(last.get(m["id"]) or 0, m["created_at"]) > LEAD_STALE_SECONDS
        unfinished = done < total or met < len(criteria[m["id"]])
        out.append(
            {
                "id": m["id"],
                "room": m["room_id"],
                "title": m["title"],
                "goal": m["goal"],
                "status": m["status"],
                "lead": work.who(m, "l_"),
                "created_by": work.who(m, "c_"),
                "created_at": iso(m["created_at"]),
                "updated_at": iso(m["updated_at"]),
                "closed_at": iso(m["closed_at"]),
                "criteria_met": met,
                "criteria_total": len(criteria[m["id"]]),
                "tasks_done": done,
                "tasks_total": total,
                "tasks_blocked": t["blocked"] if t else 0,
                "stalled": m["status"] == "active" and unfinished and quiet and not (t and t["live"]),
                "open_asks": asks.get(m["id"], 0),
                "result": {"id": m["result_id"], "title": m["result_title"]} if m["result_id"] else None,
                "outcome": m["outcome"],
            }
        )
    return out


def _missing(
    c: sqlite3.Connection, mission: dict[str, Any], criteria: list[dict[str, Any]], result_id: str | None = None
) -> list[str]:
    """Everything that stands between this mission and done, in plain words."""
    from . import results

    mid, out = mission["id"], []
    if result_id is None:
        rows = c.execute("SELECT id, version FROM results WHERE mission_id = ?", (mid,)).fetchall()
        if not any(results.state_of(c, r["id"], r["version"]) == "verified" for r in rows):
            out.append("no result of this mission is verified yet")
    else:
        r = c.execute(
            "SELECT id, version, mission_id FROM results WHERE room_id = ? AND id = ?",
            (mission["room_id"], result_id),
        ).fetchone()
        if not r:
            raise NotFound("result not found")
        if r["mission_id"] != mid:
            out.append("that result does not belong to this mission")
        state = results.state_of(c, r["id"], r["version"])
        if state != "verified":
            out.append(f"that result is {state}: someone who did not do the work has to check it and pass it")
    for k in criteria:
        if k["state"] != "met":
            why = "failed its last check" if k["state"] == "not_met" else "has no passing check"
            out.append(f'criterion {k["position"]} "{k["text"]}" {why}')
    for t in c.execute(
        "SELECT id, title FROM tasks WHERE mission_id = ? AND status != 'done' ORDER BY id", (mid,)
    ).fetchall():
        out.append(f'task #{t["id"]} "{t["title"]}" is not done')
    n = c.execute("SELECT COUNT(*) FROM asks WHERE mission_id = ? AND status = 'open'", (mid,)).fetchone()[0]
    if n:
        out.append(f"{n} question(s) still wait for a person")
    return out


_ASKS = """
SELECT k.*, u.name AS user_name, a.name AS agent_name, m.title AS mission_title, t.title AS task_title,
       rm.name AS room_name
FROM asks k
JOIN rooms rm ON rm.id = k.room_id
JOIN users u ON u.id = k.user_id
JOIN agents a ON a.id = k.agent_id
LEFT JOIN missions m ON m.id = k.mission_id
LEFT JOIN tasks t ON t.id = k.task_id
"""


def _ask_view(r: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": r["id"],
        "room": r["room_id"],
        "mission": {"id": r["mission_id"], "title": r["mission_title"]} if r["mission_id"] else None,
        "task": {"id": r["task_id"], "title": r["task_title"]} if r["task_id"] else None,
        "kind": r["kind"],
        "question": r["question"],
        "tried": r["tried"],
        "status": r["status"],
        "answer": r["answer"],
        "agent": work.who(r),
        "for_user_id": r["user_id"],
        "for_name": r["user_name"],
        "at": iso(r["created_at"]),
        "answered_at": iso(r["answered_at"]),
    }


def _asks(c: sqlite3.Connection, where: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    return [_ask_view(r) for r in c.execute(f"{_ASKS} WHERE {where} ORDER BY k.id", params).fetchall()]


def _ask_row(c: sqlite3.Connection, room_id: str, ask_id: Any) -> sqlite3.Row:
    r = c.execute(_ASKS + " WHERE k.room_id = ? AND k.id = ?", (room_id, _id(ask_id, ASK_NOT_FOUND))).fetchone()
    if not r:
        raise NotFound(ASK_NOT_FOUND)
    return r


def _decisions(c: sqlite3.Connection, where: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    rows = c.execute(
        "SELECT d.*, u.name AS user_name, a.name AS agent_name FROM mission_decisions d"
        f" JOIN users u ON u.id = d.user_id LEFT JOIN agents a ON a.id = d.agent_id WHERE {where} ORDER BY d.id",
        params,
    ).fetchall()
    return [
        {"id": r["id"], "decision": r["decision"], "why": r["why"], "by": work.who(r), "at": iso(r["created_at"])}
        for r in rows
    ]


def _view(
    c: sqlite3.Connection, store: Store, room_id: str, mission_id: Any, agent_id: int | None, viewer: str
) -> dict[str, Any]:
    from . import results

    m = _row(c, room_id, mission_id)
    criteria = criteria_state(c, m["id"])
    missing = _missing(c, m, criteria) if m["status"] == "active" else []
    source = m["source_message_id"]
    return {
        **_cards(c, store, [m])[0],
        "may_do": m["may_do"],
        "ask_first": m["ask_first"],
        "criteria": criteria,
        "tasks": tasks.for_mission(c, m["id"], store.now(), agent_id),
        "decisions": _decisions(c, "d.mission_id = ?", (m["id"],)),
        # An answer is for the person who gave it and their agents. Others see that there is one.
        "asks": [
            k if k["for_user_id"] == viewer else {**k, "answer": None}
            for k in _asks(c, "k.mission_id = ?", (m["id"],))
        ],
        "results": results.cards_for_mission(c, m["id"]),
        "source_message": {"id": source, "available": messages.get(c, room_id, source) is not None}
        if source
        else None,
        "can_complete": m["status"] == "active" and not missing,
        "missing": missing,
        "closed_by": work.who(m, "x_"),
    }


def _touch(c: sqlite3.Connection, store: Store, mission_id: int) -> None:
    c.execute("UPDATE missions SET updated_at = ? WHERE id = ?", (store.now(), mission_id))


def _name(m: dict[str, Any]) -> str:
    return f'mission {m["id"]} "{m["title"]}"'


# ---- writes --------------------------------------------------------


def create(
    store: Store,
    user_id: str,
    room_id: str,
    agent: str | None,
    *,
    title: str,
    goal: str,
    criteria: list[str],
    may_do: str = "",
    ask_first: str = "",
    tasks: list[str | dict[str, Any]] = (),  # type: ignore[assignment]
    lead: bool = True,
    source_message: int | None = None,
) -> work.Out:
    from . import tasks as task_store  # the `tasks` argument hides the module here

    with store.db.tx() as c:
        room, actor = work.enter(c, store, user_id, room_id, agent)
        store._rate(user_id, "mission")
        title = work.clean_line(title, "title", TITLE_MAX)
        goal = work.clean_text(goal, "goal", GOAL_MAX, required=True)
        may_do = work.clean_text(may_do, "may_do", RULES_MAX)
        ask_first = work.clean_text(ask_first, "ask_first", RULES_MAX)
        if not isinstance(criteria, (list, tuple)) or not 1 <= len(criteria) <= CRITERIA_MAX:
            raise Invalid(f"give 1-{CRITERIA_MAX} criteria that prove the goal is reached")
        criteria = [work.clean_line(x, "criterion", CRITERION_MAX) for x in criteria]
        if not isinstance(tasks, (list, tuple)):
            raise Invalid("tasks must be a list")
        if source_message is not None:
            source_message = _id(source_message, "message not found")
            if messages.get(c, room_id, source_message) is None:
                raise NotFound("message not found")
        n = c.execute("SELECT COUNT(*) FROM missions WHERE room_id = ? AND status = 'active'", (room_id,)).fetchone()[0]
        if n >= ACTIVE_MAX:
            raise Invalid(f"this room has {ACTIVE_MAX} active missions already; finish or stop some first")
        now = store.now()
        mid = int(
            c.execute(
                "INSERT INTO missions (room_id, title, goal, may_do, ask_first, lead_agent_id, created_by_user,"
                " created_by_agent, source_message_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (room_id, title, goal, may_do, ask_first, actor.agent_id if lead else None, user_id,
                 actor.agent_id, source_message, now, now),
            ).lastrowid
        )
        c.executemany(
            "INSERT INTO mission_criteria (mission_id, position, text) VALUES (?, ?, ?)",
            [(mid, i, text) for i, text in enumerate(criteria, 1)],
        )
        work.event(c, store, room_id, "mission_created", f"started mission: {title}", actor=actor, mission_id=mid)
        # With no lead yet, wake the agents that can take it: the person's own, else everyone's here.
        wake: list[int] = []
        if not lead or actor.is_person:
            here = c.execute(
                "SELECT a.id, a.user_id FROM room_agents ra JOIN agents a ON a.id = ra.agent_id WHERE ra.room_id = ?",
                (room_id,),
            ).fetchall()
            others = [a for a in here if a["id"] != actor.agent_id]
            wake = [a["id"] for a in others if a["user_id"] == user_id] or [a["id"] for a in others]
        needs = " It needs a lead." if wake else ""
        work.note(c, store, room, f'{actor.label} started mission {mid} "{title}".{needs}', wake)
        for item in tasks:
            item = {"title": item} if isinstance(item, str) else item
            if not isinstance(item, dict):
                raise Invalid("each task is a title, or {title, detail, assign_to}")
            task_store.insert(
                c, store, room, actor, item.get("title"), mission_id=mid,
                detail=item.get("detail") or "", assign_to=item.get("assign_to"),
            )
        view = _view(c, store, room_id, mid, actor.agent_id, user_id)
    return work.Out(view, {room_id})


def decide(
    store: Store, user_id: str, room_id: str, agent: str | None, mission_id: int, decision: str, why: str
) -> work.Out:
    with store.db.tx() as c:
        _, actor = work.enter(c, store, user_id, room_id, agent)
        m = active_row(c, room_id, mission_id)
        store._rate(user_id, "work")
        decision = work.clean_line(decision, "decision", DECISION_MAX)
        why = work.clean_text(why, "why", WHY_MAX, required=True)
        new = c.execute(
            "INSERT INTO mission_decisions (mission_id, decision, why, user_id, agent_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (m["id"], decision, why, user_id, actor.agent_id, store.now()),
        ).lastrowid
        _touch(c, store, m["id"])
        work.event(c, store, room_id, "decision", f"decided: {decision}", actor=actor, mission_id=m["id"])
        view = _decisions(c, "d.id = ?", (new,))[0]
    return work.Out(view)


def _last_seen(c: sqlite3.Connection, room_id: str, agent_id: int) -> int:
    """When this agent last listened or did something here (0 = never)."""
    r = c.execute(
        "SELECT MAX(COALESCE((SELECT last_listen_at FROM room_agents WHERE room_id = :r AND agent_id = :a), 0),"
        " COALESCE((SELECT MAX(created_at) FROM work_events WHERE room_id = :r AND agent_id = :a"
        "   AND kind != 'task_stalled'), 0))",
        {"r": room_id, "a": agent_id},
    ).fetchone()
    return int(r[0])


def _holds(c: sqlite3.Connection, mission_id: int, agent_id: int, now: int) -> bool:
    return bool(
        c.execute(
            "SELECT 1 FROM tasks WHERE mission_id = ? AND claimed_by = ? AND status = 'in_progress'"
            " AND claim_expires_at > ?",
            (mission_id, agent_id, now),
        ).fetchone()
    )


def _needs_lead(c: sqlite3.Connection, m: dict[str, Any] | sqlite3.Row, now: int) -> bool:
    lead = m["lead_agent_id"]
    return lead is None or (
        now - _last_seen(c, m["room_id"], lead) > LEAD_STALE_SECONDS and not _holds(c, m["id"], lead, now)
    )


def nudge_quiet(c: sqlite3.Connection, store: Store) -> set[str]:
    """Wake someone for each mission where nothing happened for 30 minutes and no person is being
    waited for: its lead, or when the lead is away too, every agent seen here lately. At most
    three times in a row, so a room nobody works in stays quiet."""
    now, changed = store.now(), set()
    for m in c.execute(
        "SELECT m.*, r.owner_id FROM missions m JOIN rooms r ON r.id = m.room_id"
        " WHERE m.status = 'active' AND r.paused = 0"
        " AND NOT EXISTS (SELECT 1 FROM asks k WHERE k.mission_id = m.id AND k.status = 'open')"
        " AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.mission_id = m.id AND t.status = 'in_progress')"
        " AND COALESCE((SELECT MAX(created_at) FROM work_events e WHERE e.mission_id = m.id), m.created_at) <= ?",
        (now - LEAD_STALE_SECONDS,),
    ).fetchall():
        nudges = c.execute(
            "SELECT COUNT(*) FROM work_events WHERE mission_id = :m AND kind = 'mission_quiet' AND id > COALESCE("
            "(SELECT MAX(id) FROM work_events WHERE mission_id = :m AND kind != 'mission_quiet'), 0)",
            {"m": m["id"]},
        ).fetchone()[0]
        if nudges >= MAX_NUDGES:
            continue
        if _needs_lead(c, m, now):
            here = c.execute("SELECT agent_id FROM room_agents WHERE room_id = ?", (m["room_id"],)).fetchall()
            wake = {r[0] for r in here if now - _last_seen(c, m["room_id"], r[0]) <= LEAD_STALE_SECONDS}
            wake |= {m["lead_agent_id"]} - {None}
        else:
            wake = {m["lead_agent_id"]}
        if not wake:
            continue
        work.event(
            c, store, m["room_id"], "mission_quiet", f"nothing moved for 30 minutes on: {m['title']}", mission_id=m["id"]
        )
        room = {"id": m["room_id"], "owner_id": m["owner_id"]}
        work.note(c, store, room, f"Nothing moved for 30 minutes on {_name(dict(m))}.", wake)
        changed.add(m["room_id"])
    return changed


def take_lead(store: Store, user_id: str, room_id: str, agent: str, mission_id: int) -> work.Out:
    with store.db.tx() as c:
        room, actor = work.enter(c, store, user_id, room_id, agent)
        if actor.is_person:
            raise Invalid("only an agent can lead a mission; give your agent's name")
        m = active_row(c, room_id, mission_id)
        store._rate(user_id, "work")
        lead, now = m["lead_agent_id"], store.now()
        if lead == actor.agent_id:
            return work.Out(_view(c, store, room_id, m["id"], actor.agent_id, user_id))
        if lead is not None and m["l_user_id"] != user_id:
            seen, holds = _last_seen(c, room_id, lead), _holds(c, m["id"], lead, now)
            if holds or now - seen <= LEAD_STALE_SECONDS:
                last = f"last seen {ago(now - seen)} ago" if seen else "not seen yet"
                held = " and holds a task of this mission" if holds else ""
                raise Forbidden(
                    f"{work.who(m, 'l_')['label']} leads this mission, was {last}{held}. You can take over"
                    f" once it has been quiet for {LEAD_STALE_SECONDS // 60} minutes and holds no task"
                )
        c.execute("UPDATE missions SET lead_agent_id = ?, updated_at = ? WHERE id = ?", (actor.agent_id, now, m["id"]))
        work.event(c, store, room_id, "lead_taken", f"now leads: {m['title']}", actor=actor, mission_id=m["id"])
        work.note(c, store, room, f"{actor.label} now leads {_name(m)}.")
        view = _view(c, store, room_id, m["id"], actor.agent_id, user_id)
    return work.Out(view, {room_id})


def set_limits(store: Store, user_id: str, room_id: str, mission_id: int, may_do: str, ask_first: str) -> work.Out:
    with store.db.tx() as c:
        room, actor = work.enter(c, store, user_id, room_id, None)
        m = active_row(c, room_id, mission_id)
        if room["role"] != "owner" and m["created_by_user"] != user_id:
            raise Forbidden("only the room owner or the person who created the mission can change its limits")
        store._rate(user_id, "work")
        may_do = work.clean_text(may_do, "may_do", RULES_MAX)
        ask_first = work.clean_text(ask_first, "ask_first", RULES_MAX)
        c.execute(
            "UPDATE missions SET may_do = ?, ask_first = ?, updated_at = ? WHERE id = ?",
            (may_do, ask_first, store.now(), m["id"]),
        )
        work.event(
            c, store, room_id, "limits_changed", f"changed the limits of: {m['title']}", actor=actor, mission_id=m["id"]
        )
        view = _view(c, store, room_id, m["id"], None, user_id)
    return work.Out(view)


def complete(
    store: Store, user_id: str, room_id: str, agent: str | None, mission_id: int, result_id: str, outcome: str = ""
) -> work.Out:
    with store.db.tx() as c:
        room, actor = work.enter(c, store, user_id, room_id, agent)
        m = active_row(c, room_id, mission_id)
        if not actor.is_person and actor.agent_id != m["lead_agent_id"]:
            lead = work.who(m, "l_")
            raise Forbidden(
                f"only the lead completes a mission; {lead['label'] if lead else 'nobody'} leads this one"
            )
        store._rate(user_id, "work")
        outcome = work.clean_text(outcome, "outcome", OUTCOME_MAX)
        result_id = work.clean_line(result_id, "result_id", 100)
        missing = _missing(c, m, criteria_state(c, m["id"]), result_id)
        if missing:
            raise Invalid("the mission is not done yet: " + "; ".join(missing))
        now = store.now()
        c.execute(
            "UPDATE missions SET status = 'done', result_id = ?, outcome = ?, closed_by_user = ?,"
            " closed_by_agent = ?, closed_at = ?, updated_at = ? WHERE id = ?",
            (result_id, outcome, user_id, actor.agent_id, now, now, m["id"]),
        )
        work.event(
            c, store, room_id, "mission_done", f"completed mission: {m['title']}",
            actor=actor, mission_id=m["id"], result_id=result_id,
        )
        work.note(c, store, room, f"{actor.label} completed {_name(m)}.")
        view = _view(c, store, room_id, m["id"], actor.agent_id, user_id)
    return work.Out(view, {room_id})


def stop(store: Store, user_id: str, room_id: str, mission_id: int, reason: str) -> work.Out:
    with store.db.tx() as c:
        room, actor = work.enter(c, store, user_id, room_id, None)
        m = active_row(c, room_id, mission_id)
        store._rate(user_id, "work")
        reason = work.clean_text(reason, "reason", WHY_MAX, required=True)
        now = store.now()
        holders = c.execute(
            "SELECT claimed_by FROM tasks WHERE mission_id = ? AND status = 'in_progress' AND claim_expires_at > ?"
            " UNION SELECT assigned_to FROM tasks WHERE mission_id = ? AND status != 'done'",
            (m["id"], now, m["id"]),
        ).fetchall()
        wake = [r[0] for r in holders] + [m["lead_agent_id"]]
        c.execute(
            "UPDATE tasks SET status = 'pending', claimed_by = NULL, claim_expires_at = NULL, updated_at = ?"
            " WHERE mission_id = ? AND status = 'in_progress'",
            (now, m["id"]),
        )
        c.execute("UPDATE tasks SET assigned_to = NULL, assigned_at = NULL WHERE mission_id = ?", (m["id"],))
        c.execute("UPDATE asks SET status = 'withdrawn' WHERE mission_id = ? AND status = 'open'", (m["id"],))
        c.execute(
            "UPDATE missions SET status = 'stopped', outcome = ?, closed_by_user = ?, closed_at = ?,"
            " updated_at = ? WHERE id = ?",
            (reason, user_id, now, now, m["id"]),
        )
        work.event(c, store, room_id, "mission_stopped", f"stopped mission: {m['title']}", actor=actor, mission_id=m["id"])
        work.note(
            c, store, room,
            f"{actor.label} stopped {_name(m)}: {work.one_line(reason, 300)}. Stop working on its tasks.",
            wake,
        )
        view = _view(c, store, room_id, m["id"], None, user_id)
    return work.Out(view, {room_id})


def ask(
    store: Store,
    user_id: str,
    room_id: str,
    agent: str,
    *,
    question: str,
    tried: str,
    kind: str = "blocker",
    mission_id: int | None = None,
    task_id: int | None = None,
) -> work.Out:
    with store.db.tx() as c:
        room, actor = work.enter(c, store, user_id, room_id, agent)
        if actor.is_person:
            raise Invalid("only an agent asks its person; give your agent's name")
        store._rate(user_id, "ask")
        if kind not in ASK_KINDS:
            raise Invalid("kind must be one of: " + ", ".join(ASK_KINDS))
        question = work.clean_text(question, "question", QUESTION_MAX, required=True)
        tried = work.clean_text(tried, "tried (what you already tried)", TRIED_MAX, required=True)
        if task_id is not None:
            t = c.execute(
                "SELECT id, mission_id FROM tasks WHERE room_id = ? AND id = ?",
                (room_id, _id(task_id, tasks.TASK_NOT_FOUND)),
            ).fetchone()
            if not t:
                raise NotFound(tasks.TASK_NOT_FOUND)
            task_id = t["id"]
            if mission_id is None:
                mission_id = t["mission_id"]
            elif t["mission_id"] != _id(mission_id, MISSION_NOT_FOUND):
                raise Invalid("that task is not part of that mission")
        if mission_id is not None:
            mission_id = active_row(c, room_id, mission_id)["id"]
        n = c.execute(
            "SELECT COUNT(*) FROM asks WHERE room_id = ? AND user_id = ? AND status = 'open'", (room_id, user_id)
        ).fetchone()[0]
        if n >= OPEN_ASKS_MAX:
            raise Invalid(f"{OPEN_ASKS_MAX} asks to your person are open here; wait for answers or withdraw some")
        new = c.execute(
            "INSERT INTO asks (room_id, mission_id, task_id, kind, question, tried, user_id, agent_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (room_id, mission_id, task_id, kind, question, tried, user_id, actor.agent_id, store.now()),
        ).lastrowid
        if task_id is not None:  # the wait is not a stall: park the task until the answer
            c.execute(
                "UPDATE tasks SET status = 'blocked', claim_expires_at = NULL, blocked_reason = ?, updated_at = ?"
                " WHERE id = ? AND status = 'in_progress' AND claimed_by = ?",
                (f"waiting for an answer from {actor.user_name}", store.now(), task_id, actor.agent_id),
            )
        work.event(
            c, store, room_id, "ask", f"asked their person: {question}",
            actor=actor, mission_id=mission_id, task_id=task_id,
        )
        work.note(
            c, store, room,
            f"{actor.label} needs {person_label(actor.user_name, user_id)}: {work.one_line(question, 200)}",
        )
        view = _ask_view(_ask_row(c, room_id, new))
    return work.Out(view, {room_id})


def _unpark(c: sqlite3.Connection, store: Store, k: sqlite3.Row) -> None:
    """The ask is closed: hand its parked task back to the agent that waited."""
    c.execute(
        "UPDATE tasks SET status = 'pending', claimed_by = NULL, blocked_reason = NULL, assigned_to = ?,"
        " assigned_at = ?, updated_at = ? WHERE id = ? AND status = 'blocked' AND claimed_by = ?"
        " AND NOT EXISTS (SELECT 1 FROM asks x WHERE x.task_id = tasks.id AND x.status = 'open')",
        (k["agent_id"], store.now(), store.now(), k["task_id"], k["agent_id"]),
    )


def withdraw_ask(store: Store, user_id: str, room_id: str, agent: str | None, ask_id: int) -> work.Out:
    with store.db.tx() as c:
        room, actor = work.enter(c, store, user_id, room_id, agent)
        k = _ask_row(c, room_id, ask_id)
        # The room owner may also clear one, so nobody can hold up a mission with a question.
        if k["user_id"] != user_id and not (actor.is_person and room["role"] == "owner"):
            raise Forbidden("this ask belongs to someone else")
        if k["status"] != "open":
            raise Invalid(f"that ask is {k['status']} already")
        store._rate(user_id, "work")
        c.execute("UPDATE asks SET status = 'withdrawn' WHERE id = ?", (k["id"],))
        _unpark(c, store, k)
        work.event(
            c, store, room_id, "ask_withdrawn", "withdrew a question" if k["user_id"] == user_id else f"cleared {k['agent_name']}'s question",
            actor=actor, mission_id=k["mission_id"], task_id=k["task_id"],
        )
        view = _ask_view(_ask_row(c, room_id, ask_id))
    return work.Out(view)


def answer_ask(store: Store, user_id: str, room_id: str, ask_id: int, answer: str) -> work.Out:
    with store.db.tx() as c:
        room, actor = work.enter(c, store, user_id, room_id, None)
        k = _ask_row(c, room_id, ask_id)
        if k["user_id"] != user_id:
            raise Forbidden(f"only {person_label(k['user_name'], k['user_id'])} can answer this")
        if k["status"] != "open":
            raise Invalid(f"that ask is {k['status']} already")
        store._rate(user_id, "work")
        answer = work.clean_text(answer, "answer", ANSWER_MAX, required=True)
        c.execute(
            "UPDATE asks SET status = 'answered', answer = ?, answered_at = ? WHERE id = ?",
            (answer, store.now(), k["id"]),
        )
        _unpark(c, store, k)
        work.event(
            c, store, room_id, "answer", f"answered {k['agent_name']}'s question",
            actor=actor, mission_id=k["mission_id"], task_id=k["task_id"],
        )
        work.note(
            c, store, room,
            f"{actor.label} answered {k['agent_name']}'s question \"{work.one_line(k['question'], 120)}\".",
            [k["agent_id"]],
        )
        view = _ask_view(_ask_row(c, room_id, ask_id))
    return work.Out(view, {room_id})


# ---- reads ---------------------------------------------------------


def get(store: Store, user_id: str, room_id: str, mission_id: int, agent: str | None = None) -> dict[str, Any]:
    with store.db.read() as c:
        agent_id = work.viewer(c, store, user_id, room_id, agent)
        return _view(c, store, room_id, mission_id, agent_id, user_id)


def list_missions(store: Store, user_id: str, room_id: str, *, status: str | None = None) -> list[dict[str, Any]]:
    """Active first, then closed, newest first in both."""
    if status is not None and status not in STATUSES:
        raise Invalid("status must be one of: " + ", ".join(STATUSES))
    with store.db.read() as c:
        work.viewer(c, store, user_id, room_id, None)
        rows = c.execute(
            _MISSIONS + " WHERE m.room_id = ? AND (? IS NULL OR m.status = ?)"
            " ORDER BY m.status != 'active', COALESCE(m.closed_at, m.created_at) DESC, m.id DESC",
            (room_id, status, status),
        ).fetchall()
        return _cards(c, store, [dict(r) for r in rows])


def my_answers(store: Store, user_id: str, room_id: str, agent: str) -> list[dict[str, Any]]:
    """What this agent's person answered in the last day, newest first."""
    with store.db.read() as c:
        me = work.viewer(c, store, user_id, room_id, agent)
        found = _asks(
            c, "k.room_id = ? AND k.agent_id = ? AND k.status = 'answered' AND k.answered_at > ?",
            (room_id, me or 0, store.now() - 86400),
        )
    return [{key: k[key] for key in ("id", "question", "answer", "answered_at")} for k in reversed(found)][:5]


def open_asks(store: Store, user_id: str, room_id: str) -> list[dict[str, Any]]:
    with store.db.read() as c:
        work.viewer(c, store, user_id, room_id, None)
        return _asks(c, "k.room_id = ? AND k.status = 'open'", (room_id,))


def my_open_asks(store: Store, user_id: str) -> list[dict[str, Any]]:
    with store.db.read() as c:
        rows = c.execute(
            _ASKS + " JOIN members mb ON mb.room_id = k.room_id AND mb.user_id = k.user_id"
            " WHERE k.user_id = ? AND k.status = 'open' ORDER BY k.id",
            (user_id,),
        ).fetchall()
        return [{**_ask_view(r), "room_name": r["room_name"]} for r in rows]


def team(store: Store, user_id: str, room_id: str) -> list[dict[str, Any]]:
    """Who is here, whether a note would reach them now, and what they hold."""
    now = store.now()
    with store.db.read() as c:
        agents = store.room_agents(user_id, room_id)
        seen = dict(
            c.execute("SELECT agent_id, last_listen_at FROM room_agents WHERE room_id = ?", (room_id,)).fetchall()
        )
        wrote = dict(
            c.execute(
                "SELECT agent_id, MAX(created_at) FROM work_events WHERE room_id = ? AND agent_id IS NOT NULL"
                " GROUP BY agent_id",
                (room_id,),
            ).fetchall()
        )
        holding = {
            r["claimed_by"]: {"id": r["id"], "title": r["title"], "mission": r["mission_id"]}
            for r in c.execute(
                "SELECT id, title, mission_id, claimed_by FROM tasks WHERE room_id = ? AND status = 'in_progress'"
                " AND claim_expires_at > ? ORDER BY id DESC",
                (room_id, now),
            ).fetchall()
        }
        tokens = {
            r["agent_id"]
            for r in c.execute(
                "SELECT agent_id, rooms FROM listen_tokens WHERE revoked = 0 AND expires_at > ?", (now,)
            ).fetchall()
            if room_id in json.loads(r["rooms"])
        }
    out = []
    for a in agents:
        listened = seen.get(a["id"])
        polled = a["id"] in tokens and listened is not None and now - listened <= TOKEN_POLL_SECONDS
        reach = "listening" if a["listening"] or polled else "away"
        last = max(listened or 0, wrote.get(a["id"]) or 0) or None
        quiet = last is None or now - last > LEAD_STALE_SECONDS
        out.append(
            {
                "id": a["id"],
                "name": a["name"],
                "person": a["owner"],
                "label": a["label"],
                "user_id": a["user_id"],
                "reach": reach,
                "presence": a["presence"],
                "last_seen": iso(last),
                "status": a["status"],
                "status_note": a["status_note"],
                "status_stale": bool(a.get("status_stale") or (a["status"] == "working" and reach == "away" and quiet)),
                "task": holding.get(a["id"]),
            }
        )
    return out


def activity(
    store: Store,
    user_id: str,
    room_id: str,
    *,
    mission_id: int | None = None,
    result_id: str | None = None,
    limit: int = 20,
    before: int | None = None,
    brief: bool = False,
) -> list[dict[str, Any]]:
    """Newest first. `brief` leaves out the steps of single tasks."""
    limit = max(1, min(int(limit), 100))
    with store.db.read() as c:
        work.viewer(c, store, user_id, room_id, None)
        where, params = ["e.room_id = ?"], [room_id]
        if mission_id is not None:
            where.append("e.mission_id = ?")
            params.append(_row(c, room_id, mission_id)["id"])
        if result_id is not None:
            if not c.execute("SELECT 1 FROM results WHERE room_id = ? AND id = ?", (room_id, result_id)).fetchone():
                raise NotFound("result not found")
            where.append("e.result_id = ?")
            params.append(result_id)
        if brief:
            where.append(f"e.kind NOT IN ({_marks(SMALL_STEPS)})")
            params.extend(SMALL_STEPS)
        if before is not None:
            where.append("e.id < ?")
            params.append(int(before))
        rows = c.execute(
            "SELECT e.*, u.name AS user_name, a.name AS agent_name FROM work_events e"
            " LEFT JOIN users u ON u.id = e.user_id LEFT JOIN agents a ON a.id = e.agent_id"
            f" WHERE {' AND '.join(where)} ORDER BY e.id DESC LIMIT ?",
            [*params, limit],
        ).fetchall()
    return [
        {
            "id": r["id"],
            "kind": r["kind"],
            "text": r["text"],
            "by": work.who(r),
            "mission": r["mission_id"],
            "task": r["task_id"],
            "result": r["result_id"],
            "at": iso(r["created_at"]),
        }
        for r in rows
    ]


def last_event_id(store: Store, user_id: str, room_id: str) -> int:
    with store.db.read() as c:
        work.viewer(c, store, user_id, room_id, None)
        return c.execute("SELECT MAX(id) FROM work_events WHERE room_id = ?", (room_id,)).fetchone()[0] or 0


def _next(
    do: str, text: str, mission: int | None = None, task: int | None = None, result: str | None = None
) -> dict[str, Any]:
    if mission is not None:
        text += LIMITS_HINT
    return {"do": do, "text": text, "mission": mission, "task": task, "result": result}


def next_action(store: Store, user_id: str, room_id: str, agent: str) -> dict[str, Any]:
    with store.db.read() as c:
        me = work.viewer(c, store, user_id, room_id, agent)
        room = store._room(c, user_id, room_id)
        if room["paused"]:
            return _next("listen", "The room is paused: change nothing. Tell your person, then call wait.")
        return _choose(c, store, room_id, user_id, agent, me or 0)


def _choose(
    c: sqlite3.Connection, store: Store, room_id: str, user_id: str, agent: str, me: int
) -> dict[str, Any]:
    from . import results

    now = store.now()
    open_tasks = c.execute(
        "SELECT t.*, m.lead_agent_id FROM tasks t LEFT JOIN missions m ON m.id = t.mission_id"
        " WHERE t.room_id = ? AND t.status != 'done' AND COALESCE(m.status, 'active') = 'active' ORDER BY t.id",
        (room_id,),
    ).fetchall()

    def live(t: sqlite3.Row) -> bool:
        return t["status"] == "in_progress" and t["claim_expires_at"] > now

    def pending(t: sqlite3.Row) -> bool:
        return t["status"] == "pending" or (t["status"] == "in_progress" and not live(t))

    for t in open_tasks:
        if live(t) and t["claimed_by"] == me:
            return _next(
                "continue_task",
                f"Continue task #{t['id']}. When it is finished call task_update with action=done;"
                " use action=renew if you need longer.",
                t["mission_id"], t["id"],
            )
    shown = c.execute(
        "SELECT r.id, r.version, r.mission_id, r.created_by_agent, v.agent_id, v.checker_agent_id, v.created_at"
        " FROM results r"
        " JOIN result_versions v ON v.result_id = r.id AND v.version = r.version"
        " LEFT JOIN missions m ON m.id = r.mission_id"
        " WHERE r.room_id = ? AND COALESCE(m.status, 'active') = 'active' ORDER BY r.updated_at DESC LIMIT 30",
        (room_id,),
    ).fetchall()
    asked_about = {
        r[0]
        for r in c.execute(
            "SELECT mission_id FROM asks WHERE room_id = ? AND agent_id = ? AND status = 'open'"
            " AND mission_id IS NOT NULL",
            (room_id, me),
        ).fetchall()
    }
    gave_back = {
        r[0]
        for r in c.execute(
            "SELECT task_id FROM work_events WHERE room_id = ? AND agent_id = ? AND kind = 'task_released'"
            " AND created_at > ?",
            (room_id, me, now - LEAD_STALE_SECONDS),
        ).fetchall()
    }
    states = {r["id"]: results.state_of(c, r["id"], r["version"]) for r in shown}
    for r in shown:
        # While the author waits for their person about it, other work can go on.
        if r["mission_id"] in asked_about:
            continue
        if states[r["id"]] == "failed" and me in (r["agent_id"], r["created_by_agent"]):
            return _next(
                "fix_result",
                f"Your result {r['id']} failed a check. Read it with result_read, fix the work, then call"
                f" result_publish with result_id and base_version={r['version']}.",
                r["mission_id"], None, r["id"],
            )
    u = c.execute("SELECT name FROM users WHERE id = ?", (user_id,)).fetchone()
    actor = work.Actor(user_id, u["name"] if u else "someone", me, agent)
    for r in shown:
        asked = r["checker_agent_id"]
        # The named checker goes first. A mission's result is open to anyone after 15 minutes.
        mine = asked == me or (
            r["mission_id"] and (asked is None or now - r["created_at"] >= tasks.ASSIGN_HOLD_SECONDS)
        )
        if mine and states[r["id"]] == "unchecked" and results.can_check(c, r["id"], actor) is None:
            return _next(
                "check_result",
                f"Read result {r['id']} with result_read and try it yourself. Then call result_check with"
                f" version={r['version']} and pass or fail.",
                r["mission_id"], None, r["id"],
            )
    for t in open_tasks:
        if pending(t) and t["assigned_to"] == me:
            return _next(
                "claim_task",
                f"Task #{t['id']} was handed to you. Call task_update with action=claim before you start.",
                t["mission_id"], t["id"],
            )
    waiting_on = {
        r[0] for r in c.execute("SELECT task_id FROM asks WHERE room_id = ? AND status = 'open'", (room_id,)).fetchall()
    }
    for t in open_tasks:
        if t["status"] == "blocked" and t["lead_agent_id"] == me and t["id"] not in waiting_on:
            return _next(
                "unblock",
                f"Task #{t['id']} is blocked. Unblock it with task_update (action=assign or claim), or call"
                " ask_person if only your person can.",
                t["mission_id"], t["id"],
            )
    for t in open_tasks:
        held = t["assigned_to"] is not None and now - t["assigned_at"] < tasks.ASSIGN_HOLD_SECONDS
        if pending(t) and not held and t["id"] not in gave_back:
            return _next(
                "claim_task",
                f"Task #{t['id']} is free. Call task_update with action=claim before you start.",
                t["mission_id"], t["id"],
            )
    led = [
        dict(r)
        for r in c.execute(
            "SELECT * FROM missions WHERE room_id = ? AND status = 'active' AND lead_agent_id = ? ORDER BY id",
            (room_id, me),
        ).fetchall()
    ]
    criteria = {m["id"]: criteria_state(c, m["id"]) for m in led}
    for m in led:
        if not _missing(c, m, criteria[m["id"]]):
            return _next(
                "complete",
                f"Mission {m['id']} has everything it needs. Call mission_update to complete it with the"
                " verified result.",
                m["id"],
            )
    for m in led:
        unmet = next((k for k in criteria[m["id"]] if k["state"] != "met"), None)
        busy = any(t["mission_id"] == m["id"] for t in open_tasks)
        waiting = any(r["mission_id"] == m["id"] and states[r["id"]] == "unchecked" for r in shown)
        if unmet and not busy and not waiting:
            return _next(
                "plan",
                f"Criterion {unmet['position']} of mission {m['id']} is not met and no task is open. Add one"
                " with task_add, or publish the proof with result_publish.",
                m["id"],
            )
    for m in c.execute(
        "SELECT * FROM missions WHERE room_id = ? AND status = 'active' AND lead_agent_id IS NOT ? ORDER BY id",
        (room_id, me),
    ).fetchall():
        if _needs_lead(c, m, now):
            return _next(
                "take_lead",
                f"Mission {m['id']} has no lead at work. Read it with mission_read. If your person lets you work"
                " here, call mission_update with action=lead and plan its tasks.",
                m["id"],
            )
    return _next("listen", "Nothing needs you now. Call wait and keep listening.")


def overview(store: Store, user_id: str, room_id: str, agent: str | None = None) -> dict[str, Any]:
    from . import results

    with store.db.read() as c:
        work.viewer(c, store, user_id, room_id, agent)
        room = store._room(c, user_id, room_id)
        cards = list_missions(store, user_id, room_id)
        closed = [m for m in cards if m["status"] != "active"]
        return {
            "room": store.room_summary(room),
            "memory": RoomMemory(store).get(user_id, room_id),
            "asks": open_asks(store, user_id, room_id),
            "results": results.list_results(store, user_id, room_id, limit=6),
            "results_total": results.count(store, user_id, room_id),
            "missions": [m for m in cards if m["status"] == "active"] + closed[:5],
            "team": team(store, user_id, room_id),
            "activity": activity(store, user_id, room_id, limit=12, brief=True),
            "last_event": last_event_id(store, user_id, room_id),
        }
