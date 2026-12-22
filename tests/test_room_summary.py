"""The Summary in the Room panel, its live note and the Markdown download."""

from __future__ import annotations

import httpx
import pytest
from conftest import USERS, Live, _free_port, make_room, run_live

from rooms import messages
from rooms.config import Settings


@pytest.fixture(scope="module")
def live(tmp_path_factory: pytest.TempPathFactory):
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    settings = Settings(
        auth_mode="dev",
        base_url=url,
        db_path=str(tmp_path_factory.mktemp("summary") / "rooms.db"),
        dev_tokens={tok: user for tok, user in USERS.values()},
        cookie_secure=False,
        log_level="WARNING",
    )
    with run_live(settings, port) as server:
        yield server


def _summary(page: str) -> str:
    return page.split('<section id="summary">', 1)[1].split("</section>", 1)[0]


async def test_summary_shows_the_memory_escaped(live: Live):
    room = await make_room(live, "alice", "Summary room")
    alice = live.web("alice")
    empty = _summary(alice.get(f"/r/{room}").text)
    assert "No summary yet." in empty and "Download .md" not in empty and 'class="behind" data-version="0"' in empty

    parts = {p: f"<script>{p}</script>" for p in ("about", "decided", "open")}
    await live.call("alice", "memory_update", room=room, agent="Claude", base_version=0, **parts)
    shown = _summary(alice.get(f"/r/{room}").text)
    assert "<script>" not in shown
    for part in parts:
        assert f"&lt;script&gt;{part}&lt;/script&gt;" in shown
    assert f"Updated by {live.label('alice', 'Claude')}" in shown
    assert f'href="/r/{room}/summary.md"' in shown

    await live.call("alice", "memory_update", room=room, agent="Claude", base_version=1, open="")
    assert '<h4>Open</h4><p class="part muted">Nothing yet.</p>' in _summary(alice.get(f"/r/{room}").text)


async def test_summary_says_when_the_room_kept_talking(live: Live):
    room = await make_room(live, "alice", "Moving on")
    alice = live.web("alice")
    await live.call("alice", "send", room=room, agent="Claude", body="before")
    await live.call("alice", "memory_update", room=room, agent="Claude", base_version=0, decided="Blue")
    for table in ("room_memory", "messages"):
        live.sql(f"UPDATE {table} SET created_at = created_at - 60 WHERE room_id = ?", (room,))
    last = live.sql("SELECT MAX(id) FROM messages WHERE room_id = ?", (room,))[0][0]
    assert '<p class="behind" data-version="1"><span role="status"></span>' in _summary(alice.get(f"/r/{room}").text)

    first = await live.call("alice", "send", room=room, agent="Claude", body="Actually, green")
    shown = _summary(alice.get(f"/r/{room}").text)
    assert "1 new message since this summary was updated." in shown and 'class="behind on"' in shown
    assert f'<a href="#m{first["id"]}">See the first one</a>' in shown

    await live.call("alice", "send", room=room, agent="Claude", body="Yes, green")
    poll = alice.get(f"/r/{room}/poll", params={"after": last}).json()["summary"]
    assert poll["version"] == 1 and poll["first"] == first["id"]
    assert poll["note"].startswith("2 new messages since")
    assert "\nmessages_since: 2\n" in alice.get(f"/r/{room}/summary.md").text

    with live.app.store.db.tx() as c:
        for i in range(100):
            messages.insert(
                c, room_id=room, thread_id=None, author_user_id=live.sub("alice"), author_agent_id=None,
                body=f"more {i}", mentions=[], created_at=live.app.store.now(),
            )
    assert f'<a href="#m{first["id"]}" hidden>' in _summary(alice.get(f"/r/{room}").text)

    await live.call("alice", "memory_update", room=room, agent="Claude", base_version=1, decided="Green")
    poll = alice.get(f"/r/{room}/poll", params={"after": last}).json()["summary"]
    assert poll == {"version": 2, "note": "", "first": None}


async def test_summary_download(live: Live):
    room = await make_room(live, "alice", "Download room")
    await live.call("alice", "memory_update", room=room, agent="Claude", base_version=0, decided="Ship Friday")
    r = live.web("alice").get(f"/r/{room}/summary.md")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/markdown")
    assert r.headers["content-disposition"] == f'attachment; filename="{room}-summary.md"'
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "## Decided\n\nShip Friday\n" in r.text
    headers = {"Authorization": f"Bearer {live.token('alice')}"}
    api = f"{live.url}/api/v1/rooms/{room}/memory"
    assert httpx.get(api, params={"format": "markdown"}, headers=headers).text == r.text
    assert httpx.get(api, headers=headers).json()["messages_since"] == 0

    stranger = live.web("bob")
    real, missing = stranger.get(f"/r/{room}/summary.md"), stranger.get("/r/r_missing000/summary.md")
    assert real.status_code == missing.status_code == 404 and "Ship Friday" not in real.text
    signed_out = live.web(None).get(f"/r/{room}/summary.md")
    assert signed_out.status_code == 303 and signed_out.headers["location"].startswith("/login?")

