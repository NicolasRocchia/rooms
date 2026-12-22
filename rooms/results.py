"""Results: versioned reports of what got done, and independent checks of them.

A version never changes. A check is pinned to the version it looked at, and whoever
did the work cannot check it (docs/results-missions.md).
"""

from __future__ import annotations

import base64
import json
import re
import sqlite3
import threading
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

from . import uploads, work
from .store import Conflict, Forbidden, Invalid, NotFound, Store, iso, person_label

TITLE_MAX = 160
SUMMARY_MAX = 600
SECTION_MAX = 6000
NOTE_MAX = 600
HOW_MAX = 1000
HTML_MAX = 512 * 1024
INLINE_MAX = 4 * 1024 * 1024  # a report is built in memory, on a server with 256 MB
_RENDER = threading.Lock()  # one report is built at a time
FILES_MAX = 20
CAPTION_MAX = 200
LINKS_MAX = 10
LABEL_MAX = 80
URL_MAX = 2000
RESULT_NOT_FOUND = "result not found"
VERDICTS = ("pass", "fail")

_BLANK = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7"
_SRC = re.compile(r"""(\bsrc\s*=\s*)(["']?)rooms-file:([A-Za-z0-9_]*)\2""", re.IGNORECASE)
_WRAP = (
    '<!doctype html><html><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width,initial-scale=1">'
    "<style>:root{{color-scheme:light dark}}body{{font:16px/1.55 system-ui,sans-serif;max-width:46rem;"
    "margin:0 auto;padding:1.25rem;overflow-wrap:break-word}}img,video,svg{{max-width:100%;height:auto}}"
    "pre{{overflow:auto}}table{{border-collapse:collapse}}td,th{{border:1px solid #8886;padding:.25rem .5rem}}"
    "</style></head><body>{}</body></html>"
)

_CARD = """
SELECT r.id, r.room_id, r.version AS latest, r.created_at, r.updated_at, r.mission_id, m.title AS mission_title,
       v.version, v.title, v.summary, v.html IS NOT NULL AS has_report,
       v.user_id, u.name AS user_name, v.agent_id, a.name AS agent_name
FROM results r
JOIN result_versions v ON v.result_id = r.id AND v.version = COALESCE(?, r.version)
JOIN users u ON u.id = v.user_id
LEFT JOIN agents a ON a.id = v.agent_id
LEFT JOIN missions m ON m.id = r.mission_id
"""

Pair = tuple[str, int]


# ---- checks and state --------------------------------------------------


def _pairs_in(pairs: Sequence[Pair]) -> tuple[str, list[Any]]:
    return "(VALUES " + ",".join("(?, ?)" for _ in pairs) + ")", [x for pair in pairs for x in pair]


def _verdicts(c: sqlite3.Connection, pairs: Sequence[Pair]) -> dict[Pair, list[sqlite3.Row]]:
    """Each checker's latest verdict for every (result, version), oldest first."""
    if not pairs:
        return {}
    values, params = _pairs_in(pairs)
    latest: dict[Pair, dict[tuple[str, int | None], sqlite3.Row]] = {}
    for r in c.execute(
        "SELECT k.id, k.result_id, k.version, k.verdict, k.user_id, u.name AS user_name, k.agent_id,"
        " a.name AS agent_name FROM result_checks k JOIN users u ON u.id = k.user_id"
        f" LEFT JOIN agents a ON a.id = k.agent_id WHERE (k.result_id, k.version) IN {values}"
        # Whoever finished a tied task did the work, also when that came after their check.
        " AND NOT EXISTS (SELECT 1 FROM tasks t WHERE t.result_id = k.result_id AND t.status = 'done'"
        "   AND t.claimed_by = k.agent_id) ORDER BY k.id",
        params,
    ).fetchall():
        of = latest.setdefault((r["result_id"], r["version"]), {})
        of.pop((r["user_id"], r["agent_id"]), None)
        of[(r["user_id"], r["agent_id"])] = r
    return {pair: list(rows.values()) for pair, rows in latest.items()}


def _state(rows: list[sqlite3.Row]) -> tuple[str, sqlite3.Row | None]:
    """One open fail wins. Also returns the newest check that decides the state."""
    for verdict, state in (("fail", "failed"), ("pass", "verified")):
        for r in reversed(rows):
            if r["verdict"] == verdict:
                return state, r
    return "unchecked", None


def state_of(c: sqlite3.Connection, result_id: str, version: int) -> str:
    return _state(_verdicts(c, [(result_id, version)]).get((result_id, version), []))[0]


def states_of(c: sqlite3.Connection, pairs: Sequence[tuple[str, int]]) -> dict[tuple[str, int], str]:
    found = _verdicts(c, pairs) if pairs else {}
    return {pair: _state(found.get(pair, []))[0] for pair in pairs}


def finished(c: sqlite3.Connection, result_id: str) -> bool:
    """True when the result belongs to a completed mission: its proof must not change any more."""
    return bool(
        c.execute(
            "SELECT 1 FROM results r JOIN missions m ON m.id = r.mission_id WHERE r.id = ? AND m.status = 'done'",
            (result_id,),
        ).fetchone()
    )


def can_check(c: sqlite3.Connection, result_id: str, actor: work.Actor) -> str | None:
    """None when `actor` may check this result, else why not."""
    if finished(c, result_id):
        return "its mission is done, so its proof is final"
    if actor.is_person:
        published = c.execute(
            "SELECT 1 FROM result_versions WHERE result_id = ? AND user_id = ? AND agent_id IS NULL",
            (result_id, actor.user_id),
        ).fetchone()
    else:
        published = c.execute(
            "SELECT 1 FROM result_versions WHERE result_id = ? AND agent_id = ?", (result_id, actor.agent_id)
        ).fetchone()
    if published:
        return "whoever published a version of this result cannot check it; someone else has to"
    if not actor.is_person and c.execute(
        "SELECT 1 FROM tasks WHERE result_id = ? AND claimed_by = ?",
        (result_id, actor.agent_id),
    ).fetchone():
        return "whoever holds or finished a task tied to this result cannot check it; someone else has to"
    return None


# ---- views -------------------------------------------------------------


def _cards(
    c: sqlite3.Connection, where: str, params: Sequence[Any], limit: int = -1, version: int | None = None
) -> list[dict[str, Any]]:
    rows = c.execute(
        f"{_CARD} WHERE {where} ORDER BY r.updated_at DESC, r.rowid DESC LIMIT ?", (version, *params, limit)
    ).fetchall()
    if not rows:
        return []
    pairs = [(r["id"], r["version"]) for r in rows]
    values, flat = _pairs_in(pairs)
    attached: dict[str, list[sqlite3.Row]] = {}
    for f in c.execute(
        "SELECT vf.result_id, vf.file_id, f.mime FROM result_version_files vf"
        f" JOIN result_files f ON f.id = vf.file_id WHERE (vf.result_id, vf.version) IN {values}"
        " ORDER BY vf.position",
        flat,
    ).fetchall():
        attached.setdefault(f["result_id"], []).append(f)
    verdicts = _verdicts(c, pairs)
    out = []
    for r in rows:
        state, decided = _state(verdicts.get((r["id"], r["version"]), []))
        files = attached.get(r["id"], [])
        out.append(
            {
                "id": r["id"],
                "room": r["room_id"],
                "mission": {"id": r["mission_id"], "title": r["mission_title"]} if r["mission_id"] else None,
                "version": r["version"],
                "title": r["title"],
                "summary": r["summary"],
                "state": state,
                "by": work.who(r),
                "at": iso(r["created_at"]),
                "updated_at": iso(r["updated_at"]),
                "has_report": bool(r["has_report"]),
                "files": len(files),
                "thumb": next((f["file_id"] for f in files if uploads.inline_kind(f["mime"]) == "image"), None),
                "checked_by": work.who(decided) if decided else None,
            }
        )
    return out


def cards_for_mission(c: sqlite3.Connection, mission_id: int) -> list[dict[str, Any]]:
    return _cards(c, "r.mission_id = ?", (mission_id,))


def _file(r: sqlite3.Row, caption: str = "") -> dict[str, Any]:
    return {
        "id": r["id"],
        "name": r["name"],
        "mime": r["mime"],
        "size": r["size"],
        "inline": uploads.inline_kind(r["mime"]),
        "caption": caption,
    }


def _row(c: sqlite3.Connection, room_id: str, result_id: str) -> sqlite3.Row:
    r = c.execute(
        "SELECT * FROM results WHERE id = ? AND room_id = ?", (str(result_id or ""), room_id)
    ).fetchone()
    if not r:
        raise NotFound(RESULT_NOT_FOUND)
    return r


def _version(c: sqlite3.Connection, row: sqlite3.Row, version: Any) -> sqlite3.Row:
    n = row["version"] if version is None else _int(version, "version")
    v = c.execute(
        "SELECT * FROM result_versions WHERE result_id = ? AND version = ?", (row["id"], n)
    ).fetchone()
    if not v:
        raise NotFound(RESULT_NOT_FOUND)
    return v


def _message(c: sqlite3.Connection, room_id: str, message_id: int | None) -> dict[str, Any] | None:
    if message_id is None:
        return None
    found = c.execute("SELECT 1 FROM messages WHERE id = ? AND room_id = ?", (message_id, room_id)).fetchone()
    return {"id": message_id, "available": bool(found)}


def _view(
    c: sqlite3.Connection, room_id: str, result_id: str, version: Any = None, include_html: bool = False
) -> dict[str, Any]:
    row = _row(c, room_id, result_id)
    v = _version(c, row, version)
    n = v["version"]
    out = _cards(c, "r.id = ?", (row["id"],), version=n)[0]
    history = c.execute(
        "SELECT v.version, v.note, v.created_at, v.user_id, u.name AS user_name, v.agent_id, a.name AS agent_name"
        " FROM result_versions v JOIN users u ON u.id = v.user_id LEFT JOIN agents a ON a.id = v.agent_id"
        " WHERE v.result_id = ? ORDER BY v.version DESC",
        (row["id"],),
    ).fetchall()
    verdicts = _verdicts(c, [(row["id"], h["version"]) for h in history])
    authors = {h["user_id"] for h in history}
    checks = []
    for k in c.execute(
        "SELECT k.*, u.name AS user_name, a.name AS agent_name FROM result_checks k"
        " JOIN users u ON u.id = k.user_id LEFT JOIN agents a ON a.id = k.agent_id"
        " WHERE k.result_id = ? AND k.version = ? ORDER BY k.id DESC",
        (row["id"], n),
    ).fetchall():
        criteria = c.execute(
            "SELECT m.id, m.text FROM result_check_criteria x JOIN mission_criteria m ON m.id = x.criterion_id"
            " WHERE x.check_id = ? ORDER BY m.position",
            (k["id"],),
        ).fetchall()
        proof = c.execute(
            "SELECT f.* FROM result_check_files x JOIN result_files f ON f.id = x.file_id"
            " WHERE x.check_id = ? ORDER BY x.file_id",
            (k["id"],),
        ).fetchall()
        checks.append(
            {
                "id": k["id"],
                "verdict": k["verdict"],
                "how": k["how"],
                "by": work.who(k),
                "same_person": k["user_id"] in authors,
                "at": iso(k["created_at"]),
                "criteria": [dict(x) for x in criteria],
                "files": [_file(f) for f in proof],
            }
        )
    attached = c.execute(
        "SELECT f.*, x.caption FROM result_version_files x JOIN result_files f ON f.id = x.file_id"
        " WHERE x.result_id = ? AND x.version = ? ORDER BY x.position",
        (row["id"], n),
    ).fetchall()
    out.update(
        changed=v["changed"],
        why=v["why"],
        failed=v["failed"],
        verified=v["verified"],
        note=v["note"],
        links=json.loads(v["links"]),
        files=[_file(f, f["caption"]) for f in attached],
        versions=[
            {
                "version": h["version"],
                "note": h["note"],
                "by": work.who(h),
                "at": iso(h["created_at"]),
                "state": _state(verdicts.get((row["id"], h["version"]), []))[0],
            }
            for h in history
        ],
        checks=checks,
        tasks=[
            dict(t)
            for t in c.execute("SELECT id, title FROM tasks WHERE result_id = ? ORDER BY id", (row["id"],))
        ],
        source_message=_message(c, room_id, v["source_message_id"]),
        is_current=n == row["version"],
    )
    if include_html:
        out["html"] = v["html"]
    return out


# ---- reads -------------------------------------------------------------


def get(
    store: Store,
    user_id: str,
    room_id: str,
    result_id: str,
    *,
    version: int | None = None,
    include_html: bool = False,
) -> dict[str, Any]:
    with store.db.read() as c:
        work.viewer(c, store, user_id, room_id, None)
        return _view(c, room_id, result_id, version, include_html)


def list_results(
    store: Store,
    user_id: str,
    room_id: str,
    *,
    limit: int = 30,
    before: str | None = None,
    mission_id: int | None = None,
) -> list[dict[str, Any]]:
    """Newest first. `before` is the id of the last card already shown."""
    limit = max(1, min(_int(limit, "limit"), 100))
    where, params = "r.room_id = ?", [room_id]
    with store.db.read() as c:
        work.viewer(c, store, user_id, room_id, None)
        if mission_id is not None:
            where += " AND r.mission_id = ?"
            params.append(_int(mission_id, "mission"))
        if before:
            _row(c, room_id, before)
            where += " AND (r.updated_at, r.rowid) < (SELECT updated_at, rowid FROM results WHERE id = ?)"
            params.append(before)
        return _cards(c, where, params, limit)


def count(store: Store, user_id: str, room_id: str) -> int:
    with store.db.read() as c:
        work.viewer(c, store, user_id, room_id, None)
        return c.execute("SELECT COUNT(*) FROM results WHERE room_id = ?", (room_id,)).fetchone()[0]


def latest_for_person(store: Store, user_id: str, limit: int = 6) -> list[dict[str, Any]]:
    """Newest results across the person's rooms that are not archived, each with room_name."""
    mine = "SELECT room_id FROM members WHERE user_id = ? AND archived_at IS NULL"
    with store.db.read() as c:
        names = dict(c.execute(f"SELECT id, name FROM rooms WHERE id IN ({mine})", (user_id,)).fetchall())
        cards = _cards(c, f"r.room_id IN ({mine})", (user_id,), max(1, min(_int(limit, "limit"), 100)))
    return [{**item, "room_name": names[item["room"]]} for item in cards]


def report_html(
    store: Store, files: uploads.FileStore, user_id: str, room_id: str, result_id: str, version: Any
) -> str:
    """The HTML report with its attached images inlined, ready to serve sandboxed."""
    with store.db.read() as c:
        work.viewer(c, store, user_id, room_id, None)
        v = _version(c, _row(c, room_id, result_id), version)
        images = {
            r["id"]: (r["mime"], r["size"])
            for r in c.execute(
                "SELECT f.id, f.mime, f.size FROM result_version_files x JOIN result_files f ON f.id = x.file_id"
                " WHERE x.result_id = ? AND x.version = ?",
                (v["result_id"], v["version"]),
            )
            if uploads.inline_kind(r["mime"]) == "image"
        }
    html = v["html"]
    if not html:
        raise NotFound("this version has no report")
    spent, cache = 0, {}

    def inline(match: re.Match[str]) -> str:
        nonlocal spent
        file_id, uri = match[3], _BLANK
        # Every occurrence counts: the page repeats the bytes each time.
        if file_id in images and spent + images[file_id][1] <= INLINE_MAX:
            try:
                if file_id not in cache:
                    data = base64.b64encode(files.read(file_id)).decode()
                    cache[file_id] = f"data:{images[file_id][0]};base64,{data}"
                uri = cache[file_id]
                spent += images[file_id][1]
            except FileNotFoundError:
                pass
        return f'{match[1]}"{uri}"'

    with _RENDER:
        html = _SRC.sub(inline, html)
    return html if re.search(r"<!doctype\s|<html[\s>]", html[:2000], re.IGNORECASE) else _WRAP.format(html)


# ---- input -------------------------------------------------------------


def _int(value: Any, what: str) -> int:
    try:
        n = int(str(value).strip())
    except ValueError:
        raise Invalid(f"{what} must be a whole number") from None
    if not 0 <= n < 2**63:
        raise Invalid(f"{what} is out of range")
    return n


def _list(value: Any, what: str, limit: int) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise Invalid(f"{what} must be a list")
    if len(value) > limit:
        raise Invalid(f"at most {limit} {what}")
    return list(value)


def _clean_html(html: Any) -> str | None:
    if html is None or html == "":
        return None
    if not isinstance(html, str):
        raise Invalid("html must be text")
    try:
        size = len(html.encode())
    except UnicodeError:
        raise Invalid("html is not valid text") from None
    if size > HTML_MAX:
        raise Invalid(f"html is larger than {HTML_MAX // 1024} KB")
    return html


def _links(value: Any) -> list[dict[str, str]]:
    out = []
    for item in _list(value, "links", LINKS_MAX):
        item = item if isinstance(item, dict) else {"url": item}
        url = item.get("url")
        bad = Invalid("each link must be an https URL without a user name or password")
        if not isinstance(url, str) or len(url) > URL_MAX or any(ch <= " " or ch == "\\" for ch in url):
            raise bad
        try:
            parts = urlsplit(url)
            host = parts.hostname
        except ValueError:
            raise bad from None
        if parts.scheme != "https" or not host or "@" in parts.netloc:
            raise bad
        label = work.clean_line(item.get("label"), "link label", LABEL_MAX, required=False)
        out.append({"label": label or host[:LABEL_MAX], "url": url})
    return out


def _files(
    c: sqlite3.Connection, room_id: str, actor: work.Actor, result_id: str, value: Any
) -> list[tuple[str, str]]:
    """(file id, caption) pairs the actor may attach: their own uploads, or files this result already has."""
    out: dict[str, str] = {}
    for item in _list(value, "files", FILES_MAX):
        item = item if isinstance(item, dict) else {"id": item}
        file_id = item.get("id")
        r = c.execute(
            "SELECT f.state, f.user_id, EXISTS (SELECT 1 FROM result_version_files x"
            " WHERE x.file_id = f.id AND x.result_id = ?) AS reused"
            " FROM result_files f WHERE f.id = ? AND f.room_id = ?",
            (result_id, str(file_id), room_id),
        ).fetchone()
        if not r or not (r["reused"] or r["user_id"] == actor.user_id):
            raise NotFound(uploads.FILE_NOT_FOUND)
        if r["state"] != "ready":
            raise Invalid(f"file {file_id} is not uploaded yet")
        if file_id in out:
            raise Invalid(f"file {file_id} is listed twice")
        out[file_id] = work.clean_line(item.get("caption"), "caption", CAPTION_MAX, required=False)
    return list(out.items())


def _checker(c: sqlite3.Connection, room_id: str, result_id: str, name: str) -> int:
    """The agent a publisher asks to check, by "Name" or "Name · Person #tag"."""
    wanted = " ".join(name.split()).casefold()
    agents = [
        work.Actor(r["user_id"], r["user_name"], r["id"], r["name"])
        for r in c.execute(
            "SELECT a.id, a.name, a.user_id, u.name AS user_name FROM room_agents ra"
            " JOIN agents a ON a.id = ra.agent_id JOIN users u ON u.id = a.user_id"
            " JOIN members m ON m.user_id = a.user_id AND m.room_id = ra.room_id WHERE ra.room_id = ?",
            (room_id,),
        )
    ]
    found = [a for a in agents if a.label.casefold() == wanted] or [
        a for a in agents if a.agent_name.casefold() == wanted
    ]
    if not found:
        raise Invalid(f"no agent called {name!r} in this room")
    if len(found) > 1:
        raise Invalid("several agents have that name; use one of: " + ", ".join(a.label for a in found))
    reason = can_check(c, result_id, found[0])
    if reason:
        raise Invalid(f"{found[0].label} cannot be the checker: {reason}")
    return found[0].agent_id


def _lead(c: sqlite3.Connection, mission_id: int | None) -> int | None:
    r = c.execute("SELECT lead_agent_id FROM missions WHERE id = ?", (mission_id,)).fetchone()
    return r[0] if r else None


# ---- writes ------------------------------------------------------------


def publish(
    store: Store,
    files: uploads.FileStore,
    user_id: str,
    room_id: str,
    agent: str | None,
    *,
    title: str,
    summary: str,
    changed: str = "",
    why: str = "",
    failed: str = "",
    verified: str = "",
    html: str | None = None,
    links: Sequence[Any] = (),
    file_ids: Sequence[str | dict[str, str]] = (),
    mission_id: int | None = None,
    task_id: int | None = None,
    result_id: str | None = None,
    base_version: int | None = None,
    note: str = "",
    source_message: int | None = None,
    checker: str | None = None,
) -> work.Out:
    """A new result, or with result_id and base_version the next version of one."""
    with store.db.tx() as c:
        room, actor = work.enter(c, store, user_id, room_id, agent)
        store._rate(user_id, "result")
        title = work.clean_line(title, "title", TITLE_MAX)
        summary = work.clean_text(summary, "summary", SUMMARY_MAX, required=True)
        sections = [
            work.clean_text(value, what, SECTION_MAX)
            for what, value in (("changed", changed), ("why", why), ("failed", failed), ("verified", verified))
        ]
        note = work.clean_text(note, "note", NOTE_MAX)
        html = _clean_html(html)
        link_list = _links(links)
        checker = work.clean_line(checker, "checker", 120, required=False)
        mission_id = None if mission_id is None else _int(mission_id, "mission")

        row = None
        if result_id is not None:
            row = _row(c, room_id, result_id)
            if base_version is None or _int(base_version, "base_version") != row["version"]:
                raise Conflict(
                    f"this result is at version {row['version']}; read it and publish with"
                    f" base_version={row['version']}"
                )
            if row["mission_id"] is not None:
                m = c.execute("SELECT status FROM missions WHERE id = ?", (row["mission_id"],)).fetchone()
                if m["status"] != "active":  # what proved it stays as it was checked
                    raise Invalid(f"that mission is {m['status']}, so its results are final; publish a new result")
            if mission_id is not None and mission_id != row["mission_id"]:
                raise Invalid("a new version cannot move the result to another mission")
        elif base_version is not None:
            raise Invalid("base_version only goes with result_id")

        task = None
        if task_id is not None:
            task = c.execute(
                "SELECT id, mission_id, status, result_id FROM tasks WHERE id = ? AND room_id = ?",
                (_int(task_id, "task"), room_id),
            ).fetchone()
            if not task:
                raise NotFound("task not found in this room")
            wanted = row["mission_id"] if row else mission_id
            if wanted is not None and task["mission_id"] != wanted:
                raise Invalid("that task is not part of this mission")
            # Re-pointing a finished task would let its finisher check the result it left.
            if task["status"] == "done" and task["result_id"] not in (None, result_id):
                raise Invalid(f"that task is done and already has result {task['result_id']}")

        if row is None:
            if mission_id is None and task:
                mission_id = task["mission_id"]
            if mission_id is not None:
                m = c.execute(
                    "SELECT status FROM missions WHERE id = ? AND room_id = ?", (mission_id, room_id)
                ).fetchone()
                if not m:
                    raise NotFound("mission not found")
                if m["status"] != "active":
                    raise Invalid(f"that mission is {m['status']}; publish under an active one")

        if source_message is not None:
            source_message = _int(source_message, "source_message")
            if not _message(c, room_id, source_message)["available"]:
                raise NotFound("message not found")

        rid = row["id"] if row else uploads.new_id("res_", 12)
        version = row["version"] + 1 if row else 1
        attached = _files(c, room_id, actor, rid, file_ids)
        now = store.now()
        if row:
            c.execute("UPDATE results SET version = ?, updated_at = ? WHERE id = ?", (version, now, rid))
            mission_id = row["mission_id"]
        else:
            c.execute(
                "INSERT INTO results (id, room_id, mission_id, version, created_by_user, created_by_agent,"
                " created_at, updated_at) VALUES (?, ?, ?, 1, ?, ?, ?, ?)",
                (rid, room_id, mission_id, user_id, actor.agent_id, now, now),
            )
        c.execute(
            "INSERT INTO result_versions (result_id, version, title, summary, changed, why, failed, verified,"
            " note, html, links, source_message_id, user_id, agent_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                rid,
                version,
                title,
                summary,
                *sections,
                note,
                html,
                json.dumps(link_list),
                source_message,
                user_id,
                actor.agent_id,
                now,
            ),
        )
        c.executemany(
            "INSERT INTO result_version_files (result_id, version, file_id, position, caption) VALUES (?, ?, ?, ?, ?)",
            [(rid, version, file_id, i, caption) for i, (file_id, caption) in enumerate(attached)],
        )
        if task:
            c.execute("UPDATE tasks SET result_id = ?, updated_at = ? WHERE id = ?", (rid, now, task["id"]))

        # After the version and its task are in, so the author can never be the one asked.
        asked = None
        if checker:
            asked = _checker(c, room_id, rid, checker)
        elif row:  # whoever failed the last version looks at the fix
            fails = [
                k["agent_id"]
                for k in _verdicts(c, [(rid, version - 1)]).get((rid, version - 1), [])
                if k["verdict"] == "fail" and k["agent_id"] not in (None, actor.agent_id)
            ]
            asked = fails[-1] if fails else None
        c.execute(
            "UPDATE result_versions SET checker_agent_id = ? WHERE result_id = ? AND version = ?", (asked, rid, version)
        )
        if asked:
            wake = {asked}
        elif mission_id is None:
            wake = set()
        else:
            wake = {_lead(c, mission_id)} - {None, actor.agent_id}
            if not wake:
                from . import missions  # here, because missions imports this module

                wake = missions.crew(c, mission_id) - {actor.agent_id}
        what = f'version {version} of "{title}"' if row else f'the result "{title}"'
        work.event(
            c,
            store,
            room_id,
            "result_updated" if row else "result_published",
            f"published {what}",
            actor=actor,
            mission_id=mission_id,
            task_id=task["id"] if task else None,
            result_id=rid,
        )
        ask = " Please check it." if asked else ""
        work.note(c, store, room, f"{actor.label} published {what} ({rid}).{ask}", wake)
        return work.Out(_view(c, room_id, rid), {room_id})


def check(
    store: Store,
    user_id: str,
    room_id: str,
    agent: str | None,
    result_id: str,
    *,
    version: int,
    verdict: str,
    how: str,
    criteria: Sequence[int] = (),
    file_ids: Sequence[str] = (),
) -> work.Out:
    """Pass or fail the current version, by someone who did not do the work."""
    with store.db.tx() as c:
        room, actor = work.enter(c, store, user_id, room_id, agent)
        store._rate(user_id, "result")
        row = _row(c, room_id, result_id)
        reason = can_check(c, row["id"], actor)
        if reason:
            raise Forbidden(reason)
        if _int(version, "version") != row["version"]:
            raise Conflict(f"version {row['version']} is out, look at that one")
        if verdict not in VERDICTS:
            raise Invalid("verdict must be pass or fail")
        how = work.clean_text(how, "how", HOW_MAX, required=True)
        ids = {_int(x, "criterion") for x in _list(criteria, "criteria", 12)}
        known = {
            r[0]
            for r in c.execute("SELECT id FROM mission_criteria WHERE mission_id = ?", (row["mission_id"],))
        }
        if ids - known:
            raise NotFound("criterion not found in this result's mission")
        proof = _files(c, room_id, actor, row["id"], file_ids)
        check_id = c.execute(
            "INSERT INTO result_checks (result_id, version, verdict, how, user_id, agent_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (row["id"], row["version"], verdict, how, user_id, actor.agent_id, store.now()),
        ).lastrowid
        c.executemany(
            "INSERT INTO result_check_criteria (check_id, criterion_id) VALUES (?, ?)",
            [(check_id, x) for x in sorted(ids)],
        )
        c.executemany(
            "INSERT INTO result_check_files (check_id, file_id) VALUES (?, ?)",
            [(check_id, file_id) for file_id, _ in proof],
        )
        v = _version(c, row, None)
        word = "passed" if verdict == "pass" else "failed"
        text = f'{word} version {row["version"]} of "{v["title"]}"'
        work.event(
            c, store, room_id, "result_checked", text, actor=actor, mission_id=row["mission_id"], result_id=row["id"]
        )
        wake = {_lead(c, row["mission_id"])}
        if verdict == "fail":
            wake.add(v["agent_id"])
        work.note(c, store, room, f"{actor.label} {text} ({row['id']}).", wake - {actor.agent_id})
        return work.Out(_view(c, room_id, row["id"]), {room_id})


def delete(store: Store, files: uploads.FileStore, user_id: str, room_id: str, result_id: str) -> work.Out:
    """Remove a result and the files only it used. People only: its publisher or the room owner."""
    with store.db.tx() as c:
        room, actor = work.enter(c, store, user_id, room_id, None)
        store._rate(user_id, "work")
        row = _row(c, room_id, result_id)
        if row["created_by_user"] != user_id and room["role"] != "owner":
            who = c.execute("SELECT name FROM users WHERE id = ?", (row["created_by_user"],)).fetchone()
            raise Forbidden(
                f"only {person_label(who['name'], row['created_by_user'])} or the room owner can delete this result"
            )
        title = _version(c, row, None)["title"]
        used = [
            r[0]
            for r in c.execute(
                "SELECT file_id FROM result_version_files WHERE result_id = ? UNION SELECT x.file_id"
                " FROM result_check_files x JOIN result_checks k ON k.id = x.check_id WHERE k.result_id = ?",
                (row["id"], row["id"]),
            )
        ]
        c.execute("DELETE FROM results WHERE id = ?", (row["id"],))
        gone = []
        for file_id in used:
            gone += c.execute(
                "DELETE FROM result_files WHERE id = ?"
                " AND NOT EXISTS (SELECT 1 FROM result_version_files v WHERE v.file_id = result_files.id)"
                " AND NOT EXISTS (SELECT 1 FROM result_check_files k WHERE k.file_id = result_files.id)"
                " RETURNING id",
                (file_id,),
            ).fetchall()
        text = f'deleted the result "{title}"'
        work.event(c, store, room_id, "result_deleted", text, actor=actor, mission_id=row["mission_id"])
        work.note(c, store, room, f"{actor.label} {text}.")
    for r in gone:
        files.remove(r[0])
    return work.Out({"id": row["id"], "deleted": True}, {room_id})
