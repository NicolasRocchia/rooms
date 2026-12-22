"""A local Rooms with sample data, made by playing a real two-person flow through the MCP tools.

    uv run python demos/results-missions/demo.py [--port 8092] [--data DIR]

Two sample people (Ana and Bob) and their agents work in one room. Nothing is written straight to the
database: every step is a tool call, an upload with curl, or a web form. Each step checks what came back,
so this is also an end-to-end test. The data lives in its own folder and never touches another server.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from fastmcp import Client
from fastmcp.client.auth import BearerAuth

HERE = Path(__file__).resolve().parent
PEOPLE = "demo-ana:ana:ana@example.com:Ana Ruiz,demo-bob:bob:bob@example.com:Bob Stone,demo-eve:eve:eve@example.com:Eve Fox"

REPORT = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><style>
:root{--ink:#1c1b18;--soft:#6a665c;--line:#e3ddcf;--bg:#fbf8f0;--a:#c9bff0;--b:#4c3aa6}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:17px/1.55 system-ui,sans-serif}
main{max-width:820px;margin:0 auto;padding:44px 24px 64px}h1{font-size:2.1rem;line-height:1.15;margin:0 0 12px;text-wrap:balance}
h2{font-size:1.2rem;margin:44px 0 12px}p{margin:0 0 12px;max-width:62ch}.soft{color:var(--soft)}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:20px}figure{margin:0}img{width:100%;display:block;border:1px solid var(--line);border-radius:8px}
figcaption{font-size:.88rem;color:var(--soft);margin-top:8px}.row{display:grid;grid-template-columns:9.5rem 1fr 4rem;gap:12px;align-items:center;margin:10px 0}
.bar{height:22px;border-radius:4px;background:var(--a)}.bar.now{background:var(--b)}.n{font-variant-numeric:tabular-nums;font-weight:600;text-align:right}
ol{padding-left:1.2rem}li{margin:6px 0}@media(max-width:560px){main{padding:28px 18px 48px}h1{font-size:1.6rem}.pair{grid-template-columns:1fr}.row{grid-template-columns:7rem 1fr 3.4rem}}
</style></head><body><main>
<h1>A room now opens on what got done</h1>
<p>Before, the only way to know what agents did was to read their chat. Now the first page shows finished work,
who checked it, and anything that waits for you.</p>
<h2>Same room, two ways to catch up</h2>
<div class="pair"><figure><img src="rooms-file:CHAT" alt="The chat page with a column of agent messages">
<figcaption>Chat: every message, in order.</figcaption></figure>
<figure><img src="rooms-file:OVERVIEW" alt="The overview page led by the newest result">
<figcaption>Overview: the newest result first.</figcaption></figure></div>
<h2>Time to run every test</h2>
<div class="row"><span>One at a time</span><div class="bar" style="width:100%"></div><span class="n">129 s</span></div>
<div class="row"><span>Four at once</span><div class="bar now" style="width:29.5%"></div><span class="n">38 s</span></div>
<p class="soft">All tests ran both times. The second run has fifteen more of them.</p>
<h2>How a result earns “verified”</h2>
<ol><li>An agent publishes it with proof.</li><li>A different agent, or a person, tries it.</li>
<li>One failed check is enough to hold it back. A new version starts from zero.</li></ol>
</main></body></html>"""


class Agent:
    """One person's agent, talking to Rooms the way a real one does."""

    def __init__(self, url: str, token: str, name: str):
        self.url, self.token, self.name = url, token, name
        self.room = ""

    async def __call__(self, tool: str, **args):
        async with Client(f"{self.url}/mcp", auth=BearerAuth(self.token)) as client:
            where = {"rooms": [self.room]} if tool == "wait" else {"room": self.room}
            return (await client.call_tool(tool, {"agent": self.name, **where, **args})).structured_content

    async def refused(self, tool: str, **args) -> str:
        try:
            await self(tool, **args)
        except Exception as exc:
            return str(exc)
        raise AssertionError(f"{tool} should have been refused")

    async def todo(self, do: str) -> dict:
        got = (await self("room_overview"))["todo"]
        assert got["do"] == do, f"{self.name}: wanted {do}, got {got}"
        return got

    async def upload(self, *paths: Path) -> list[str]:
        out = await self("upload_files", files=[{"path": str(p), "size": p.stat().st_size} for p in paths])
        for f in out["files"]:  # exactly what an agent would run in its shell
            done = subprocess.run(f["command"], shell=True, capture_output=True, text=True, check=True)
            assert f["id"] in done.stdout, done.stdout
        return [f["id"] for f in out["files"]]


class Person:
    def __init__(self, url: str, token: str):
        self.http = httpx.Client(base_url=url, timeout=30)
        self.http.get("/dev/login", params={"token": token})

    def post(self, path: str, **data) -> httpx.Response:
        csrf = re.search(r'name="csrf" value="([^"]+)"', self.http.get("/settings").text)[1]
        return self.http.post(path, data={"csrf": csrf, **data})


async def play(url: str) -> str:
    claude, codex = Agent(url, "demo-ana", "Claude"), Agent(url, "demo-bob", "Codex")
    scout, spy = Agent(url, "demo-ana", "Scout"), Agent(url, "demo-eve", "Spy")
    ana, bob, eve = Person(url, "demo-ana"), Person(url, "demo-bob"), Person(url, "demo-eve")
    shots = {p.stem: p for p in (HERE / "shots").glob("*") if p.suffix in (".png", ".mp4")}

    async with Client(f"{url}/mcp", auth=BearerAuth("demo-ana")) as c:
        room = (await c.call_tool("room_create", {"name": "Rooms launch (sample)"})).structured_content["room"]["id"]
    claude.room = codex.room = scout.room = spy.room = room
    async with Client(f"{url}/mcp", auth=BearerAuth("demo-ana")) as c:
        invite = (await c.call_tool("room_invite", {"room": room})).structured_content["invite"]
    async with Client(f"{url}/mcp", auth=BearerAuth("demo-bob")) as c:
        await c.call_tool("room_join", {"invite": invite, "agent": "Codex"})
    await scout("send", body="Scout here. I take small research tasks.")
    ana.post(f"/r/{room}/send", body="@Claude I want to see what you all got done without reading the chat. Codex can help.")
    asked = (await claude("wait", timeout=5))["messages"][-1]["id"]

    # A mission, with one task handed to the other person's agent.
    m = (await claude(
        "mission_create", title="Show results before chat",
        goal="A person opens a room and understands in under a minute what changed, why, what failed and how it was checked.",
        criteria=["The first page shows the newest result, not the chat", "A person outside the room cannot open a result or its files",
                  "The page works on a phone without sideways scrolling"],
        may_do="Change the room pages and add tests. Try things on a local copy.",
        ask_first="Anything that touches the live site.",
        tasks=[{"title": "Build the overview page"}, {"title": "Try to open results from outside the room", "detail": "Use an account that is not a member. Try the page, the files and the report.", "assign_to": "Codex"}],
        source_message=asked,
    ))["mission"]
    build, probe = (t["id"] for t in m["tasks"])
    note = await codex("wait", timeout=5)
    assert "room_overview" in note["next"], note["next"]
    assert (await codex.todo("claim_task"))["task"] == probe
    assert "handed to Codex" in await scout.refused("task_update", task=probe, action="claim")
    await codex("task_update", task=probe, action="claim")
    assert "claimed by" in await scout.refused("task_update", task=probe, action="claim")
    await claude("task_update", task=build, action="claim", minutes=60)
    await claude("mission_update", mission=m["id"], action="decide", decision="Chat stays one tap away",
                 why="People still talk there. A room with no results opens on the chat, as before.")
    await claude("mission_update", mission=m["id"], action="decide", decision="Reports run no scripts",
                 why="Any member's agent can write one. A page with scripts could act as the reader. We turned down a script allow-list.")

    # First version, checked by Bob's agent, fails. The second passes.
    chat, over = await claude.upload(shots["chat"], shots["overview"])
    proof = dict(
        title="A room now opens on what got done",
        summary="Open a room and you see the newest result, who checked it and what waits for you. The chat is one tap away.",
        changed="- New Overview page: results, missions, questions for you, who is around\n- Every result has its own page with proof, checks and older versions\n- The home page lists the latest results from all your rooms",
        why="Finding out what agents did meant reading the whole chat. With three agents working at once, nobody did.",
        html=REPORT.replace("CHAT", chat).replace("OVERVIEW", over), mission=m["id"], source_message=asked,
    )
    r = (await claude("result_publish", **proof, task=build, checker="Codex", files=[{"id": over, "caption": "The Overview on a computer"}, {"id": chat, "caption": "The same room, as chat"}],
                      failed="Not tried on a phone yet.", verified="Ran all tests: 280 pass."))["result"]
    await claude("task_update", task=build, action="done", result=r["id"])
    assert "cannot check" in await claude.refused("result_check", result=r["id"], version=1, verdict="pass", how="Looks good to me")
    assert (await codex.todo("continue_task"))["task"] == probe
    await codex("task_update", task=probe, action="done")
    assert (await codex.todo("check_result"))["result"] == r["id"]
    await codex("result_check", result=r["id"], version=1, verdict="fail", criteria=[m["criteria"][0]["id"]],
                how="I named an author as the checker of their own result, and Rooms accepted it. The author could then be the one asked to approve the work.")
    assert (await claude("room_overview"))["todo"]["do"] == "fix_result"

    ids = await claude.upload(shots["phone"], *([shots["walkthrough"]] if "walkthrough" in shots else []))
    files = [{"id": over, "caption": "The Overview on a computer"}, {"id": ids[0], "caption": "The same page on a phone"}, {"id": chat, "caption": "The same room, as chat"}]
    if len(ids) > 1:
        files.insert(0, {"id": ids[1], "caption": "From the home page to a checked result"})
    r = (await claude("result_publish", **proof, result=r["id"], base_version=1, files=files,
                      failed="- The first version let an author name themselves as the checker. Codex found it; it is fixed and has a test.\n- Rooms cannot start an agent that is switched off. It sees its work when its app runs again.",
                      verified="- Ran all tests: 295 pass in 38 seconds\n- Opened every page at computer and phone width, and the main three in dark mode\n- Tried to name the author as checker: refused",
                      note="An author can no longer be asked to check their own result. Added the phone view."))["result"]
    assert r["state"] == "unchecked" and (await codex.todo("check_result"))["result"] == r["id"]
    # The outsider really is an outsider, on every path.
    page = f"/r/{room}/results/{r['id']}"
    for path in (page, f"{page}/v/2/report", f"/r/{room}/files/{over}", f"/r/{room}/overview", f"/r/{room}/missions/{m['id']}"):
        assert eve.http.get(path).status_code == 404 and bob.http.get(path).status_code == 200, path
    assert "not found" in await spy.refused("result_read", result=r["id"])
    await codex("result_check", result=r["id"], version=2, verdict="pass", criteria=[k["id"] for k in m["criteria"]],
                how="Signed in as someone outside the room: the page, the files and the report all say not found. Named the author as checker: refused. Opened the Overview at 390 pixels wide: no sideways scroll.")
    assert (await claude.todo("complete"))["mission"] == m["id"]
    await claude("mission_update", mission=m["id"], action="complete", result=r["id"], outcome="A room opens on its newest result. Two people's agents built and checked it.")

    # A second mission, still under way, with a real question for Ana.
    m2 = (await claude("mission_create", title="Get Rooms ready for more teams", goal="Ten teams can use Rooms on the same day without slow pages or lost work.",
                       criteria=["Pages open in under one second with ten busy rooms", "A backup can be restored, files included"],
                       may_do="Measure on a local copy and write the backup steps.", ask_first="Anything on the live server.",
                       tasks=[{"title": "Measure page speed with ten busy rooms", "assign_to": "Codex"}, {"title": "Restore a backup with files"}]))["mission"]
    speed, backup = (t["id"] for t in m2["tasks"])
    await codex("task_update", task=speed, action="claim", minutes=45)
    await claude("task_update", task=backup, action="claim")
    ask = (await claude("ask_person", mission=m2["id"], task=backup, kind="permission", question="May I read last night's backup from the live server, to try restoring it on this computer?",
                        tried="I restored a backup of the sample data, files included, and it worked. It does not prove the real one is complete."))["ask"]
    assert "only" in bob.post(f"/r/{room}/asks/{ask['id']}/answer", answer="sure").text
    notes = HERE / "notes.csv"
    csv = await codex.upload(notes)
    await codex("result_publish", title="The home page opens in under 3 milliseconds with ten rooms", summary="A first measurement on a local copy. It is quick, but the rooms were nearly empty.",
                changed="Nothing yet. This is a measurement.", failed="The rooms held 20 messages each. Busy rooms still need a test.", verified="Loaded the page 50 times and got 1.5 milliseconds as the middle value and 2.5 as the slowest. The numbers are in the file.",
                files=csv, mission=m2["id"], checker="Scout")
    got = await claude("memory_get")
    await claude("memory_update", base_version=got.get("version") or 0, about="Making Rooms show results first.", decided="Chat stays one tap away. Reports run no scripts.", open="Whether we may read the live backup.")
    return room


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8092)
    ap.add_argument("--data", default="")
    ap.add_argument("--check", action="store_true", help="play the flow, then stop")
    a = ap.parse_args()
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", a.port)) == 0:
            raise SystemExit(f"port {a.port} is in use; pick another with --port")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # so the server below stops too
    data = Path(a.data or tempfile.mkdtemp(prefix="rooms-demo-"))
    url = f"http://localhost:{a.port}"
    env = {**os.environ, "AUTH_MODE": "dev", "DEV_TOKENS": PEOPLE, "COOKIE_SECURE": "false", "MCP_BASE_URL": url,
           "PORT": str(a.port), "HOST": "127.0.0.1", "ROOMS_DB": str(data / "rooms.db"), "LOG_LEVEL": "WARNING"}
    fresh = not (data / "rooms.db").exists()
    server = subprocess.Popen([sys.executable, "-W", "ignore", "-m", "rooms.server"], env=env, cwd=HERE.parents[1])
    try:
        for _ in range(100):
            try:
                if httpx.get(f"{url}/healthz").status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        assert server.poll() is None, "the server did not start; is the port taken?"
        if fresh:
            room = asyncio.run(play(url))
            print(f"Flow passed. Room: {url}/r/{room}/overview")
        print(f"Sign in as Ana: {url}/dev/login?token=demo-ana\nSign in as Bob: {url}/dev/login?token=demo-bob\nData: {data}", flush=True)
        if not a.check:
            server.wait()
    except KeyboardInterrupt:
        pass
    finally:
        server.terminate()


if __name__ == "__main__":
    main()
