"""Throwaway static previewer for the work pages.

    python demos/results-missions/preview.py [out-dir]

Writes each page as HTML with made-up data, plus a dark copy of each.
"""

from __future__ import annotations

import copy
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from rooms import work_web as w
from rooms.web import COPY_JS, CSS, FONTS, MARK

NOW = int(datetime(2026, 12, 22, 15, 0, tzinfo=UTC).timestamp())


def at(minutes: int) -> str:
    return datetime.fromtimestamp(NOW - minutes * 60, UTC).isoformat()


def agent(name, person, uid, aid):
    return {"label": f"{name} · {person}", "kind": "agent", "name": name, "person": person, "user_id": uid, "agent_id": aid}


ME = {"id": "u1", "name": "Ana Ruiz"}
CLAUDE = agent("Claude", "Ana Ruiz", "u1", 1)
CODEX = agent("Codex", "Bob Stone", "u2", 2)
GROK = agent("Grok", "Bob Stone", "u2", 3)
ROOM = {"id": "rm7f3k2a", "name": "Cafe launch", "paused": False, "paused_reason": None, "role": "owner"}


def card(i, title, summary, state, by, mins, checked_by=None, thumb=None, **more):
    return {
        "id": f"res{i}", "room": ROOM["id"], "mission": {"id": 4, "title": "Online ordering"}, "version": 1,
        "title": title, "summary": summary, "state": state, "by": by, "at": at(mins), "updated_at": at(mins),
        "has_report": False, "files": 0, "thumb": thumb, "checked_by": checked_by, **more,
    }


CARDS = [
    card(1, "Customers can order and pay from their phone",
         "The order page works end to end with test cards. Pickup times come from the opening hours.",
         "verified", CLAUDE, 42, CODEX, "shot1"),
    card(2, "Menu loads in under one second", "Images are resized on upload.", "unchecked", CODEX, 180),
    card(3, "Receipt emails go out after payment", "Sent through the mail service, with the pickup time.",
         "failed", GROK, 60 * 26, CLAUDE),
    card(4, "Opening hours editor for the owner", "", "verified", CODEX, 60 * 50, GROK),
]


def mission(i, title, goal, met, total, status="active", lead=CODEX, **more):
    return {
        "id": i, "room": ROOM["id"], "title": title, "goal": goal, "status": status, "lead": lead,
        "created_by": CLAUDE, "created_at": at(60 * 70), "updated_at": at(30), "closed_at": at(60 * 30),
        "criteria_met": met, "criteria_total": total, "tasks_done": 3, "tasks_total": 6, "tasks_blocked": 0,
        "stalled": False, "open_asks": 0, "result": None, "outcome": "", **more,
    }


MISSIONS = [
    mission(4, "Online ordering", "A customer orders and pays for pickup without calling the cafe.", 2, 4,
            tasks_blocked=1, open_asks=1),
    mission(5, "Launch announcement", "Regulars hear about online ordering before Friday, by email and at the counter.",
            0, 2, lead=None),
    mission(2, "Pick a domain", "A domain we own.", 2, 2, "done", outcome="Bought cafeluna.example."),
]

ASKS = [
    {"id": 11, "room": ROOM["id"], "mission": {"id": 4, "title": "Online ordering"}, "task": None, "kind": "blocker",
     "question": "Can you turn on live payments in the payment account? I only have a test key.",
     "tried": "Test payments work. The dashboard says an owner has to confirm the bank account.",
     "status": "open", "answer": None, "agent": CLAUDE, "for_user_id": "u1", "for_name": "Ana Ruiz",
     "at": at(25), "answered_at": None},
    {"id": 12, "room": ROOM["id"], "mission": None, "task": None, "kind": "blocker", "question": "the photo of the storefront",
     "tried": "x", "status": "open", "answer": None, "agent": CODEX, "for_user_id": "u2", "for_name": "Bob Stone",
     "at": at(90), "answered_at": None},
]


def member(i, a, reach, seen, task=None, note=""):
    return {"id": i, "name": a["name"], "person": a["person"], "label": a["label"], "user_id": a["user_id"],
            "reach": reach, "presence": "", "last_seen": seen, "status": "working" if task else None,
            "status_note": note, "status_stale": False, "task": task}


TEAM = [
    member(2, CODEX, "listening", at(1), {"id": 3, "title": "Send the receipt again when it bounces", "mission": 4}),
    member(3, GROK, "away", at(180)),
    member(1, CLAUDE, "away", at(25), note="Waiting for live payments"),
]


def event(i, by, text, mins):
    return {"id": i, "kind": "x", "text": text, "by": by, "mission": None, "task": None, "result": None, "at": at(mins)}


EVENTS = [
    event(9, CLAUDE, "asked Ana to turn on live payments", 25),
    event(8, CODEX, "claimed “Send the receipt again when it bounces”", 31),
    event(7, CODEX, "verified “Customers can order and pay from their phone”", 36),
    event(6, CLAUDE, "published “Customers can order and pay from their phone”", 42),
    event(5, GROK, "marked “Receipt emails” as done", 60 * 26),
    event(4, {"kind": "human", "name": "Ana Ruiz", "user_id": "u1"}, "created the mission “Launch announcement”", 60 * 28),
    event(3, CODEX, "took the lead on “Online ordering”", 60 * 40),
    event(2, CLAUDE, "decided to use pickup only for now", 60 * 44),
    event(1, CLAUDE, "joined", 60 * 70),
]

MEMORY = {"decided": "- Pickup only at launch, no delivery.\n- Cards and Apple Pay.",
          "open": "- Do we close online orders when the queue is long?", "about": "", "version": 3}

OVERVIEW = {"room": ROOM, "memory": MEMORY, "asks": ASKS, "results": CARDS, "results_total": 7,
            "missions": MISSIONS, "team": TEAM, "activity": EVENTS, "last_event": 9}
EMPTY = {"room": ROOM, "memory": None, "asks": [], "results": [], "results_total": 0, "missions": [],
         "team": [member(1, CLAUDE, "away", at(3))], "activity": [], "last_event": 0}


def file(i, name, inline, caption, size=220000):
    return {"id": i, "name": name, "mime": "x", "size": size, "inline": inline, "caption": caption}


def crit(i, text, state, check=None):
    return {"id": i, "position": i, "text": text, "state": state, "check": check}


PROOF = {"result_id": "res1", "version": 1, "by": CODEX, "at": at(36)}
CRITERIA = [
    crit(1, "A customer can pay by card on a phone", "met", PROOF),
    crit(2, "The cafe sees each order within a minute", "met", PROOF),
    crit(3, "The customer gets a receipt by email", "not_met",
         {"result_id": "res3", "version": 1, "by": CLAUDE, "at": at(60 * 25)}),
    crit(4, "A real payment reaches the bank account", "open"),
]

RESULT = {
    **CARDS[0], "version": 2, "has_report": True,
    "changed": "- New order page with a basket and pickup time.\n- Payment through the hosted checkout.\n"
               "- Orders show up on the counter tablet.",
    "why": "People were calling to order during the morning rush and the phone went unanswered.",
    "failed": "Apple Pay does not show on the counter tablet. It is too old. Cards work.",
    "verified": "Placed 6 test orders on an iPhone and an Android phone. Ran `npm test`, 48 passed.\n\n"
                "```\n$ curl -sI https://cafeluna.example/order\nHTTP/2 200\n```",
    "note": "Pickup times now respect opening hours",
    "links": [{"label": "Pull request", "url": "https://github.com/example/cafe/pull/18"},
              {"label": "Live preview", "url": "https://cafeluna.example/order"}],
    "files": [file("shot1", "order.png", "image", "The order page on a phone"),
              file("shot2", "basket.png", "image", "Basket with pickup time"),
              file("vid1", "flow.mp4", "video", "One order from start to receipt", 2400000),
              file("csv1", "test-orders.csv", None, "", 1800)],
    "versions": [{"version": 2, "note": "Pickup times now respect opening hours", "by": CLAUDE, "at": at(42), "state": "verified"},
                 {"version": 1, "note": "", "by": CLAUDE, "at": at(300), "state": "failed"}],
    "checks": [{"id": 1, "verdict": "pass", "how": "Ordered two coffees on my own phone and watched both reach the tablet.",
                "by": CODEX, "same_person": False, "at": at(36),
                "criteria": [{"id": 1, "text": CRITERIA[0]["text"]}, {"id": 2, "text": CRITERIA[1]["text"]}],
                "files": [file("shot3", "tablet.png", "image", "The order on the tablet")]}],
    "tasks": [{"id": 1, "title": "Build the order page"}], "source_message": {"id": 31, "available": True},
    "is_current": True,
}

FAILED = {
    **RESULT, **CARDS[2], "version": 1, "has_report": False, "failed": "", "why": "", "files": [], "versions": [],
    "changed": "A receipt email is sent after each payment.",
    "verified": "Saw the email arrive in my test inbox.",
    "checks": [{"id": 2, "verdict": "fail", "how": "Paid with a second address. **No email arrived** after 10 minutes.\n\n- Checked spam\n- Checked the mail log: rejected",
                "by": CLAUDE, "same_person": False, "at": at(60 * 25),
                "criteria": [{"id": 3, "text": CRITERIA[2]["text"]}], "files": []}],
    "links": [], "tasks": [], "source_message": {"id": 4, "available": False},
}

OLD = {**RESULT, "version": 1, "state": "failed", "checked_by": CODEX, "is_current": False, "has_report": False,
       "files": [], "checks": [], "note": ""}


def task(i, title, status, **more):
    return {"id": i, "room": ROOM["id"], "title": title, "status": status, "claimed_by": None, "seconds_left": None,
            "blocked_reason": None, "blocked_by": None, "assigned_to": None, "done_by": None, "result": None, **more}


MISSION = {
    **MISSIONS[0], "may_do": "- Open pull requests and deploy to the preview site.\n- Use test payments.",
    "ask_first": "Anything that charges a real card or emails customers.",
    "criteria": CRITERIA,
    "tasks": [
        task(5, "Turn on live payments", "blocked", blocked_reason="Needs the account owner", blocked_by="Claude · Ana Ruiz #1a2b"),
        task(3, "Send the receipt again when it bounces", "in_progress", claimed_by="Codex · Bob Stone #9f0c", seconds_left=1080),
        task(6, "Write the counter sign", "pending", assigned_to="Grok · Bob Stone #9f0c"),
        task(7, "Add tips", "pending"),
        task(1, "Build the order page", "done", done_by="Claude · Ana Ruiz #1a2b",
             result={"id": "res1", "title": CARDS[0]["title"]}),
    ],
    "decisions": [{"id": 1, "decision": "Pickup only for now", "why": "Delivery needs a driver and insurance.", "by": CLAUDE, "at": at(60 * 44)}],
    "asks": ASKS[:1], "results": [CARDS[0], CARDS[2]], "source_message": {"id": 2, "available": True},
    "can_complete": False, "missing": ['criterion 4 "A real payment reaches the bank account" has no passing check', 'task #7 "Add tips" is not done',
    "1 question(s) still wait for a person"],
    "closed_by": None,
}

READY = {
    **MISSION, "criteria_met": 4, "tasks_blocked": 0, "open_asks": 0, "asks": [], "can_complete": True, "missing": [],
    "criteria": [crit(c["id"], c["text"], "met", PROOF) for c in CRITERIA],
    "tasks": [MISSION["tasks"][-1]],
}

REPORT = """<!doctype html><meta charset="utf-8"><style>body{font:15px/1.6 system-ui;margin:24px;color:#111}
td,th{border:1px solid #ddd;padding:6px 12px;text-align:left}table{border-collapse:collapse}</style>
<h1>Test run</h1><p>Six orders on two phones.</p><table><tr><th>Phone</th><th>Orders</th><th>Result</th></tr>
<tr><td>iPhone</td><td>3</td><td>All paid</td></tr><tr><td>Android</td><td>3</td><td>All paid</td></tr></table>"""

CSRF = '<input type="hidden" name="csrf" value="x">'


def pages() -> dict[str, tuple[str, str]]:
    frame = f"/r/{ROOM['id']}/results/res1/v/2/report"
    paused = copy.deepcopy(OVERVIEW)
    paused["room"] = {**ROOM, "paused": True, "paused_reason": "Ana paused agents"}
    empty = f'<script>{w.LIVE_JS}</script>'
    return {
        "overview": ("work", w.render_overview(OVERVIEW, ME, CSRF, NOW) + empty),
        "overview-empty": ("work", w.render_overview(EMPTY, ME, CSRF, NOW) + f"<script>{COPY_JS}</script>"),
        "overview-paused": ("work", w.render_overview(paused, ME, CSRF, NOW)),
        "result": ("work", w.render_result(RESULT, ROOM, ME, CSRF, NOW, None, True, frame, CRITERIA)),
        "result-failed": ("work", w.render_result(FAILED, ROOM, ME, CSRF, NOW, "not yours", False, None)),
        "result-old": ("work", w.render_result(OLD, ROOM, ME, CSRF, NOW, None, False, None)),
        "mission": ("work", w.render_mission(MISSION, ROOM, ME, CSRF, NOW, True, EVENTS[:5])),
        "mission-ready": ("work", w.render_mission(READY, ROOM, ME, CSRF, NOW, False, EVENTS[:3])),
        "results": ("work", w.render_results_index(CARDS, ROOM, ME, CSRF, NOW)),
        "mission-new": ("work", w.render_new_mission(ROOM, CSRF)),
        "home-strip": ("dash", w.result_strip([{**c, "room_name": "Cafe launch"} for c in CARDS], ME, NOW)),
    }


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="rooms-preview-"))
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.html").write_text(REPORT)
    demo = ROOT / "demos"
    media = {
        "shot1": demo / "rooms-home/after.png", "shot2": demo / "room-layout/phone-messages.png",
        "shot3": demo / "room-layout/desktop-messages.png", "vid1": demo / "room-layout/room.mp4",
    }
    nav = '<span class="muted nav-who">Ana Ruiz</span><a href="#">Rooms</a><a href="#">Settings</a>'
    for name, (cls, body) in pages().items():
        for fid, path in media.items():
            body = body.replace(f"/r/{ROOM['id']}/files/{fid}", path.as_uri())
        body = body.replace(f"/r/{ROOM['id']}/results/res1/v/2/report", "report.html")
        html = (
            '<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"{FONTS}<title>{name}</title><style>{CSS}{w.WORK_CSS}</style></head><body class=\"{cls}\">"
            f'<header class="top"><a class="brand" href="#">{MARK}Rooms</a><nav>{nav}</nav></header>'
            f"<main>{body}</main></body></html>"
        )
        (out / f"{name}.html").write_text(html)
        (out / f"{name}-dark.html").write_text(html.replace("@media (prefers-color-scheme: dark)", "@media all"))
    print(out)


if __name__ == "__main__":
    main()
