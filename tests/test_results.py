"""Results and private uploads (docs/results-missions.md)."""

from __future__ import annotations

import asyncio
import base64
import os
import secrets
import stat
import sys
import types
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import ClientDisconnect, Request
from starlette.responses import RedirectResponse, Response
from starlette.routing import Route
from starlette.testclient import TestClient

import rooms
from rooms import results, uploads, work
from rooms.db import Database
from rooms.store import Conflict, Forbidden, Invalid, NotFound, Store

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 40
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>'
HTML = b"<html><script>alert(1)</script></html>"
A, B, C = "user_alice", "user_bob", "user_carol"

try:
    from rooms import missions as _missions

    _missions.crew
except Exception:  # pragma: no cover - missions.py is built alongside this module
    _missions = types.ModuleType("rooms.missions")
    _missions.crew = lambda c, mission_id: {
        r[0] for r in c.execute("SELECT lead_agent_id FROM missions WHERE id = ?", (mission_id,)) if r[0]
    }
    sys.modules["rooms.missions"] = rooms.missions = _missions


class Clock:
    def __init__(self) -> None:
        self.t = 1_800_000_000.0

    def __call__(self) -> float:
        return self.t


class World:
    def __init__(self, tmp: Path) -> None:
        self.clock = Clock()
        self.store = Store(Database(str(tmp / "rooms.db")), self.clock)
        self.store.limits = {k: (100_000, w) for k, (_, w) in self.store.limits.items()}
        self.files = uploads.FileStore(str(tmp / "files"))
        for uid, name in ((A, "Alice"), (B, "Bob"), (C, "Carol")):
            self.store.upsert_user(uid, f"{name.lower()}@example.com", name)
        self.room = self.make_room(A, B)

    def make_room(self, owner: str, *others: str) -> str:
        room = self.store.create_room(owner, "Room")["id"]
        for uid in others:
            token, _ = self.store.create_invite(owner, room)
            self.store.join(uid, token)
        return room

    def sql(self, query: str, *params: Any) -> list[Any]:
        with self.store.db.tx() as c:
            return c.execute(query, params).fetchall()

    def agent(self, uid: str, name: str, room: str | None = None) -> int:
        with self.store.db.tx() as c:
            return work.enter(c, self.store, uid, room or self.room, name)[1].agent_id

    def slot(self, uid: str = A, *, name: str = "shot.png", mime: str = "image/png", size: int = len(PNG),
             agent: str | None = None, room: str | None = None) -> tuple[str, str]:
        file, token = uploads.create_slot(self.store, uid, room or self.room, agent, name, mime, size)
        return file["id"], token

    def upload(self, uid: str = A, data: bytes = PNG, **kw: Any) -> str:
        file_id, token = self.slot(uid, size=len(data), **kw)

        async def stream():
            yield data

        asyncio.run(uploads.receive(self.store, self.files, token, stream()))
        return file_id

    def publish(self, uid: str = A, agent: str | None = "Claude", **kw: Any) -> dict[str, Any]:
        kw = {"title": "Fixed login", "summary": "It works now", **kw}
        return results.publish(self.store, self.files, uid, kw.pop("room", self.room), agent, **kw).data

    def check(self, result: dict, uid: str = B, agent: str | None = "Codex", verdict: str = "pass", **kw: Any) -> dict:
        kw = {"version": result["version"], "how": "clicked through it", **kw}
        return results.check(self.store, uid, self.room, agent, result["id"], verdict=verdict, **kw).data

    def get(self, result: dict, uid: str = A, **kw: Any) -> dict[str, Any]:
        return results.get(self.store, uid, self.room, result["id"], **kw)

    def mission(self, lead: int | None = None, room: str | None = None) -> int:
        with self.store.db.tx() as c:
            return c.execute(
                "INSERT INTO missions (room_id, title, goal, lead_agent_id, created_by_user, created_at, updated_at)"
                " VALUES (?, 'Ship', 'Ship it', ?, ?, 0, 0)",
                (room or self.room, lead, A),
            ).lastrowid

    def woken(self) -> set[int]:
        last = self.sql("SELECT MAX(id) FROM messages")[0][0]
        return {r[0] for r in self.sql("SELECT agent_id FROM message_targets WHERE message_id = ?", last)}


@pytest.fixture
def w(tmp_path: Path) -> World:
    return World(tmp_path)


@pytest.fixture
def http(w: World):
    routes: list[Route] = []

    class Mcp:
        def custom_route(self, path: str, methods: list[str]):
            def deco(fn):
                routes.append(Route(path, fn, methods=methods))
                return fn

            return deco

    def route(path: str, methods: list[str]):
        """What web.py's decorator does that matters here."""

        def deco(fn):
            async def endpoint(request: Request) -> Response:
                user = request.headers.get("x-user")
                request.state.session = {"user": {"id": user}} if user else None
                try:
                    resp = await fn(request)
                except NotFound as exc:
                    resp = Response(str(exc), 404)
                resp.headers.setdefault("Content-Security-Policy", "default-src 'self'")
                resp.headers["Referrer-Policy"] = "same-origin"
                resp.headers.setdefault("Cache-Control", "no-store")
                return resp

            Mcp().custom_route(path, methods)(endpoint)
            return fn

        return deco

    app = types.SimpleNamespace(store=w.store, files=w.files)
    uploads.register_files(Mcp(), app, route, lambda request: RedirectResponse("/login", 303))
    with TestClient(Starlette(routes=routes), follow_redirects=False) as client:
        yield client


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def leftovers(w: World) -> list[str]:
    return sorted(os.listdir(w.files.root))


# ---- results -----------------------------------------------------------


def test_publish_view_and_listing(w: World) -> None:
    file_id = w.upload()
    out = w.publish(
        file_ids=[{"id": file_id, "caption": "after"}],
        links=["https://example.com/pr", {"url": "https://x.dev", "label": "PR"}],
        html="<p>hi</p>",
    )
    assert out["id"].startswith("res_") and out["version"] == 1 and out["state"] == "unchecked"
    assert out["files"][0] == {"id": file_id, "name": "shot.png", "mime": "image/png", "size": len(PNG),
                               "inline": "image", "caption": "after"}
    assert out["links"][0] == {"label": "example.com", "url": "https://example.com/pr"}
    assert out["by"]["name"] == "Claude" and "html" not in out
    assert w.get(out, include_html=True)["html"] == "<p>hi</p>"
    card = results.list_results(w.store, B, w.room)[0]
    assert (card["files"], card["thumb"], card["has_report"]) == (1, file_id, True)
    second = w.publish(title="Two")
    assert [r["id"] for r in results.list_results(w.store, A, w.room, limit=1)] == [second["id"]]
    assert [r["id"] for r in results.list_results(w.store, A, w.room, before=second["id"])] == [out["id"]]
    assert results.count(w.store, A, w.room) == 2
    assert results.latest_for_person(w.store, B)[0]["room_name"] == "Room"
    w.sql("UPDATE members SET archived_at = 1 WHERE user_id = ?", B)
    assert results.latest_for_person(w.store, B) == []


@pytest.mark.parametrize(
    "kw",
    [
        {"title": ""},
        {"summary": "x" * 601},
        {"links": ["http://example.com"]},
        {"links": ["https://u:p@example.com"]},
        {"links": ["javascript:alert(1)"]},
        {"links": ["https://a.dev"] * 11},
        {"html": "é" * (results.HTML_MAX // 2 + 1)},
        {"base_version": 1},
    ],
)
def test_publish_refuses_bad_input(w: World, kw: dict) -> None:
    with pytest.raises(Invalid):
        w.publish(**kw)


def test_outsiders_and_other_rooms_get_not_found(w: World) -> None:
    result = w.publish()
    file_id = w.upload()
    for call in (
        lambda: w.get(result, C),
        lambda: results.list_results(w.store, C, w.room),
        lambda: results.count(w.store, C, w.room),
        lambda: w.publish(C),
        lambda: w.slot(C),
        lambda: uploads.ticket(w.store, C, w.room),
        lambda: uploads.open_for_member(w.store, w.files, C, w.room, file_id),
    ):
        with pytest.raises(NotFound, match="room not found"):
            call()
    other = w.make_room(A)
    for call in (
        lambda: results.get(w.store, A, other, result["id"]),
        lambda: w.publish(room=other, file_ids=[file_id]),
        lambda: w.publish(room=other, result_id=result["id"], base_version=1),
        lambda: w.publish(room=other, mission_id=w.mission()),
        lambda: uploads.open_for_member(w.store, w.files, A, other, file_id),
        lambda: results.delete(w.store, w.files, A, other, result["id"]),
    ):
        with pytest.raises(NotFound):
            call()


def test_only_own_or_reused_files_attach(w: World) -> None:
    file_id = w.upload(A)
    with pytest.raises(NotFound, match="file not found"):
        w.publish(B, "Codex", file_ids=[file_id])
    first = w.publish(file_ids=[file_id])
    with pytest.raises(NotFound, match="file not found"):
        w.publish(B, "Codex", file_ids=[file_id])
    second = w.publish(B, "Codex", result_id=first["id"], base_version=1, file_ids=[file_id])
    assert second["files"][0]["id"] == file_id and second["by"]["name"] == "Codex"
    waiting, _ = w.slot(A)
    with pytest.raises(Invalid, match="not uploaded"):
        w.publish(file_ids=[waiting])


def test_versions_conflict_and_start_unchecked(w: World) -> None:
    first = w.publish()
    assert w.check(first)["state"] == "verified"
    for base in (None, 2):
        with pytest.raises(Conflict, match="version 1"):
            w.publish(result_id=first["id"], base_version=base)
    second = w.publish(result_id=first["id"], base_version=1, note="retry", title="Again")
    assert (second["version"], second["state"], second["checks"], second["is_current"]) == (2, "unchecked", [], True)
    assert [(v["version"], v["state"]) for v in second["versions"]] == [(2, "unchecked"), (1, "verified")]
    old = w.get(second, version=1)
    assert (old["title"], old["state"], old["is_current"]) == ("Fixed login", "verified", False)
    with pytest.raises(Conflict, match="version 2 is out"):
        w.check(first)


def test_authors_and_finishers_cannot_check(w: World) -> None:
    result = w.publish()
    with pytest.raises(Forbidden, match="published"):
        w.check(result, A, "Claude")
    mine = w.publish(A, None)
    with pytest.raises(Forbidden):
        w.check(mine, A, None)
    w.publish(B, "Codex", result_id=result["id"], base_version=1)
    with pytest.raises(Forbidden):
        w.check(w.get(result), B, "Codex")
    worker = w.agent(B, "Worker")
    task = w.sql(
        "INSERT INTO tasks (room_id, title, status, created_by_user, claimed_by, created_at, updated_at)"
        " VALUES (?, 'do', 'done', ?, ?, 0, 0) RETURNING id", w.room, A, worker,
    )[0][0]
    tied = w.publish(task_id=task)
    assert tied["tasks"] == [{"id": task, "title": "do"}]
    with pytest.raises(Forbidden, match="finished a task"):
        w.check(tied, B, "Worker")
    with pytest.raises(Invalid, match="already has result"):
        w.publish(B, "Worker", task_id=task)
    checked = w.check(tied, A, None)
    assert checked["checks"][0]["same_person"] is True
    assert w.check(w.publish(), B, "Worker")["checks"][0]["same_person"] is False


def test_fail_beats_pass_until_that_checker_changes(w: World) -> None:
    result = w.publish()
    w.check(result, B, "Codex")
    out = w.check(result, B, "Other", "fail")
    assert out["state"] == "failed" and out["checked_by"]["name"] == "Other"
    with w.store.db.read() as c:
        assert results.state_of(c, result["id"], 1) == "failed"
    assert results.list_results(w.store, A, w.room)[0]["state"] == "failed"
    assert w.check(result, B, "Other")["state"] == "verified"


def test_criteria_and_wakes(w: World) -> None:
    lead, claude = w.agent(A, "Lead"), w.agent(A, "Claude")
    mission = w.mission(lead)
    criterion = w.sql(
        "INSERT INTO mission_criteria (mission_id, position, text) VALUES (?, 1, 'logs in') RETURNING id", mission
    )[0][0]
    result = w.publish(mission_id=mission)
    assert result["mission"] == {"id": mission, "title": "Ship"} and w.woken() == {lead}
    codex = w.agent(B, "Codex")
    w.publish(mission_id=mission, checker="Codex")
    assert w.woken() == {codex}
    with pytest.raises(Invalid, match="cannot be the checker"):
        w.publish(checker="Claude")
    out = w.check(result, verdict="fail", criteria=[criterion])
    assert out["checks"][0]["criteria"] == [{"id": criterion, "text": "logs in"}]
    assert w.woken() == {claude, lead}
    w.check(result)
    assert w.woken() == {lead}
    with pytest.raises(NotFound):
        w.check(w.publish(), criteria=[criterion])
    w.sql("UPDATE missions SET status = 'done' WHERE id = ?", mission)
    with pytest.raises(Invalid, match="done"):
        w.publish(mission_id=mission)


def test_paused_room_stops_agents_not_people(w: World) -> None:
    result = w.publish()
    _, token = w.slot(A, agent="Claude")
    w.store.pause(A, w.room)
    with pytest.raises(Invalid, match="paused"):
        w.publish()

    async def stream():
        yield PNG

    with pytest.raises(Forbidden, match="paused"):
        asyncio.run(uploads.receive(w.store, w.files, token, stream()))
    assert w.check(result, B, None)["state"] == "verified"


def test_delete_rights_and_bytes(w: World) -> None:
    kept, gone, proof = w.upload(B), w.upload(B), w.upload(A)
    result = w.publish(B, "Codex", file_ids=[kept, gone])
    w.publish(B, "Codex", file_ids=[kept])
    w.check(result, A, "Claude", file_ids=[proof])
    token, _ = w.store.create_invite(A, w.room)
    w.store.join(C, token)
    with pytest.raises(Forbidden, match="room owner"):
        results.delete(w.store, w.files, C, w.room, result["id"])
    assert results.delete(w.store, w.files, A, w.room, result["id"]).rooms == {w.room}
    assert leftovers(w) == [kept]
    with pytest.raises(NotFound):
        w.get(result)


def test_purged_source_message_keeps_the_result(w: World) -> None:
    message = w.store.send(A, w.room, "please fix login")["id"]
    result = w.publish(source_message=message)
    assert result["source_message"] == {"id": message, "available": True}
    with pytest.raises(NotFound):
        w.publish(source_message=999_999)
    w.clock.t += 200 * 86400
    w.store.purge_expired()
    assert w.get(result)["source_message"] == {"id": message, "available": False}


# ---- uploads -----------------------------------------------------------


def test_names_and_types(w: World, tmp_path: Path) -> None:
    assert uploads.clean_name("../../etc/passwd") == "passwd"
    assert uploads.clean_name("..\\..\\a\u202egnp.exe\n") == "agnp.exe"
    assert uploads.clean_name("..") == "file"
    long = uploads.clean_name("a" * 300 + ".png")
    assert len(long) == 120 and long.endswith(".png")
    for data, claimed, stored in (
        (SVG, "image/png", uploads.BINARY),
        (HTML, "image/png", uploads.BINARY),
        (HTML, "text/html", "text/html"),
        (PNG, "text/plain", "image/png"),
    ):
        file_id = w.upload(data=data, mime=claimed)
        assert w.sql("SELECT mime FROM result_files WHERE id = ?", file_id)[0][0] == stored
        assert stat.S_IMODE(os.stat(w.files.path(file_id)).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(w.files.root).st_mode) == 0o700
    for bad in ("../rooms.db", "f_../../../../etc/x", "f_ABCDEFGHIJKLMNOP"):
        with pytest.raises(NotFound):
            w.files.path(bad)


def test_slot_limits(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    for size in (0, uploads.FILE_MAX + 1, True):
        with pytest.raises(Invalid):
            uploads.create_slot(w.store, A, w.room, None, "a", "image/png", size)
    for _ in range(uploads.WAITING_MAX):
        w.slot(A)
    with pytest.raises(Invalid, match="waiting"):
        w.slot(A)
    monkeypatch.setattr(uploads, "ROOM_MAX", len(PNG) * uploads.WAITING_MAX)
    with pytest.raises(Invalid, match="out of file space"):
        w.slot(B)


def test_put_over_size_replay_and_disconnect(w: World, http: TestClient) -> None:
    _, token = w.slot(size=10)

    def chunks():
        yield b"x" * 8
        yield b"x" * 8

    assert http.put("/api/upload", headers=bearer(token), content=chunks()).status_code == 413
    assert http.put("/api/upload", headers=bearer(token), content=b"x" * 11).status_code == 413
    assert http.put("/api/upload", headers=bearer(token), content=b"").status_code == 400

    async def broken():
        yield b"abc"
        raise ClientDisconnect

    with pytest.raises(ClientDisconnect):
        asyncio.run(uploads.receive(w.store, w.files, token, broken()))
    assert leftovers(w) == []
    ok = http.put("/api/upload", headers=bearer(token), content=b"hello")
    assert ok.status_code == 200 and ok.json()["file"]["size"] == 5
    replay = http.put("/api/upload", headers=bearer(token), content=b"hello")
    assert replay.status_code == 401 and replay.json()["error"] == uploads.BAD_LINK
    assert http.put("/api/upload", content=b"x").status_code == 401


def test_put_after_expiry_or_leaving(w: World, http: TestClient) -> None:
    _, expired = w.slot()
    w.clock.t += uploads.SLOT_SECONDS
    assert http.put("/api/upload", headers=bearer(expired), content=PNG).status_code == 401
    _, left = w.slot(B)
    w.store.leave(B, w.room)
    assert http.put("/api/upload", headers=bearer(left), content=PNG).status_code == 401


async def test_concurrent_put_has_one_winner(w: World, http: TestClient) -> None:
    file_id, token = w.slot()
    refused = asyncio.Event()

    async def body():
        yield PNG[:8]
        await refused.wait()  # the first upload is still running when the second one is turned away
        yield PNG[8:]

    transport = httpx.ASGITransport(app=http.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        first = asyncio.create_task(client.put("/api/upload", headers=bearer(token), content=body()))
        async with asyncio.timeout(5):
            while not w.files.busy:
                await asyncio.sleep(0.01)
            second = await client.put("/api/upload", headers=bearer(token), content=PNG)
            refused.set()
            assert (await first).status_code == 200
    assert second.status_code == 409
    assert leftovers(w) == [file_id]


def test_downloads_are_private_and_inert(w: World, http: TestClient) -> None:
    attached, loose = w.upload(name="año \"1\".png"), w.upload()
    svg = w.upload(data=SVG, name="x.svg", mime="image/svg+xml")
    w.publish(file_ids=[attached, svg])
    bob = bearer(uploads.ticket(w.store, B, w.room))
    r = http.get(f"/api/files/{attached}", headers=bob)
    assert r.status_code == 200 and r.content == PNG
    assert r.headers["content-type"] == "image/png"
    assert r.headers["content-disposition"] == "inline; filename*=utf-8''a%C3%B1o%20%221%22.png"
    assert r.headers["content-security-policy"] == "default-src 'none'; sandbox"
    assert r.headers["cross-origin-resource-policy"] == "same-origin"
    assert r.headers["cache-control"] == "private, no-store"
    assert r.headers["x-content-type-options"] == "nosniff"
    part = http.get(f"/api/files/{attached}", headers={**bob, "Range": "bytes=1-3"})
    assert (part.status_code, part.content) == (206, b"PNG")
    assert part.headers["content-security-policy"] == "default-src 'none'; sandbox"
    bad = http.get(f"/api/files/{svg}", headers=bob)
    assert bad.headers["content-type"] == uploads.BINARY
    assert bad.headers["content-disposition"].startswith("attachment;")
    missing = http.get(f"/api/files/f_{secrets.token_hex(8)}", headers=bob)
    unseen = http.get(f"/api/files/{loose}", headers=bob)
    assert unseen.status_code == 404 and unseen.json() == missing.json()
    assert http.get(f"/api/files/{loose}", headers=bearer(uploads.ticket(w.store, A, w.room))).status_code == 200
    other = w.make_room(B)
    assert http.get(f"/api/files/{attached}", headers=bearer(uploads.ticket(w.store, B, other))).status_code == 404

    web = f"/r/{w.room}/files/{attached}"
    assert http.get(web).status_code == 303
    assert http.get(web, headers={"x-user": B}).content == PNG
    assert http.get(web, headers={"x-user": C}).status_code == 404

    w.store.leave(B, w.room)
    assert http.get(f"/api/files/{attached}", headers=bob).status_code == 401
    old = bearer(uploads.ticket(w.store, A, w.room))
    w.clock.t += uploads.TICKET_SECONDS
    assert http.get(f"/api/files/{attached}", headers=old).status_code == 401


def test_report_is_sandboxed_and_inlines_images(w: World, http: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    shot, loose = w.upload(), w.upload()
    html = f'<script>alert(1)</script><img src="rooms-file:{shot}"><img src=\'rooms-file:{loose}\'>'
    result = w.publish(html=html, file_ids=[shot])
    url = f"/r/{w.room}/results/{result['id']}/v/1/report"
    r = http.get(url, headers={"x-user": B})
    assert r.status_code == 200
    assert r.headers["content-security-policy"] == (
        "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; media-src data:;"
        " form-action 'none'; base-uri 'none'; frame-ancestors 'self'; sandbox"
    )
    assert r.headers["referrer-policy"] == "no-referrer"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"
    assert r.text.startswith("<!doctype html>") and "<script>alert(1)</script>" in r.text
    assert f"data:image/png;base64,{base64.b64encode(PNG).decode()}" in r.text
    assert "rooms-file:" not in r.text and "data:image/gif" in r.text
    assert http.get(url, headers={"x-user": C}).status_code == 404
    assert http.get(url.replace("/v/1/", "/v/9/"), headers={"x-user": B}).status_code == 404
    monkeypatch.setattr(results, "INLINE_MAX", 1)
    assert "data:image/png" not in http.get(url, headers={"x-user": B}).text
    full = w.publish(html="<!DOCTYPE html><html><body>x</body></html>")
    served = results.report_html(w.store, w.files, A, w.room, full["id"], 1)
    assert served == "<!DOCTYPE html><html><body>x</body></html>"


def test_sweep(w: World) -> None:
    used, unused = w.upload(), w.upload()
    w.publish(file_ids=[used])
    waiting, _ = w.slot()
    orphan, temp = "f_" + "a" * 16, ".tmp-f_" + "b" * 16 + "-0badf00d"
    for name in (orphan, temp, "keep.txt", "f_" + "c" * 16):
        Path(w.files.root, name).write_bytes(b"x")
    for name in (orphan, temp, "keep.txt", used):
        os.utime(Path(w.files.root, name), (0, 0))
    assert uploads.sweep(w.store, w.files) == 2
    assert leftovers(w) == sorted([used, unused, "f_" + "c" * 16, "keep.txt"])
    w.clock.t += uploads.UNATTACHED_SECONDS
    assert uploads.sweep(w.store, w.files) == 2
    assert [r[0] for r in w.sql("SELECT id FROM result_files")] == [used]
    assert unused not in leftovers(w) and waiting not in leftovers(w)


def test_a_finished_mission_keeps_the_proof_that_was_checked(w: World) -> None:
    mission = w.mission(w.agent(A, "Lead"))
    result = w.publish(mission_id=mission)
    w.sql("UPDATE missions SET status = 'done' WHERE id = ?", mission)
    with pytest.raises(Invalid, match="final"):
        w.publish(result_id=result["id"], base_version=1)


def test_one_token_runs_one_upload_at_a_time(w: World) -> None:
    slot, token = uploads.create_slot(w.store, A, w.room, "Claude", "a.txt", "text/plain", 4)

    async def go() -> None:
        async def slow():
            yield b"ab"
            with pytest.raises(Conflict):
                await uploads.receive(w.store, w.files, token, slow())
            yield b"cd"

        assert (await uploads.receive(w.store, w.files, token, slow()))["size"] == 4

    asyncio.run(go())


def test_uploads_stop_before_the_disk_is_full(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    _, token = uploads.create_slot(w.store, A, w.room, "Claude", "a.txt", "text/plain", 4)
    monkeypatch.setattr(w.files, "free", lambda: 10)
    with pytest.raises(Invalid, match="disk space"):
        asyncio.run(uploads.receive(w.store, w.files, token, None))


def test_running_uploads_count_against_the_disk(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    _, token = uploads.create_slot(w.store, A, w.room, "Claude", "a.txt", "text/plain", 4)
    monkeypatch.setattr(w.files, "free", lambda: uploads.DISK_KEEP + 100)
    w.files.busy["another"] = 97
    with pytest.raises(Invalid, match="disk space"):
        asyncio.run(uploads.receive(w.store, w.files, token, None))
