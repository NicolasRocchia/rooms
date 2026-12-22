"""Missions, asks, next_action and mission tasks, against the store with a fake clock.

Results and checks are written by SQL so these tests do not depend on rooms/results.py."""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
import threading
import types

import pytest

import rooms
from rooms import missions, tasks, work
from rooms.db import Database
from rooms.store import Forbidden, Invalid, NotFound, Store, person_label


def _fake_results() -> types.ModuleType:
    """Stands in while rooms/results.py does not exist."""
    fake = types.ModuleType("rooms.results")

    def state_of(c, result_id, version):
        latest = {}
        for r in c.execute(
            "SELECT user_id, agent_id, verdict FROM result_checks WHERE result_id = ? AND version = ? ORDER BY id",
            (result_id, version),
        ):
            latest[(r[0], r[1])] = r[2]
        return "failed" if "fail" in latest.values() else "verified" if latest else "unchecked"

    def can_check(c, result_id, actor):
        mine = c.execute(
            "SELECT 1 FROM result_versions WHERE result_id = ? AND agent_id = ? UNION"
            " SELECT 1 FROM tasks WHERE result_id = ? AND claimed_by = ?",
            (result_id, actor.agent_id, result_id, actor.agent_id),
        ).fetchone()
        return "you did the work" if mine else None

    fake.state_of, fake.can_check = state_of, can_check
    fake.cards_for_mission = lambda c, mission_id: []
    fake.list_results = lambda store, user_id, room_id, **kw: []
    fake.count = lambda store, user_id, room_id: 0
    return fake


@pytest.fixture(autouse=True)
def results_module(monkeypatch):
    if importlib.util.find_spec("rooms.results") is None:
        fake = _fake_results()
        monkeypatch.setitem(sys.modules, "rooms.results", fake)
        monkeypatch.setattr(rooms, "results", fake, raising=False)


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self) -> float:
        return self.t


A, B = "user_alice", "user_bob"


class World:
    """Alice owns a room, Bob is a member, Eve is outside."""

    def __init__(self, path: str = ":memory:"):
        self.clock = Clock()
        self.store = Store(Database(path), clock=self.clock)
        self.store.limits = {k: (100_000, w) for k, (_, w) in self.store.limits.items()}
        for uid, name in ((A, "Alice"), (B, "Bob"), ("user_eve", "Eve")):
            self.store.upsert_user(uid, f"{name}@example.com", name)
        self.room = self.store.create_room(A, "R")["id"]
        self.join(self.room, B)

    def join(self, room: str, user: str) -> None:
        self.store.db.run(
            "INSERT INTO members (room_id, user_id, role, joined_at) VALUES (?, ?, 'member', ?)",
            (room, user, self.store.now()),
        )

    def agent(self, user: str, name: str) -> int:
        aid = self.store.agent(user, name)["id"]
        self.store.db.run("INSERT OR IGNORE INTO room_agents (room_id, agent_id) VALUES (?, ?)", (self.room, aid))
        return aid

    def mission(self, user=A, agent="Lead", criteria=("It works",), **kw) -> dict:
        return missions.create(
            self.store, user, self.room, agent, title="Ship", goal="Ship it", criteria=list(criteria), **kw
        ).data

    def task(self, mission: int | None = None, agent="Lead", user=A, **kw) -> int:
        return tasks.create(self.store, user, self.room, agent, "Do it", mission_id=mission, **kw).task["id"]

    def result(self, mission, user=A, agent="Lead", rid="res_1", version=1) -> str:
        aid, now = self.agent(user, agent), self.store.now()
        db = self.store.db
        db.run(
            "INSERT OR IGNORE INTO results (id, room_id, mission_id, version, created_by_user, created_by_agent,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (rid, self.room, mission, version, user, aid, now, now),
        )
        db.run("UPDATE results SET version = ? WHERE id = ?", (version, rid))
        db.run(
            "INSERT INTO result_versions (result_id, version, title, summary, user_id, agent_id, created_at)"
            " VALUES (?, ?, 'Report', 's', ?, ?, ?)",
            (rid, version, user, aid, now),
        )
        return rid

    def check(self, rid, user=B, agent="Checker", verdict="pass", criteria=(), version=1) -> None:
        aid, db = self.agent(user, agent), self.store.db
        cid = db.run(
            "INSERT INTO result_checks (result_id, version, verdict, how, user_id, agent_id, created_at)"
            " VALUES (?, ?, ?, 'ran it', ?, ?, ?)",
            (rid, version, verdict, user, aid, self.store.now()),
        ).lastrowid
        for k in criteria:
            db.run("INSERT INTO result_check_criteria VALUES (?, ?)", (cid, k))

    def inbox(self, user: str, agent: str) -> list[str]:
        aid = self.store.agent(user, agent)["id"]
        return [m["body"] for m in self.store.take_for_agent(user, aid, [self.room])]

    def nxt(self, user=A, agent="Lead") -> dict:
        return missions.next_action(self.store, user, self.room, agent)


@pytest.fixture
def w() -> World:
    return World()


def test_outsiders_and_other_rooms(w):
    m = w.mission()
    tid = w.task(m["id"])
    ask = missions.ask(w.store, A, w.room, "Lead", question="q", tried="t").data
    for call in (
        lambda: missions.get(w.store, "user_eve", w.room, m["id"]),
        lambda: missions.overview(w.store, "user_eve", w.room),
        lambda: missions.answer_ask(w.store, "user_eve", w.room, ask["id"], "x"),
        lambda: tasks.claim(w.store, "user_eve", w.room, "Spy", tid),
        lambda: missions.create(w.store, "user_eve", w.room, "Spy", title="t", goal="g", criteria=["c"]),
    ):
        with pytest.raises(NotFound, match="room not found"):
            call()
    other = w.store.create_room(A, "Other")["id"]
    for call in (
        lambda: missions.get(w.store, A, other, m["id"]),
        lambda: missions.decide(w.store, A, other, None, m["id"], "d", "w"),
        lambda: missions.answer_ask(w.store, A, other, ask["id"], "x"),
        lambda: missions.activity(w.store, A, other, mission_id=m["id"]),
        lambda: tasks.claim(w.store, A, other, "Lead", tid),
        lambda: tasks.create(w.store, A, other, "Lead", "x", mission_id=m["id"]),
    ):
        with pytest.raises(NotFound):
            call()


def test_agent_name_is_always_the_callers_own(w):
    m = w.mission()
    tid = w.task(m["id"])
    tasks.claim(w.store, A, w.room, "Lead", tid)
    w.join(w.room, "user_eve")
    with pytest.raises(tasks.ClaimConflict):
        tasks.done(w.store, B, w.room, "Lead", tid)
    d = missions.decide(w.store, B, w.room, "Lead", m["id"], "d", "why").data
    assert d["by"]["user_id"] == B


def test_two_agents_race_for_one_task(tmp_path):
    w = World(str(tmp_path / "r.db"))
    tid = w.task(w.mission()["id"])
    stores = [Store(Database(str(tmp_path / "r.db")), clock=w.clock) for _ in range(2)]
    wins, losses, gate = [], [], threading.Barrier(2)

    def run(store, user):
        gate.wait()
        try:
            tasks.claim(store, user, w.room, "Racer", tid)
            wins.append(user)
        except tasks.ClaimConflict:
            losses.append(user)

    threads = [threading.Thread(target=run, args=a) for a in zip(stores, (A, B))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(wins) == 1 and len(losses) == 1


def ready(w) -> tuple[dict, str]:
    m = w.mission()
    rid = w.result(m["id"])
    w.check(rid, criteria=[m["criteria"][0]["id"]])
    return m, rid


def test_complete_against_new_task_never_leaves_open_work(tmp_path):
    w = World(str(tmp_path / "r.db"))
    m, rid = ready(w)
    other = Store(Database(str(tmp_path / "r.db")), clock=w.clock)
    gate, errors = threading.Barrier(2), []

    def run(fn):
        gate.wait()
        try:
            fn()
        except Invalid as exc:
            errors.append(str(exc))

    threads = [
        threading.Thread(target=run, args=(f,))
        for f in (
            lambda: missions.complete(w.store, A, w.room, "Lead", m["id"], rid),
            lambda: tasks.create(other, A, w.room, "Lead", "late", mission_id=m["id"]),
        )
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    after = missions.get(w.store, A, w.room, m["id"])
    assert len(errors) == 1
    assert after["status"] == "active" or after["tasks_total"] == 0


def test_completion_lists_everything_missing_then_passes(w):
    m = w.mission(criteria=["It works", "It is fast"], tasks=["Build"])
    crit = [k["id"] for k in m["criteria"]]
    tid = m["tasks"][0]["id"]
    ask = missions.ask(w.store, A, w.room, "Lead", question="q", tried="t", mission_id=m["id"]).data
    rid = w.result(m["id"])
    with pytest.raises(Invalid) as err:
        missions.complete(w.store, A, w.room, "Lead", m["id"], rid)
    for part in ("unchecked", "criterion 1", "criterion 2", f"task #{tid}", "wait for a person"):
        assert part in str(err.value)
    w.check(rid, user=A, agent="Lead", criteria=crit)  # a self-check does not count
    assert [k["state"] for k in missions.get(w.store, A, w.room, m["id"])["criteria"]] == ["open", "open"]
    w.store.db.run("DELETE FROM result_checks")
    w.check(rid, criteria=crit)
    tasks.claim(w.store, A, w.room, "Lead", tid)
    tasks.done(w.store, A, w.room, "Lead", tid, rid)
    missions.answer_ask(w.store, A, w.room, ask["id"], "yes")
    view = missions.get(w.store, A, w.room, m["id"])
    assert view["can_complete"] and view["tasks"][0]["result"]["id"] == rid
    with pytest.raises(Forbidden, match="only the lead"):
        missions.complete(w.store, B, w.room, "Checker", m["id"], rid)
    done = missions.complete(w.store, A, w.room, "Lead", m["id"], rid, "shipped").data
    assert (done["status"], done["criteria_met"], done["result"]["id"]) == ("done", 2, rid)
    with pytest.raises(Invalid, match="done already"):
        w.task(m["id"])


def test_failed_check_wins_and_new_version_reopens(w):
    m, rid = ready(w)
    k = m["criteria"][0]["id"]
    state = lambda: missions.get(w.store, A, w.room, m["id"])["criteria"][0]["state"]  # noqa: E731
    assert state() == "met"
    w.check(rid, agent="Second", verdict="fail", criteria=[k])
    assert state() == "not_met" and w.nxt()["do"] == "fix_result"
    w.result(m["id"], version=2)
    assert state() == "open"
    assert w.nxt(B, "Checker")["do"] == "check_result"


def test_finisher_of_a_tied_task_does_not_count(w):
    m, rid = ready(w)
    tid = w.task(m["id"])
    tasks.claim(w.store, B, w.room, "Checker", tid)
    tasks.done(w.store, B, w.room, "Checker", tid, rid)
    assert missions.get(w.store, A, w.room, m["id"])["criteria"][0]["state"] == "open"


def test_stall_wakes_only_the_lead_and_third_blocks(w):
    m = w.mission()
    tid = w.task(m["id"])
    lead = w.agent(A, "Lead")
    worker, third = w.agent(B, "Worker"), w.agent(B, "Third")
    for n in (1, 2, 3):
        tasks.claim(w.store, B, w.room, "Worker", tid, 1)
        for who in ((A, "Lead"), (B, "Third"), (B, "Worker")):
            w.inbox(*who)
        w.clock.t += 61
        assert tasks.expire_due(w.store) == {w.room}
        assert w.store.pending_for_listen(B, third, [w.room]) == []
        assert w.store.pending_for_listen(B, worker, [w.room]) == []
        assert len(w.store.pending_for_listen(A, lead, [w.room])) == 1
        t = missions.get(w.store, A, w.room, m["id"])["tasks"][0]
        assert (t["stalls"], t["status"]) == (n, "blocked" if n == 3 else "pending")
    assert w.nxt()["do"] == "unblock"
    assert tasks.claim(w.store, B, w.room, "Worker", tid, 1).task["stalls"] == 0


def test_lead_that_stalls_wakes_the_crew(w):
    m = w.mission()
    first, second = w.task(m["id"]), w.task(m["id"])
    tasks.claim(w.store, B, w.room, "Worker", second)
    tasks.claim(w.store, A, w.room, "Lead", first, 1)
    w.inbox(B, "Worker")
    w.clock.t += 61
    tasks.expire_due(w.store)
    assert "ran out" in w.inbox(B, "Worker")[0]


def test_assignment_holds_fifteen_minutes(w):
    m = w.mission()
    w.agent(B, "Worker")
    tid = w.task(m["id"], assign_to="Worker")
    assert "handed to" in w.inbox(B, "Worker")[0]
    assert w.nxt(B, "Worker")["do"] == "claim_task"
    with pytest.raises(tasks.ClaimConflict, match="handed to Worker"):
        tasks.claim(w.store, B, w.room, "Other", tid)
    with pytest.raises(Forbidden):
        tasks.assign(w.store, B, w.room, "Other", tid, "Other")
    w.clock.t += 901
    got = tasks.claim(w.store, B, w.room, "Other", tid).task
    assert got["mine"] and got["assigned_to"] is None


def test_assign_needs_a_clear_name(w):
    tid = w.task(w.mission()["id"])
    w.agent(A, "Twin")
    w.agent(B, "Twin")
    with pytest.raises(Invalid, match=r"Twin · Alice .*Twin · Bob"):
        tasks.assign(w.store, A, w.room, "Lead", tid, "Twin")
    label = f"Twin · {person_label('Bob', B)}"
    assert tasks.assign(w.store, A, w.room, None, tid, label).task["assigned_to"] == label
    assert tasks.assign(w.store, A, w.room, None, tid, None).task["assigned_to"] is None
    with pytest.raises(Invalid, match="no agent"):
        tasks.assign(w.store, A, w.room, None, tid, "Ghost")


def test_paused_room_stops_agents_not_people(w):
    m = w.mission()
    tid = w.task(m["id"])
    plain = w.task()
    w.store.pause(A, w.room)
    for call in (
        lambda: tasks.claim(w.store, A, w.room, "Lead", tid),
        lambda: w.task(m["id"]),
        lambda: missions.decide(w.store, A, w.room, "Lead", m["id"], "d", "w"),
        lambda: missions.ask(w.store, A, w.room, "Lead", question="q", tried="t"),
    ):
        with pytest.raises(Invalid, match="paused"):
            call()
    assert tasks.claim(w.store, A, w.room, "Lead", plain).task["mine"]
    assert "paused" in w.nxt()["text"]
    assert missions.stop(w.store, B, w.room, m["id"], "enough").data["status"] == "stopped"


def test_ask_is_answered_by_its_own_person_only(w):
    m = w.mission()
    with pytest.raises(Invalid, match="tried"):
        missions.ask(w.store, B, w.room, "Worker", question="key?", tried=" ")
    ask = missions.ask(w.store, B, w.room, "Worker", question="key?", tried="looked", mission_id=m["id"]).data
    with pytest.raises(Forbidden, match="only Bob"):
        missions.answer_ask(w.store, A, w.room, ask["id"], "no")
    with pytest.raises(Forbidden):
        missions.withdraw_ask(w.store, A, w.room, "Lead", ask["id"])
    assert missions.my_open_asks(w.store, B)[0]["room_name"] == "R"
    w.inbox(B, "Worker")
    w.inbox(A, "Lead")
    assert missions.answer_ask(w.store, B, w.room, ask["id"], "use env").data["status"] == "answered"
    heard = w.inbox(B, "Worker")[0]
    assert "answered Worker's question" in heard and "use env" not in heard  # the chat is for everyone
    assert missions.my_answers(w.store, B, w.room, "Worker")[0]["answer"] == "use env"
    assert missions.my_answers(w.store, A, w.room, "Worker") == []
    assert missions.get(w.store, B, w.room, m["id"])["asks"][0]["answer"] == "use env"
    assert missions.get(w.store, A, w.room, m["id"])["asks"][0]["answer"] is None
    assert w.inbox(A, "Lead") == []


def test_limits_change_by_owner_or_creator_only(w):
    m = w.mission(may_do="read")
    with pytest.raises(Forbidden):
        missions.set_limits(w.store, B, w.room, m["id"], "everything", "")
    assert missions.set_limits(w.store, A, w.room, m["id"], "write", "").data["may_do"] == "write"


def test_leaving_frees_the_work(w):
    m = w.mission(B, "Worker")
    tid = w.task(m["id"], agent="Worker", user=B)
    tasks.claim(w.store, B, w.room, "Worker", tid)
    missions.ask(w.store, B, w.room, "Worker", question="q", tried="t")
    w.store.leave(B, w.room)
    view = missions.get(w.store, A, w.room, m["id"])
    assert view["lead"] is None and view["tasks"][0]["status"] == "pending"
    assert missions.open_asks(w.store, A, w.room) == []


def test_lead_takeover(w):
    m = w.mission()
    with pytest.raises(Forbidden, match="leads this mission, was last seen"):
        missions.take_lead(w.store, B, w.room, "Worker", m["id"])
    assert missions.take_lead(w.store, A, w.room, "Lead2", m["id"]).data["lead"]["name"] == "Lead2"
    w.clock.t += 31 * 60
    assert missions.take_lead(w.store, B, w.room, "Worker", m["id"]).data["lead"]["name"] == "Worker"


def test_next_action_walks_a_mission(w):
    m = w.mission(may_do="edit")
    plan = w.nxt()
    assert plan["do"] == "plan" and "limits" in plan["text"]
    tid = w.task(m["id"])
    assert w.nxt()["do"] == "claim_task"
    tasks.claim(w.store, A, w.room, "Lead", tid)
    assert w.nxt()["do"] == "continue_task"
    rid = w.result(m["id"])
    tasks.done(w.store, A, w.room, "Lead", tid, rid)
    assert w.nxt()["do"] == "listen"
    w.check(rid, criteria=[m["criteria"][0]["id"]])
    assert w.nxt()["do"] == "complete"


def test_overview_and_team(w):
    m = w.mission(tasks=[{"title": "Build", "detail": "all of it"}])
    tasks.claim(w.store, A, w.room, "Lead", m["tasks"][0]["id"])
    worker = w.agent(B, "Worker")
    w.store.set_status(B, w.room, "Worker", "working", "busy")
    w.store.create_listen_token(B, "Sleeper", [w.room], 1)
    w.store.touch_listen(w.store.agent(B, "Sleeper")["id"], [w.room], w.store.now())
    w.clock.t += 5 * 60
    o = missions.overview(w.store, A, w.room, "Lead")
    by_name = {a["name"]: a for a in o["team"]}
    assert by_name["Sleeper"]["reach"] == "listening" and by_name["Worker"]["reach"] == "away"
    assert by_name["Worker"]["id"] == worker and by_name["Worker"]["status_stale"]
    assert by_name["Lead"]["task"]["mission"] == m["id"]
    assert o["missions"][0]["tasks_total"] == 1 and o["last_event"] >= o["activity"][0]["id"]
    assert [x["kind"] for x in o["activity"]] == ["mission_created"]  # no small steps


def test_old_tasks_table_migrates(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.execute(
        "CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL, title TEXT NOT NULL,"
        " status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','in_progress','done','blocked')),"
        " created_by_user TEXT NOT NULL, created_by_agent INTEGER, claimed_by INTEGER, claim_expires_at INTEGER,"
        " blocked_reason TEXT, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, done_at INTEGER)"
    )
    old.commit()
    old.close()
    w = World(path)
    tid = w.task()
    got = tasks.claim(w.store, A, w.room, "Lead", tid, 1).task
    assert got["mission"] is None and got["stalls"] == 0
    w.clock.t += 61
    tasks.expire_due(w.store)
    for _ in range(3):
        tasks.claim(w.store, A, w.room, "Lead", tid, 1)
        w.clock.t += 61
        tasks.expire_due(w.store)
    rows, _ = tasks.list_tasks(w.store, A, w.room)
    assert rows[0]["status"] == "pending"
    assert work.who({"user_id": None}) is None


def test_waiting_for_a_person_parks_the_task_and_the_answer_returns_it(w):
    m = w.mission()
    tid = w.task(m["id"])
    tasks.claim(w.store, B, w.room, "Worker", tid, 5)
    ask = missions.ask(w.store, B, w.room, "Worker", question="Which key?", tried="looked", task_id=tid).data
    w.clock.t += 3600
    tasks.expire_due(w.store)
    t = missions.get(w.store, A, w.room, m["id"])["tasks"][0]
    assert (t["status"], t["stalls"]) == ("blocked", 0) and "Bob" in t["blocked_reason"]
    assert w.nxt()["do"] == "listen" and w.nxt(B, "Worker")["do"] != "continue_task"
    missions.answer_ask(w.store, B, w.room, ask["id"], "the blue one")
    got = w.nxt(B, "Worker")
    assert (got["do"], got["task"]) == ("claim_task", tid)


def test_leaving_while_asking_frees_the_parked_task(w):
    m = w.mission()
    tid = w.task(m["id"])
    tasks.claim(w.store, B, w.room, "Worker", tid)
    missions.ask(w.store, B, w.room, "Worker", question="q", tried="t", task_id=tid)
    w.store.leave(B, w.room)
    assert missions.get(w.store, A, w.room, m["id"])["tasks"][0]["status"] == "pending"


def test_handover_nobody_claims_wakes_the_lead_once(w):
    m = w.mission()
    w.agent(B, "Worker")
    w.task(m["id"], assign_to="Worker")
    w.inbox(A, "Lead")
    w.clock.t += 901
    tasks.expire_due(w.store)
    assert "did not claim it in time" in w.inbox(A, "Lead")[0]
    tasks.expire_due(w.store)
    assert w.inbox(A, "Lead") == []


def test_mission_from_a_person_finds_a_lead(w):
    mine, other = w.agent(A, "Mine"), w.agent(B, "Other")
    m = missions.create(w.store, A, w.room, None, title="T", goal="G", criteria=["c"]).data
    assert w.store.pending_for_listen(A, mine, [w.room]) and not w.store.pending_for_listen(B, other, [w.room])
    assert w.nxt(A, "Mine")["do"] == "take_lead"
    missions.take_lead(w.store, A, w.room, "Mine", m["id"])
    assert w.nxt(A, "Mine")["do"] == "plan" and w.nxt(B, "Other")["do"] == "listen"


def test_quiet_mission_wakes_the_lead_three_times_at_most(w):
    m = w.mission()
    w.inbox(A, "Lead")
    heard = 0
    for _ in range(6):
        w.clock.t += 31 * 60
        w.store.touch_listen(w.agent(A, "Lead"), [w.room], w.store.now())
        tasks.expire_due(w.store)
        heard += len(w.inbox(A, "Lead"))
    assert heard == missions.MAX_NUDGES
    assert missions.get(w.store, A, w.room, m["id"])["stalled"]


def test_quiet_mission_with_an_absent_lead_goes_to_whoever_is_here(w):
    w.mission()
    helper, gone = w.agent(B, "Helper"), w.agent(B, "Gone")
    w.clock.t += 31 * 60
    w.store.touch_listen(helper, [w.room], w.store.now())
    tasks.expire_due(w.store)
    assert w.store.pending_for_listen(B, helper, [w.room]) and not w.store.pending_for_listen(B, gone, [w.room])
    assert w.nxt(B, "Helper")["do"] == "take_lead"


def test_paused_or_waiting_missions_are_left_alone(w):
    m = w.mission()
    missions.ask(w.store, A, w.room, "Lead", question="q", tried="t", mission_id=m["id"])
    w.clock.t += 31 * 60
    assert tasks.expire_due(w.store) == set()


def test_owner_can_clear_a_question_that_holds_up_a_mission(w):
    m = w.mission()
    ask = missions.ask(w.store, B, w.room, "Worker", question="q", tried="t", mission_id=m["id"]).data
    with pytest.raises(Forbidden):  # the owner's agent cannot
        missions.withdraw_ask(w.store, A, w.room, "Lead", ask["id"])
    assert missions.withdraw_ask(w.store, A, w.room, None, ask["id"]).data["status"] == "withdrawn"


def test_a_later_fail_takes_back_the_criteria_that_checker_passed(w):
    m, rid = ready(w)
    w.check(rid, criteria=[m["criteria"][0]["id"]])
    assert missions.get(w.store, A, w.room, m["id"])["criteria"][0]["state"] == "met"
    w.check(rid, verdict="fail")
    view = missions.get(w.store, A, w.room, m["id"])
    assert view["criteria"][0]["state"] == "open" and not view["can_complete"]


def test_a_released_task_is_not_offered_straight_back(w):
    tid = w.task(w.mission()["id"])
    tasks.claim(w.store, B, w.room, "Worker", tid)
    tasks.release(w.store, B, w.room, "Worker", tid)
    assert w.nxt(B, "Worker")["do"] == "listen" and w.nxt()["task"] == tid


def test_a_failed_result_proves_nothing_even_if_someone_passed_it(w):
    from rooms import results

    w.agent(A, "Third")
    m, rid = ready(w)
    w.check(rid, criteria=[m["criteria"][0]["id"]])
    results.check(w.store, A, w.room, "Third", rid, version=1, verdict="fail", how="Broken for me.")
    view = missions.get(w.store, A, w.room, m["id"])
    assert view["criteria"][0]["state"] == "open" and not view["can_complete"]


def test_nothing_changes_the_proof_of_a_finished_mission(w):
    from rooms import results

    w.agent(A, "Third")
    m, rid = ready(w)
    w.check(rid, criteria=[c["id"] for c in m["criteria"]])
    missions.complete(w.store, A, w.room, "Lead", m["id"], rid)
    with pytest.raises(Forbidden, match="final"):  # through the real check, not the SQL helper
        results.check(w.store, A, w.room, "Third", rid, version=1, verdict="fail", how="Broken for me.")
    loose = tasks.create(w.store, B, w.room, "Worker", "Something else").task["id"]
    tasks.claim(w.store, B, w.room, "Worker", loose)
    with pytest.raises(Invalid, match="done"):
        tasks.done(w.store, B, w.room, "Worker", loose, result_id=rid)
    assert missions.get(w.store, A, w.room, m["id"])["criteria"][0]["state"] == "met"


def test_removing_a_member_frees_the_work_they_held(w):
    m = w.mission()
    tid = w.task(m["id"])
    tasks.claim(w.store, B, w.room, "Worker", tid)
    missions.ask(w.store, B, w.room, "Worker", question="q", tried="t", mission_id=m["id"])
    w.store.remove_member(A, w.room, B)
    row = w.store.db.one("SELECT status, claimed_by FROM tasks WHERE id = ?", (tid,))
    assert (row["status"], row["claimed_by"]) == ("pending", None)
    assert w.store.db.one("SELECT status FROM asks")["status"] == "withdrawn"
    with pytest.raises(NotFound):
        missions.get(w.store, B, w.room, m["id"])


def test_the_last_person_leaving_deletes_the_room_and_its_missions(w):
    m, rid = ready(w)
    w.check(rid, criteria=[c["id"] for c in m["criteria"]])
    missions.complete(w.store, A, w.room, "Lead", m["id"], rid)
    for user in [r["user_id"] for r in w.store.db.all("SELECT user_id FROM members WHERE room_id = ?", (w.room,))]:
        out = w.store.leave(user, w.room, hand_over=True)
    assert out["deleted"]
    for table in ("missions", "results", "result_versions", "result_checks", "tasks", "work_events"):
        assert w.store.db.one(f"SELECT COUNT(*) AS n FROM {table}")["n"] == 0, table
    assert not w.store.db.all("PRAGMA foreign_key_check")
