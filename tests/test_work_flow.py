"""The sample two-person flow, played for real: MCP tools, curl uploads and web forms on a live server."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
from conftest import _free_port, run_live

from rooms.config import Settings, parse_dev_tokens

spec = importlib.util.spec_from_file_location(
    "work_demo", Path(__file__).resolve().parents[1] / "demos/results-missions/demo.py"
)
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)


@pytest.fixture
def server(tmp_path):
    port = _free_port()
    settings = Settings(
        auth_mode="dev", base_url=f"http://127.0.0.1:{port}", db_path=str(tmp_path / "rooms.db"),
        dev_tokens=parse_dev_tokens(demo.PEOPLE), cookie_secure=False, log_level="WARNING",
    )
    with run_live(settings, port) as live:
        yield live


async def test_two_people_and_their_agents_finish_a_mission(server):
    room = await demo.play(server.url)
    ana, bob, eve = (demo.Person(server.url, f"demo-{n}") for n in ("ana", "bob", "eve"))
    claude = demo.Agent(server.url, "demo-ana", "Claude")
    claude.room = room

    # The overview leads with what got done.
    assert f'href="/r/{room}/overview"' in ana.http.get("/rooms?tab=all").text
    page = ana.http.get(f"/r/{room}/overview").text
    assert page.index("What got done") < page.index("The home page opens in under 3") < page.index("A room now opens on")
    assert 'data-k="asks"' not in page

    # An agent that is stuck can still ask its own person. It stays out of the way, and only Ana can answer.
    backup = (await claude("mission_read", mission=2))["mission"]["tasks"][1]["id"]
    await claude("ask_person", mission=2, task=backup, kind="permission", question="May I read the backup?", tried="A sample.")
    page = ana.http.get(f"/r/{room}/overview").text
    assert page.index("What got done") < page.index('data-k="asks"')
    assert "Yes, go ahead" in page and "Yes, go ahead" not in bob.http.get(f"/r/{room}/overview").text
    answer = re.search(rf"/r/{room}/asks/\d+/answer", page)[0]

    # No token on the form, or not Ana: refused, and the question stays open.
    assert ana.http.post(answer, data={"quick": "yes"}).status_code == 403
    assert bob.post(answer, quick="yes").status_code == 403
    assert eve.post(answer, quick="yes").status_code == 404
    parked = (await claude("mission_read", mission=2))["mission"]["tasks"][1]
    assert parked["status"] == "blocked" and "Ana Ruiz" in parked["blocked_reason"]

    # Her yes wakes the agent and hands the parked task back.
    assert ana.post(answer, quick="yes").status_code == 303
    woken = await claude("wait", timeout=5)
    assert any("answered Claude's question" in m["body"] for m in woken["messages"]) and "room_overview" in woken["next"]
    assert (await claude("room_overview"))["answers"][0]["answer"] == "Yes, go ahead."
    assert (await claude.todo("claim_task"))["task"] == parked["id"]
    assert ana.post(answer, quick="no").status_code == 400

    # A person who leaves loses the results at once.
    result = (await claude("result_read"))["results"][0]["id"]
    assert bob.http.get(f"/r/{room}/results/{result}").status_code == 200
    bob.post(f"/r/{room}/leave")
    assert bob.http.get(f"/r/{room}/results/{result}").status_code == 404


async def test_a_chat_only_room_still_opens_on_the_chat(server):
    ana = demo.Person(server.url, "demo-ana")
    room = ana.post("/rooms", name="Just chat").headers["location"].split("/r/")[1].split("?")[0]
    ana.http.get(f"/r/{room}")
    home = ana.http.get("/rooms?tab=all").text
    assert f'href="/r/{room}"' in home and f'href="/r/{room}/overview"' not in home
