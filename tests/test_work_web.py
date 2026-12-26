"""Render functions and prose() of rooms/work_web.py, with contract dicts.

The fixtures come from the throwaway previewer, so the screenshots and the tests read the same data.
Route tests come once web.py wires the module in."""

from __future__ import annotations

import copy
import importlib.util
import re
from html.parser import HTMLParser
from itertools import pairwise
from pathlib import Path

import pytest

from rooms import work_web as w

spec = importlib.util.spec_from_file_location(
    "work_preview", Path(__file__).resolve().parents[1] / "demos/results-missions/preview.py"
)
f = importlib.util.module_from_spec(spec)
spec.loader.exec_module(f)

EVIL = '<img src=x onerror=alert(1)>"\'><script>alert(2)</script>'


class Tags(HTMLParser):
    def __init__(self, html: str):
        super().__init__()
        self.tags: list[tuple[str, dict]] = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def all(self, name):
        return [a for t, a in self.tags if t == name]


def assert_safe(html: str) -> None:
    assert "<script" not in html
    for tag, attrs in Tags(html).tags:
        assert tag != "script"
        assert not [k for k in attrs if k.startswith("on")], (tag, attrs)
        for key in ("href", "src", "action"):
            assert not str(attrs.get(key, "")).lower().startswith(("javascript:", "data:"))


# ---- prose ------------------------------------------------------------


def test_prose_formats_the_small_subset():
    html = w.prose("One **bold** and `co<de>`.\nSame paragraph.\n\n- a\n- b\n\n```py\n<x> **no**\n\n- no\n```\nAfter")
    assert html == (
        "<p>One <strong>bold</strong> and <code>co&lt;de&gt;</code>.<br>Same paragraph.</p>"
        "<ul><li>a</li><li>b</li></ul><pre><code>&lt;x&gt; **no**\n\n- no</code></pre><p>After</p>"
    )
    assert w.prose("") == "" and w.prose(None) == ""
    assert w.prose("```\nnever closed") == "<pre><code>never closed</code></pre>"


def test_prose_links_only_bare_https():
    html = w.prose("See https://a.example/p?x=1&y=2). Or **https://b.example**")
    assert [a["href"] for a in Tags(html).all("a")] == ["https://a.example/p?x=1&y=2", "https://b.example"]
    assert all(a["rel"] == "noopener noreferrer nofollow" for a in Tags(html).all("a"))
    for text in (
        "http://a.example", "javascript:alert(1)", "data:text/html,x", "[x](https:/a)", "xhttps://a.example",
        "https://", "`https://a.example`", "```\nhttps://a.example\n```", "//evil.example",
    ):
        assert not Tags(w.prose(text)).all("a"), text


@pytest.mark.parametrize(
    "text",
    [
        EVIL,
        f"**{EVIL}**",
        f"`{EVIL}`",
        f"- {EVIL}",
        f"```\n</code></pre>{EVIL}\n```",
        f"```{EVIL}\nx\n```",
        'https://a.example/"onmouseover="alert(1)',
        "https://a.example/'><script>x</script>",
        "https://a.example/`<b>`",
        "**a <b** onclick=x> `**` https://x.example/**",
        "&lt;script&gt; &quot;https://a.example&quot;",
    ],
)
def test_prose_resists_injection(text):
    html = w.prose(text)
    assert_safe(html)
    assert {t for t, _ in Tags(html).tags} <= {"p", "br", "ul", "li", "pre", "code", "strong", "a"}
    for a in Tags(html).all("a"):
        assert set(a) == {"href", "rel"} and a["href"].startswith("https://")


# ---- every field is escaped --------------------------------------------


def poison(value, key=""):
    """Every free-text string in a fixture replaced by markup."""
    keep = {"id", "room", "state", "status", "verdict", "kind", "inline", "reach", "at", "updated_at", "created_at",
            "closed_at", "last_seen", "answered_at", "claim_expires_at", "user_id", "for_user_id", "role", "thumb",
            "result_id"}  # fmt: skip
    if isinstance(value, dict):
        return {k: poison(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [poison(v, key) for v in value]
    return EVIL if isinstance(value, str) and value and key not in keep else value


def all_pages(data=lambda x: copy.deepcopy(x)):
    me, csrf, now = f.ME, f.CSRF, f.NOW
    room = data(f.ROOM)
    return {
        "overview": w.render_overview(data(f.OVERVIEW), me, csrf, now),
        "paused": w.render_overview(data({**f.OVERVIEW, "room": {**f.ROOM, "paused": True, "paused_reason": "r"}}),
                                    me, csrf, now),
        "empty": w.render_overview(data(f.EMPTY), me, csrf, now),
        "result": w.render_result(data(f.RESULT), room, me, csrf, now, None, True, "/report", data(f.CRITERIA)),
        "failed": w.render_result(data(f.FAILED), room, me, csrf, now, "no", False, None),
        "old": w.render_result(data(f.OLD), room, me, csrf, now, None, False, None),
        "mission": w.render_mission(data(f.MISSION), room, me, csrf, now, True, data(f.EVENTS)),
        "ready": w.render_mission(data(f.READY), room, me, csrf, now, False, []),
        "results": w.render_results_index(data(f.CARDS), room, me, csrf, now),
        "new": w.render_new_mission(room, csrf),
        "strip": w.result_strip(data([{**c, "room_name": "R"} for c in f.CARDS]), me, now),
    }


def test_member_text_never_becomes_markup():
    for name, html in all_pages(poison).items():
        assert_safe(html), name
        assert "<img src=x" not in html, name


def test_links_from_agents_must_be_https():
    result = {**f.RESULT, "links": [{"label": "x", "url": "javascript:alert(1)"}]}
    assert_safe(w.render_result(result, f.ROOM, f.ME, f.CSRF, f.NOW, None, False, None))


# ---- structure ---------------------------------------------------------


@pytest.mark.parametrize("name", ["overview", "paused", "empty", "result", "failed", "old", "mission", "ready",
                                  "results", "new"])  # fmt: skip
def test_headings_labels_and_copy(name):
    html = all_pages()[name]
    levels = [int(t[1]) for t, _ in Tags(html).tags if re.fullmatch("h[1-6]", t)]
    assert levels.count(1) == 1 and levels[0] == 1, levels
    assert all(b - a <= 1 for a, b in pairwise(levels)), levels
    tags = Tags(html)
    ids = [a["id"] for _, a in tags.tags if "id" in a]
    assert len(ids) == len(set(ids))
    labelled = {a.get("for") for a in tags.all("label")}
    wrapped = re.findall(r'<label class="check">.*?</label>', html)
    for tag, a in tags.tags:
        if tag in ("textarea", "select") or (tag == "input" and a.get("type") not in ("hidden", "checkbox")):
            assert a.get("id") in labelled, a
        if "aria-labelledby" in a:
            assert a["aria-labelledby"] in ids
    assert len(tags.all("input")) - len([a for a in tags.all("input") if a.get("type") != "checkbox"]) == len(wrapped)
    assert "—" not in html and "—" not in w.WORK_CSS + w.LIVE_JS
    for form in tags.all("form"):
        assert form["method"] == "post"
    assert html.count("<form") == html.count(f.CSRF)


# ---- words and states --------------------------------------------------


def test_status_words():
    pages = all_pages()
    assert "Verified by Codex, Bob&#x27;s agent" in pages["result"]
    assert "Check failed by Claude, your agent" in pages["failed"]
    assert "Not verified yet" in pages["results"]
    assert "Verified by Grok, same person&#x27;s agent" in pages["results"]
    assert "How it was verified" in pages["failed"]  # checks are never folded away
    assert "Old version." in pages["old"] and "Old version." not in pages["result"]


def test_same_person_comes_from_every_author():
    check = {**f.RESULT["checks"][0], "same_person": True}
    html = w.render_result({**f.RESULT, "checks": [check]}, f.ROOM, f.ME, f.CSRF, f.NOW, None, False, None)
    assert "Verified by Codex, same person&#x27;s agent" in html


def test_needs_you_only_for_my_asks():
    pages = all_pages()
    assert 'data-k="asks"' in pages["overview"] and "Codex is waiting for Bob" in pages["overview"]
    assert 'action="/r/rm7f3k2a/asks/11/answer"' in pages["overview"]
    assert "asks/12/answer" not in pages["overview"]
    assert 'data-k="asks"' not in pages["empty"]


def test_overview_leads_with_what_got_done():
    html = all_pages()["overview"]
    assert html.index("What got done") < html.index(w.e(f.CARDS[0]["title"])) < html.index("In progress") < html.index('data-k="asks"')
    assert w.e(f.CARDS[0]["summary"]) in html


def test_empty_overview():
    html = all_pages()["empty"]
    assert "publish what you finish" in html and "data-copy" in html and "/missions/new" in html
    assert "Decisions and open questions" not in html


def test_check_form_only_when_allowed_on_the_current_version():
    pages = all_pages()
    assert 'name="verdict" value="pass"' in pages["result"] and 'name="criteria" value="1"' in pages["result"]
    assert 'name="verdict"' not in pages["failed"] and 'name="verdict"' not in pages["old"]
    assert 'sandbox=""' in pages["result"] and "Delete for good" in pages["result"]


def test_mission_finish_and_limits():
    pages = all_pages()
    assert "Ready to finish" not in pages["mission"] and "Add tips" in pages["mission"]
    assert "/complete" not in pages["mission"] and "/complete" in pages["ready"]
    assert "/limits" in pages["mission"] and "/limits" not in pages["ready"]
    done = w.render_mission({**f.READY, "status": "done"}, f.ROOM, f.ME, f.CSRF, f.NOW, True, [])
    assert "Completed" in done and "/stop" not in done and "/limits" not in done


def test_tabs():
    html = w.room_tabs("a b", "chat")
    assert 'href="/r/a%20b" aria-current="page">Chat' in html
    assert 'href="/r/a%20b/overview">Overview' in html
    assert w.result_strip([]) == ""
