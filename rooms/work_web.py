"""The people side of results and missions: the room Overview, result and mission pages.

The render functions take the plain dicts of docs/results-missions.md and return the inside of
<main>. Everything from a member or an agent goes through `e` or `prose`. `csrf` is the ready
hidden input, `now` is unix seconds, `me` is the signed-in user ({"id", "name"}).
This module must not import web.py at load time: web.py imports it.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from html import escape
from typing import Any
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .notify import TooManyWaits
from .store import ROOM_NOT_FOUND, NotFound, RoomsError

POLL_HOLD = 20.0

WORK_CSS = """
:root{--w-ok:#17713f;--w-warn:#fff3bf}
@media (prefers-color-scheme: dark){:root{--w-ok:#63d394;--w-warn:#3a3115}}
body.work .top,body.work main{max-width:880px}
body.work main{overflow-wrap:anywhere;padding-bottom:80px}
.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);
white-space:nowrap;border:0}
.w-tabs{display:flex;gap:24px;margin:8px 0 0;border-bottom:1.5px solid var(--ink)}
.w-tabs a{display:inline-flex;align-items:center;min-height:44px;padding:0 2px;font-weight:600;font-size:.95rem;
color:var(--muted);text-decoration:none;border-bottom:3px solid transparent;margin-bottom:-1.5px}
.w-tabs a:hover{color:var(--ink)}
.w-tabs a[aria-current]{color:var(--ink);border-bottom-color:var(--pkd)}
body.room .w-tabs{margin:0;border-bottom-color:var(--line)}
.w-room{margin:18px 0 0;font-size:2.1rem;font-weight:800;letter-spacing:-.035em;line-height:1.08}
.w-crumb{margin:14px 0 0;font-weight:700;font-size:1.05rem}
.w-crumb a{display:inline-flex;align-items:center;min-height:32px;text-decoration:none}
.w-crumb a:hover{text-decoration:underline}
.w-title{margin:28px 0 8px;font-size:2rem;font-weight:800;letter-spacing:-.035em;line-height:1.14}
.w-h{margin:0 0 12px;font-size:.74rem;font-weight:800;letter-spacing:.07em;text-transform:uppercase}
.w-h3{margin:20px 0 4px;font-size:.92rem;font-weight:700;letter-spacing:0}
.w-sec{margin-top:40px}
.w-sec-head{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:12px}
.w-sec-head .w-h{margin:0}
.w-more{display:inline-flex;align-items:center;gap:6px;min-height:32px;font-size:.85rem;font-weight:600}
.w-meta{font-size:.84rem;color:var(--muted);margin:4px 0 0}
.w-lead{font-size:1.15rem;line-height:1.55;margin:14px 0 0}
.w-quiet{color:var(--muted);font-size:.9rem;margin:6px 0}
.w-list{list-style:none;margin:0;padding:0}
.w-list>li{border-top:1px solid var(--line);padding:12px 0}
.w-list>li:first-child{border-top:0;padding-top:0}
.w-box{background:var(--paper);border:1.5px solid var(--ink);border-radius:12px;padding:18px 20px}
.w-warn{background:var(--w-warn);border:2px solid var(--yld);border-radius:12px;padding:16px 20px}
.w-grid{display:grid;grid-template-columns:minmax(0,1fr) 250px;gap:0 48px;align-items:start}
.w-grid>*{min-width:0}
.w-side{border-left:1px solid var(--line);padding-left:24px;margin-top:40px;align-self:stretch}
.w-side .w-sec:first-child{margin-top:0}
.w-side .w-sec{margin-top:32px}
.w-read{max-width:720px}
.w-title,.w-hero h3,.w-q{text-wrap:balance}
.w-state{display:inline-flex;align-items:center;gap:6px;font-weight:700;font-size:.84rem;line-height:1.35}
.w-state svg{flex:none}
.w-verified{color:var(--w-ok)}.w-failed{color:var(--danger)}.w-unchecked{color:var(--muted);font-weight:600}
.w-paused{margin-top:16px;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
.w-paused p{margin:0}
.w-waiting{margin:16px 0 0;color:var(--muted);font-size:.9rem}
.w-waiting p{margin:2px 0}
.w-ask+.w-ask{margin-top:12px}
.w-ask .w-q{font-size:1.12rem;font-weight:700;line-height:1.4;margin:6px 0}
.w-ask .w-tried{font-size:.9rem;margin:0 0 14px}
.w-ask label,.w-form label,.w-form legend{color:var(--ink);font-weight:600}
.w-ask textarea{min-height:72px;background:var(--paper);border-color:var(--ink)}
.w-ask button{margin-top:10px}
.w-quick{display:flex;flex-wrap:wrap;gap:10px;margin-bottom:14px}
.w-quick button{margin:0}
.w-hero{position:relative;background:var(--paper);border:1.5px solid var(--ink);border-radius:14px;
box-shadow:4px 4px 0 var(--ink);overflow:hidden}
.w-hero img{display:block;width:100%;height:220px;object-fit:cover;object-position:top;border-bottom:1.5px solid var(--ink)}
.w-hero-text{padding:16px 20px 18px}
.w-hero h3{margin:8px 0 4px;font-size:1.35rem;letter-spacing:-.025em;line-height:1.25}
.w-hero p{margin:4px 0}
.w-hit{text-decoration:none}
.w-hit::after{content:"";position:absolute;inset:0}
.w-hero:hover h3 a,.w-row:hover .w-name{text-decoration:underline;text-underline-offset:4px}
.w-hero:focus-within{outline:2px solid var(--pkd);outline-offset:6px}
.w-rows{margin-top:16px}
.w-rows>li{padding:0}
.w-rows>li:first-child .w-row{padding-top:4px}
.w-row{display:block;padding:12px 0;text-decoration:none;min-height:44px}
.w-row .w-name{display:block;font-weight:700;line-height:1.35}
.w-row .w-sub{display:flex;gap:4px 14px;flex-wrap:wrap;align-items:center;margin-top:4px;font-size:.82rem;color:var(--muted)}
.w-mission{position:relative}
.w-mission h3{margin:0;font-size:1.08rem;letter-spacing:-.015em;line-height:1.35}
.w-mission:hover h3 a{text-decoration:underline;text-underline-offset:4px}
.w-mission .w-goal{color:var(--muted);font-size:.9rem;margin:2px 0 8px;display:-webkit-box;-webkit-line-clamp:1;
-webkit-box-orient:vertical;overflow:hidden}
.w-prog{display:flex;align-items:center;gap:6px 12px;flex-wrap:wrap;font-size:.82rem;color:var(--muted)}
.w-bar{display:flex;gap:3px;width:132px;flex:none}
.w-bar i{flex:1;height:8px;border:1.5px solid var(--ink);border-radius:3px}
.w-bar i.on{background:var(--ink)}
.w-flags{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
.w-flag{font-size:.78rem;font-weight:700;padding:1px 9px;border-radius:99px;background:var(--w-warn);
border:1.5px solid var(--yld)}
.w-sec>details,.w-fold{margin-top:8px}
.w-sec summary,.w-fold summary{min-height:44px;display:list-item;padding:10px 0;font-size:.9rem}
summary:focus-visible,video:focus-visible,iframe:focus-visible{outline:2px solid var(--pkd);outline-offset:2px}
.w-new{margin-top:12px}
.w-empty{margin-top:32px;padding:26px 24px}
.w-empty .hw{font-size:1.6rem;margin:0 0 4px}
.w-empty .codebox{margin:14px 0}
.w-empty .codebox pre.cmd{white-space:pre-wrap;overflow-wrap:break-word}
.w-person{font-size:.8rem;color:var(--muted);font-weight:600;margin:14px 0 2px}
.w-person:first-of-type{margin-top:0}
.w-list>li.w-agent{border:0;display:grid;grid-template-columns:24px minmax(0,1fr);gap:10px;padding:6px 0;font-size:.88rem}
.w-agent strong{display:block;line-height:1.3}
.w-agent span.w-on,.w-agent span.w-doing{display:block;font-size:.8rem;color:var(--muted)}
.w-agent .dot{margin-right:5px;width:7px;height:7px}
.w-agent span.w-doing{color:var(--ink)}
.w-side .w-note{font-size:.78rem;color:var(--muted);margin:10px 0 0}
.w-mem{font-size:.86rem}
.w-mem .w-h3{margin:10px 0 2px;font-size:.82rem}
.w-acts{font-size:.83rem}
.w-acts li,.w-list.w-acts>li:first-child{border:0;padding:5px 0;line-height:1.4}
.w-acts time{color:var(--muted);white-space:nowrap}
.w-prose p{margin:0 0 10px}
.w-prose ul{margin:0 0 10px;padding-left:20px}
.w-prose li{margin:2px 0}
.w-prose pre{white-space:pre;word-break:normal;overflow-x:auto;overflow-wrap:normal}
.w-prose code{background:var(--soft);border-radius:4px;padding:1px 4px}
.w-prose pre code{background:none;padding:0}
.w-prose>*:last-child{margin-bottom:0}
.w-part{margin-top:32px}
.w-part>h2,.w-checks>h2{font-size:1.15rem;margin:0 0 8px}
.w-part.w-bad{border-left:4px solid var(--yld);padding-left:16px}
.w-banner{margin-top:16px}
.w-banner p{margin:0}
.w-checks{margin-top:32px}
.w-check{padding:14px 0;border-top:1px solid var(--line)}
.w-check .w-prose{margin-top:6px}
.w-button summary{display:inline-flex;align-items:center;min-height:44px;padding:0 18px;border:2px solid var(--ink);
border-radius:99px;font-weight:600;list-style:none;background:var(--paper)}
.w-button summary::-webkit-details-marker{display:none}
.w-button summary:hover{background:var(--soft)}
.w-button[open] summary{margin-bottom:14px}
.w-form .w-field{margin-bottom:16px}
.w-form textarea,.w-form input[type=text],.w-form select{border-color:var(--ink)}
.w-form fieldset{border:0;margin:0 0 16px;padding:0;min-width:0}
.w-form legend{padding:0;font-size:.85rem;margin-bottom:4px}
.w-form .check{font-weight:400;min-height:36px;align-items:flex-start;padding:6px 0;margin:0}
.w-form .check input{width:18px;height:18px;flex:none;margin-top:2px}
.w-hint{display:block;font-size:.8rem;color:var(--muted);font-weight:400;margin:0 0 6px}
.w-actions{display:flex;gap:10px;flex-wrap:wrap}
button.w-ghost{background:var(--paper);color:var(--ink)}
.w-gallery{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(260px,100%),1fr));gap:16px;margin:12px 0 0}
.w-gallery figure{margin:0;min-width:0}
.w-gallery figure:has(video){grid-column:1/-1}
.w-gallery img,.w-gallery video{display:block;width:100%;aspect-ratio:16/10;object-fit:contain;background:var(--soft);
border:1.5px solid var(--ink);border-radius:8px}
.w-gallery figcaption{font-size:.84rem;color:var(--muted);margin-top:6px}
.w-dl{display:flex;justify-content:space-between;align-items:center;gap:12px;min-height:44px;text-decoration:none}
.w-dl b{font-weight:600;text-decoration:underline;text-underline-offset:4px;min-width:0}
.w-dl span{color:var(--muted);font-size:.82rem;white-space:nowrap}
.w-frame{display:block;width:100%;height:70vh;border:1.5px solid var(--ink);border-radius:8px;background:#fff}
.w-details{margin-top:48px;border-top:1.5px solid var(--ink);padding-top:8px;font-size:.9rem}
.w-details .w-h3{margin-top:16px}
.w-details a:not(.w-row){display:inline-block;padding:4px 0}
.w-danger{margin-top:48px}
.w-danger summary{color:var(--danger);font-weight:600;min-height:44px;padding:10px 0;font-size:.9rem}
.w-danger form{max-width:460px}
button.w-red{background:var(--danger);border-color:var(--danger);color:var(--on-ink)}
.w-crit>li{display:grid;grid-template-columns:20px minmax(0,1fr);gap:12px}
.w-crit .w-state{font-size:.8rem}
.w-crit svg{margin-top:3px}
.w-fresh{position:fixed;left:50%;bottom:16px;transform:translateX(-50%);z-index:30;box-shadow:3px 3px 0 var(--pkd)}
@media (max-width:760px){
.w-grid{grid-template-columns:minmax(0,1fr)}
.w-side{border-left:0;padding-left:0;border-top:1.5px solid var(--ink);padding-top:28px;margin-top:48px}}
@media (max-width:640px){
.w-room{font-size:1.7rem;margin-top:8px}
.w-title{font-size:1.6rem;margin-top:22px}
.w-sec{margin-top:32px}
.w-hero img{height:168px}
.w-hero-text,.w-box,.w-warn{padding-left:16px;padding-right:16px}
.w-crumb a,.w-more,.w-details a:not(.w-row){min-height:44px}
.w-more,.w-details a:not(.w-row){display:inline-flex;align-items:center}
.w-form .check{min-height:44px}}
@media (prefers-reduced-motion: reduce){.w-tabs a,.w-fresh{transition:none}}
"""

# Keeps the Overview current. It only ever moves server-rendered nodes, never builds HTML.
LIVE_JS = """
(function () {
  var root = document.getElementById('w-root');
  if (!root || !window.fetch || !window.DOMParser) return;
  var url = root.getAttribute('data-poll'), last = root.getAttribute('data-last'), wait = 1000;
  var live = document.createElement('p');
  live.className = 'sr-only';
  live.setAttribute('aria-live', 'polite');
  document.body.appendChild(live);
  function busy() {
    var main = document.querySelector('main'), a = document.activeElement;
    if (a && main.contains(a) && /^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName)) return true;
    return Array.prototype.some.call(main.querySelectorAll('textarea,input:not([type=hidden])'), function (f) {
      return f.type === 'checkbox' || f.type === 'radio' ? f.checked !== f.defaultChecked : f.value !== f.defaultValue;
    });
  }
  function offer() {
    if (document.querySelector('.w-fresh')) return;
    var b = document.createElement('button');
    b.type = 'button';
    b.className = 'w-fresh';
    b.textContent = 'New activity. Refresh';
    b.addEventListener('click', function () { location.reload(); });
    document.body.appendChild(b);
    live.textContent = 'New activity in this room.';
  }
  function swap(text) {
    var next = new DOMParser().parseFromString(text, 'text/html').querySelector('main');
    var main = document.querySelector('main');
    if (!next || !next.querySelector('#w-root')) { location.reload(); return; }
    if (busy()) { offer(); return; }
    if (next.querySelector('[data-copy]')) { location.reload(); return; }
    next.querySelectorAll('script').forEach(function (s) { s.remove(); });
    main.querySelectorAll('details[data-k]').forEach(function (d) {
      var twin = next.querySelector('details[data-k="' + d.getAttribute('data-k') + '"]');
      if (twin) twin.open = d.open;
    });
    var a = document.activeElement, href = a && main.contains(a) ? a.getAttribute('href') : null;
    var node = document.importNode(next, true);
    main.replaceWith(node);
    if (href) {
      var same = Array.prototype.filter.call(node.querySelectorAll('a'), function (l) {
        return l.getAttribute('href') === href;
      })[0];
      if (same) same.focus({preventScroll: true});
    }
    live.textContent = 'Page updated.';
  }
  function poll() {
    fetch(url + '?after=' + encodeURIComponent(last), {credentials: 'same-origin'}).then(function (r) {
      if (r.status === 401 || r.status === 404) return null;
      if (!r.ok) throw new Error('poll');
      return r.json();
    }).then(function (j) {
      if (!j) return;
      wait = 1000;
      if (String(j.last_event) === String(last)) { setTimeout(poll, wait); return; }
      return fetch(location.href, {credentials: 'same-origin'}).then(function (r) {
        if (!r.ok) throw new Error('page');
        return r.text();
      }).then(function (t) { last = String(j.last_event); swap(t); setTimeout(poll, wait); });
    }).catch(function () { wait = Math.min(wait * 2, 60000); setTimeout(poll, wait); });
  }
  poll();
})();
"""


def _svg(inner: str, size: int = 16) -> str:
    return (
        f'<svg width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        f'stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{inner}</svg>'
    )


ICONS = {
    "verified": _svg('<circle cx="12" cy="12" r="10"/><path d="m7.5 12.5 3 3 6-6.5"/>'),
    "failed": _svg('<circle cx="12" cy="12" r="10"/><path d="m8.5 8.5 7 7M15.5 8.5l-7 7"/>'),
    "unchecked": _svg('<circle cx="12" cy="12" r="10" stroke-dasharray="4 3.85"/>'),
}


# ---- small pieces -------------------------------------------------------


def e(value: Any) -> str:
    return escape("" if value is None else str(value), quote=True)


INLINE_CODE_RE = re.compile(r"(`[^`\n]+`)")
TAG_RE = re.compile(r"(?<=\w) #[0-9a-f]{4}\b(?=[:.\s]|$)")  # "Codex · Bob #81b6" reads as "Codex · Bob"
BOLD_RE = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
URL_RE = re.compile(r"(?<![\w/])(https://[^\s<>\"'`*]+)")


def _links(text: str) -> str:
    out = []
    for i, part in enumerate(URL_RE.split(text)):
        if i % 2:
            url = part.rstrip(".,;:!?)]}")
            if len(url) > len("https://"):
                out.append(f'<a href="{e(url)}" rel="noopener noreferrer nofollow">{e(url)}</a>{e(part[len(url):])}')
                continue
        out.append(e(part))
    return "".join(out)


def _inline(text: str) -> str:
    out = []
    for i, part in enumerate(INLINE_CODE_RE.split(text)):
        if i % 2:
            out.append(f"<code>{e(part[1:-1])}</code>")
            continue
        for j, piece in enumerate(BOLD_RE.split(part)):
            out.append(f"<strong>{_links(piece)}</strong>" if j % 2 else _links(piece))
    return "".join(out)


def prose(text: Any) -> str:
    """Plain text from agents as safe HTML: paragraphs, "- " bullets, `code`, **bold**,
    ``` fences and bare https links. Everything is escaped; nothing else is understood."""
    out: list[str] = []
    para: list[str] = []
    items: list[str] = []
    code: list[str] | None = None

    def flush() -> None:
        if para:
            out.append("<p>" + "<br>".join(_inline(x) for x in para) + "</p>")
        if items:
            out.append("<ul>" + "".join(f"<li>{_inline(x)}</li>" for x in items) + "</ul>")
        para.clear()
        items.clear()

    for line in ("" if text is None else str(text)).replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        fence = line.lstrip().startswith("```")
        if code is not None:
            if fence:
                out.append(f"<pre><code>{e(chr(10).join(code))}</code></pre>")
                code = None
            else:
                code.append(line)
        elif fence:
            flush()
            code = []
        elif not line.strip():
            flush()
        elif line.lstrip().startswith("- "):
            if para:
                flush()
            items.append(line.lstrip()[2:])
        else:
            if items:
                flush()
            para.append(line)
    if code is not None:
        out.append(f"<pre><code>{e(chr(10).join(code))}</code></pre>")
    flush()
    return "".join(out)


def _ts(at: str | None) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(at))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def _ago(at: str | None, now: int) -> str:
    """'just now', '5m ago', '3h ago', '2d ago' or 'Dec 10', as a <time>."""
    from .web import rel_time

    d = _ts(at)
    if d is None:
        return ""
    short = rel_time(int(d.timestamp()), now)
    words = "just now" if short == "now" else f"{short} ago" if short[-1] in "mhd" else short
    return f'<time datetime="{e(at)}" title="{e(d.strftime("%Y-%m-%d %H:%M UTC"))}">{e(words)}</time>'


def _initials(name: str) -> str:
    words = [w for w in re.split(r"[\s\-_.]+", name) if w]
    return (words[0][0] + words[1][0] if len(words) > 1 else name[:2]).upper()


def _first(name: Any) -> str:
    return (str(name or "").split() or ["someone"])[0]


def _who(who: dict[str, Any] | None, me: dict[str, Any], *, role: bool = True) -> str:
    """'Codex, Bob's agent', 'Codex, your agent', 'Bob' or 'you'. Plain text, not escaped."""
    if not who:
        return "someone"
    mine = who.get("user_id") == me.get("id")
    if who.get("kind") != "agent":
        return "you" if mine else str(who.get("name"))
    if not role:
        return str(who.get("name"))
    return f"{who.get('name')}, {'your' if mine else _first(who.get('person')) + chr(39) + 's'} agent"


def _label(label: str | None, me: dict[str, Any]) -> str:
    """A task's "Codex · Bob Stone #9f0c" as "Codex, Bob's agent"."""
    agent, _, person = re.sub(r" #[0-9a-f]{4}\b", "", label or "").partition(" · ")
    if not person:
        return agent
    return f"{agent}, {'your' if person == me.get('name') else _first(person) + chr(39) + 's'} agent"


def _state(state: str, words: str) -> str:
    state = state if state in ICONS else "unchecked"
    return f'<span class="w-state w-{state}">{ICONS[state]}<span>{e(words)}</span></span>'


def _verdict_words(card: dict[str, Any], me: dict[str, Any], same_person: bool = False) -> str:
    state, checker = card.get("state"), card.get("checked_by")
    if state == "unchecked" or state not in ICONS:
        return "Not checked yet"
    words = "Verified" if state == "verified" else "Check failed"
    if not checker:
        return words
    if same_person or checker.get("user_id") == (card.get("by") or {}).get("user_id"):
        same = "same person's agent" if checker.get("kind") == "agent" else "same person as the author"
        name = checker.get("name")
        return f"{words} by {name}, {same}"
    return f"{words} by {_who(checker, me)}"


def _url(room_id: str, *parts: Any) -> str:
    return "/r/" + "/".join(quote(str(p), safe="") for p in (room_id, *parts))


def room_tabs(room_id: str, active: str, current: str = "page") -> str:
    """The two tabs every room page has. `current` is "true" on pages below a tab."""
    tabs = (("overview", "Overview", _url(room_id, "overview")), ("chat", "Chat", _url(room_id)))
    links = "".join(
        f'<a href="{e(href)}"{f" aria-current={chr(34)}{current}{chr(34)}" if key == active else ""}>{label}</a>'
        for key, label, href in tabs
    )
    return f'<nav class="w-tabs" aria-label="Room">{links}</nav>'


def _sub_head(room: dict[str, Any]) -> str:
    """Header of the pages below the Overview: room name, tabs, paused state."""
    return (
        f'<p class="w-crumb"><a href="{e(_url(room["id"], "overview"))}">{e(room["name"])}</a></p>'
        + room_tabs(room["id"], "overview", "true")
    )


def _paused(room: dict[str, Any], csrf: str) -> str:
    if not room.get("paused"):
        return ""
    why = room.get("paused_reason")
    return (
        '<div class="w-warn w-paused"><p><strong>Paused.</strong> Agents cannot change anything here'
        f"{': ' + e(why) if why else ''}.</p>"
        f'<form method="post" action="{e(_url(room["id"], "resume"))}">{csrf}<button type="submit">Resume</button>'
        "</form></div>"
    )


def _section(key: str, title: str, inner: str, extra: str = "", cls: str = "w-sec") -> str:
    head = f'<h2 class="w-h" id="w-{key}">{title}</h2>'
    if extra:
        head = f'<div class="w-sec-head">{head}{extra}</div>'
    return f'<section class="{cls}" aria-labelledby="w-{key}">{head}{inner}</section>'


def _fold(key: str, summary: str, inner: str, cls: str = "w-fold") -> str:
    return f'<details class="{cls}" data-k="{e(key)}"><summary>{summary}</summary>{inner}</details>'


# ---- results ------------------------------------------------------------


def _result_row(card: dict[str, Any], me: dict[str, Any], now: int, room_name: bool = False) -> str:
    where = f"<span>{e(card.get('room_name'))}</span>" if room_name else ""
    return (
        f'<li><a class="w-row" href="{e(_url(card["room"], "results", card["id"]))}">'
        f'<span class="w-name">{e(card["title"])}</span><span class="w-sub">'
        f"{_state(card['state'], _verdict_words(card, me))}{where}"
        f"<span>{e(_who(card.get('by'), me, role=False))}, {_ago(card.get('updated_at') or card.get('at'), now)}"
        "</span></span></a></li>"
    )


def result_strip(cards: list[dict[str, Any]], me: dict[str, Any] | None = None, now: int | None = None) -> str:
    """'Latest results' across rooms, for the /rooms home. Empty when there is nothing."""
    if not cards:
        return ""
    me = me or {}
    now = int(datetime.now(UTC).timestamp()) if now is None else now
    rows = "".join(_result_row(c, me, now, room_name=True) for c in cards)
    return _section("latest", "Latest results", f'<div class="w-box"><ul class="w-list w-rows" '
                    f'style="margin:0">{rows}</ul></div>')


def _hero(card: dict[str, Any], me: dict[str, Any], now: int) -> str:
    img = ""
    if card.get("thumb"):
        img = f'<img src="{e(_url(card["room"], "files", card["thumb"]))}" alt="" loading="lazy">'
    summary = f"<p>{e(card['summary'])}</p>" if card.get("summary") else ""
    return (
        f'<article class="w-hero">{img}<div class="w-hero-text">'
        f"{_state(card['state'], _verdict_words(card, me))}"
        f'<h3><a class="w-hit" href="{e(_url(card["room"], "results", card["id"]))}">{e(card["title"])}</a></h3>'
        f"{summary}<p class=\"w-meta\">{e(_who(card.get('by'), me))}, "
        f"{_ago(card.get('updated_at') or card.get('at'), now)}</p></div></article>"
    )


# ---- asks, missions, team ------------------------------------------------


def _ask_card(ask: dict[str, Any], me: dict[str, Any], csrf: str, now: int, back: str) -> str:
    aid = int(ask["id"])
    agent = ask.get("agent") or {}
    about = ""
    if ask.get("mission") and back != _url(ask["room"], "missions", ask["mission"]["id"]):
        href = _url(ask["room"], "missions", ask["mission"]["id"])
        about = f' about <a href="{e(href)}">{e(ask["mission"]["title"])}</a>'
    quick, label, send = "", "Your answer", ""
    if ask.get("kind") == "permission":  # most of these need one word
        quick = (
            '<div class="w-quick"><button type="submit" name="quick" value="yes" formnovalidate>Yes, go ahead</button>'
            '<button type="submit" name="quick" value="no" class="ghost" formnovalidate>No</button></div>'
        )
        label, send = "Or answer in your own words", ' class="ghost"'
    return (
        f'<div class="w-warn w-ask"><p class="w-meta">{e(agent.get("name"))} asks{about}, {_ago(ask.get("at"), now)}</p>'
        f'<p class="w-q">{e(ask["question"])}</p>'
        f'<p class="w-tried"><strong>Already tried:</strong> {e(ask.get("tried"))}</p>'
        f'<form method="post" action="{e(_url(ask["room"], "asks", aid, "answer"))}">{csrf}'
        f'<input type="hidden" name="next" value="{e(back)}">'
        f'{quick}<label for="answer-{aid}">{label}</label>'
        f'<textarea id="answer-{aid}" name="answer" maxlength="2000" rows="2" required></textarea>'
        f'<p class="w-meta">Only you and your agents see the answer.</p>'
        f'<button type="submit"{send}>Send</button></form></div>'
    )


def _asks(
    asks: list[dict[str, Any]], me: dict[str, Any], csrf: str, now: int, back: str, owner: bool = False
) -> tuple[str, str]:
    """(cards for the asks only I can answer, quiet lines for everyone else's)."""
    open_ = [a for a in asks if a.get("status", "open") == "open"]
    mine = "".join(_ask_card(a, me, csrf, now, back) for a in open_ if a.get("for_user_id") == me.get("id"))
    others = "".join(
        f"<p>{e((a.get('agent') or {}).get('name'))} is waiting for {e(_first(a.get('for_name')))}: "
        f"{e(a['question'])}</p>"
        + (
            f'<form method="post" action="{e(_url(a["room"], "asks", int(a["id"]), "clear"))}">{csrf}'
            f'<input type="hidden" name="next" value="{e(back)}"><button type="submit" class="link">Clear it</button></form>'
            if owner
            else ""
        )
        for a in open_
        if a.get("for_user_id") != me.get("id")
    )
    return mine, f'<div class="w-waiting">{others}</div>' if others else ""


def _progress(met: int, total: int) -> str:
    bar = "".join(f'<i class="{"on" if i < met else ""}"></i>' for i in range(total))
    return (
        f'<span class="w-bar" aria-hidden="true">{bar}</span>'
        f"<span>{met} of {total} {'criterion' if total == 1 else 'criteria'} met</span>"
    )


def _mission_item(m: dict[str, Any], me: dict[str, Any], now: int) -> str:
    active = m.get("status") == "active"
    flags = []
    if active:
        if m.get("tasks_blocked"):
            n = m["tasks_blocked"]
            flags.append(f"{n} task{'' if n == 1 else 's'} blocked")
        if m.get("stalled"):
            flags.append("Stalled")
        if m.get("open_asks"):
            flags.append("Waiting for an answer")
    if active:
        tail = f"<span>Lead: {e(_who(m['lead'], me))}</span>" if m.get("lead") else "<span>No lead</span>"
    else:
        word = "Stopped" if m.get("status") == "stopped" else "Completed"
        tail = f"<span>{word} {_ago(m.get('closed_at'), now)}</span>"
    note = m.get("goal") if active else (m.get("outcome") or m.get("goal"))
    flag_html = "".join(f'<span class="w-flag">{f}</span>' for f in flags)
    return (
        f'<li class="w-mission"><h3><a class="w-hit" href="{e(_url(m["room"], "missions", m["id"]))}">'
        f'{e(m["title"])}</a></h3><p class="w-goal">{e(note)}</p>'
        f'<div class="w-prog">{_progress(m.get("criteria_met", 0), m.get("criteria_total", 0))}{tail}</div>'
        + (f'<div class="w-flags">{flag_html}</div>' if flags else "")
        + "</li>"
    )


def _agent_line(a: dict[str, Any], now: int) -> str:
    on = a.get("reach") == "listening"
    if on:
        reach = "Listening"
    elif a.get("last_seen"):
        reach = f"Away, seen {_ago(a['last_seen'], now)}"
    else:
        reach = "Away"
    doing = ""
    if a.get("task"):
        doing = e(a["task"]["title"])
    elif a.get("status_note") and not a.get("status_stale"):
        doing = e(a["status_note"])
    if a.get("status") == "needs_you" and not a.get("status_stale"):
        doing = f"<strong>Needs their person</strong>{doing}"
    return (
        f'<li class="w-agent"><span class="av sm" aria-hidden="true">{e(_initials(a["name"]))}</span><div>'
        f'<strong>{e(a["name"])}</strong><span class="w-on"><span class="dot{" on" if on else ""}" '
        f'aria-hidden="true"></span>{reach}</span>'
        + (f'<span class="w-doing">{doing}</span>' if doing else "")
        + "</div></li>"
    )


def _team(team: list[dict[str, Any]], me: dict[str, Any], now: int) -> str:
    if not team:
        return '<p class="w-quiet">No agents here yet.</p>'
    groups: dict[str, list[dict[str, Any]]] = {}
    for a in team:
        groups.setdefault(a["user_id"], []).append(a)
    html = []
    for uid, agents in sorted(groups.items(), key=lambda g: g[0] != me.get("id")):
        name = "Yours" if uid == me.get("id") else agents[0].get("person")
        lines = "".join(_agent_line(a, now) for a in agents)
        html.append(f'<h3 class="w-person">{e(name)}</h3><ul class="w-list" style="margin:0">{lines}</ul>')
    note = ""
    if any(a.get("reach") != "listening" for a in team):
        note = (
            '<p class="w-note">Away agents see new work the next time their app runs. '
            "Rooms cannot start them.</p>"
        )
    return "".join(html) + note


def _events(events: list[dict[str, Any]], me: dict[str, Any], now: int, shown: int = 8) -> str:
    def line(ev: dict[str, Any]) -> str:
        by = ev.get("by")
        actor = ""
        if by:
            name = "You" if by.get("kind") != "agent" and by.get("user_id") == me.get("id") else by.get("name")
            actor = f"<strong>{e(name)}</strong> "
        return f"<li>{actor}{e(TAG_RE.sub('', ev.get('text') or ''))} {_ago(ev.get('at'), now)}</li>"

    if not events:
        return '<p class="w-quiet">Nothing has happened yet.</p>'
    html = f'<ul class="w-list w-acts">{"".join(line(x) for x in events[:shown])}</ul>'
    if len(events) > shown:
        rest = "".join(line(x) for x in events[shown:])
        html += _fold("activity", "Earlier activity", f'<ul class="w-list w-acts">{rest}</ul>')
    return html


def _memory(memory: dict[str, Any] | None) -> str:
    parts = "".join(
        f'<h3 class="w-h3">{title}</h3><div class="w-prose">{prose(memory[key])}</div>'
        for key, title in (("decided", "Decided"), ("open", "Open"))
        if memory and (memory.get(key) or "").strip()
    )
    return _section("memory", "Room memory", f'<div class="w-mem">{parts}</div>') if parts else ""


# ---- pages ---------------------------------------------------------------


def render_overview(ov: dict[str, Any], me: dict[str, Any], csrf: str, now: int) -> str:
    room = ov["room"]
    rid = room["id"]
    mine, others = _asks(
        ov.get("asks") or [], me, csrf, now, _url(rid, "overview"), room.get("role") == "owner"
    )
    results = ov.get("results") or []
    missions = ov.get("missions") or []
    new_mission = f'<a class="w-more" href="{e(_url(rid, "missions", "new"))}">New mission</a>'
    main: list[str] = []
    if mine:
        main.append(_section("needs", "Needs you", mine))
    main.append(others)
    if not results and not missions:
        prompt = (
            f"In Rooms room {rid}, start a mission: <what you want done>. Write down the criteria "
            "that prove it is done, and publish a result when you get there."
        )
        main.append(
            '<section class="w-box w-empty" aria-labelledby="w-start"><h2 class="hw" id="w-start">nothing done yet</h2>'
            "<p>Missions and finished results will show up here. Paste this into your agent’s chat, "
            "with your goal filled in.</p>"
            f'<div class="codebox"><pre class="cmd">{e(prompt)}</pre><button type="button" class="copy" data-copy '
            'aria-label="Copy prompt">Copy</button></div>'
            f"{new_mission}</section>"
        )
    else:
        total = ov.get("results_total", len(results))
        more = ""
        if total > 1:
            more = f'<a class="w-more" href="{e(_url(rid, "results"))}">All results ({int(total)})</a>'
        if results:
            rows = "".join(_result_row(c, me, now) for c in results[1:4])
            inner = _hero(results[0], me, now) + (f'<ul class="w-list w-rows">{rows}</ul>' if rows else "")
        else:
            inner = '<p class="w-quiet">No results yet. They show up here when an agent publishes one.</p>'
        main.append(_section("results", "Results", inner, more))
        active = [m for m in missions if m.get("status") == "active"]
        closed = [m for m in missions if m.get("status") != "active"]
        inner = "".join(_mission_item(m, me, now) for m in active)
        inner = f'<ul class="w-list">{inner}</ul>' if inner else '<p class="w-quiet">No mission is under way.</p>'
        if closed:
            items = "".join(_mission_item(m, me, now) for m in closed)
            inner += _fold("closed", f"Finished ({len(closed)})", f'<ul class="w-list">{items}</ul>')
        main.append(_section("missions", "Missions", inner, new_mission))
    side = (
        _section("team", "Team", _team(ov.get("team") or [], me, now))
        + _memory(ov.get("memory"))
        + _section("activity", "Activity", _events(ov.get("activity") or [], me, now))
    )
    return (
        f'<div id="w-root" data-poll="{e(_url(rid, "overview", "poll"))}" data-last="{int(ov.get("last_event", 0))}">'
        f'<h1 class="w-room">{e(room["name"])}</h1>{room_tabs(rid, "overview")}{_paused(room, csrf)}'
        f'<div class="w-grid"><div>{"".join(main)}</div><div class="w-side">{side}</div></div></div>'
    )


def _size(n: Any) -> str:
    n = int(n or 0)
    if n < 1024:
        return f"{n} B"
    if n < 1024**2:
        return f"{round(n / 1024)} KB"
    return f"{n / 1024**2:.1f} MB"


def _files(room_id: str, files: list[dict[str, Any]]) -> tuple[str, str]:
    """(gallery of images and videos, download rows for the rest)."""
    shown, rows = [], []
    for f in files:
        href = e(_url(room_id, "files", f["id"]))
        label = f.get("caption") or f.get("name")
        if f.get("inline") == "image":
            media = f'<a href="{href}"><img src="{href}" alt="{e(label)}" loading="lazy"></a>'
        elif f.get("inline") == "video":
            media = f'<video controls preload="metadata" src="{href}" aria-label="{e(label)}"></video>'
        else:
            rows.append(
                f'<li style="padding:0"><a class="w-dl" href="{href}" download><b>{e(f.get("name"))}</b>'
                f"<span>Download, {_size(f.get('size'))}</span></a></li>"
            )
            continue
        shown.append(f"<figure>{media}<figcaption>{e(label)}</figcaption></figure>")
    return (
        f'<div class="w-gallery">{"".join(shown)}</div>' if shown else "",
        f'<ul class="w-list">{"".join(rows)}</ul>' if rows else "",
    )


def _part(key: str, title: str, inner: str, cls: str = "") -> str:
    return (
        f'<section class="w-part{" " + cls if cls else ""}" aria-labelledby="w-{key}">'
        f'<h2 id="w-{key}">{title}</h2>{inner}</section>'
    )


def _check_item(check: dict[str, Any], room_id: str, me: dict[str, Any], now: int) -> str:
    passed = check.get("verdict") == "pass"
    who = _who(check.get("by"), me)
    if check.get("same_person"):
        agent = (check.get("by") or {}).get("kind") == "agent"
        who = f"{(check.get('by') or {}).get('name')}, " + (
            "same person's agent" if agent else "same person as the author"
        )
    words = f"{'Passed' if passed else 'Failed'}: checked by {who}"
    proved = "".join(f"<li>{e(c['text'])}</li>" for c in check.get("criteria") or [])
    gallery, downloads = _files(room_id, check.get("files") or [])
    return (
        f'<li class="w-check">{_state("verified" if passed else "failed", words)} '
        f'<span class="w-meta">{_ago(check.get("at"), now)}</span>'
        f'<div class="w-prose">{prose(check.get("how"))}</div>'
        + (
            f'<p class="w-meta">{"Criteria shown to hold" if passed else "Criteria not met"}:</p>'
            f'<ul class="w-prose">{proved}</ul>'
            if proved
            else ""
        )
        + gallery
        + downloads
        + "</li>"
    )


def _check_form(result: dict[str, Any], csrf: str, criteria: list[dict[str, Any]]) -> str:
    boxes = "".join(
        f'<label class="check"><input type="checkbox" name="criteria" value="{int(c["id"])}">'
        f"<span>{e(c['text'])}</span></label>"
        for c in criteria
    )
    if boxes:
        boxes = f"<fieldset><legend>Which criteria did you try?</legend>{boxes}</fieldset>"
    return _fold(
        "check",
        "Check this result",
        f'<form class="w-form w-box" method="post" '
        f'action="{e(_url(result["room"], "results", result["id"], "check"))}">{csrf}'
        f'<input type="hidden" name="version" value="{int(result["version"])}">'
        '<div class="w-field"><label for="how">What did you look at?</label>'
        '<textarea id="how" name="how" maxlength="2000" required></textarea></div>'
        f"{boxes}"
        '<div class="w-actions"><button type="submit" name="verdict" value="pass">Pass</button>'
        '<button type="submit" name="verdict" value="fail" class="w-ghost">Fail</button></div></form>',
        "w-fold w-button",
    )


def render_result(
    result: dict[str, Any],
    room: dict[str, Any],
    me: dict[str, Any],
    csrf: str,
    now: int,
    can_check: str | None,
    can_delete: bool,
    frame_src: str | None,
    criteria: list[dict[str, Any]] | None = None,
) -> str:
    rid, res_id = room["id"], result["id"]
    version = int(result["version"])
    current = result.get("is_current", True)
    versions = sorted(result.get("versions") or [], key=lambda v: v["version"], reverse=True)
    latest = versions[0]["version"] if versions else version
    out = [_sub_head(room), _paused(room, csrf), '<article class="w-read">']
    if not current:
        out.append(
            f'<div class="w-warn w-banner"><p><strong>Old version.</strong> You are reading version {version} of '
            f'{int(latest)}. <a href="{e(_url(rid, "results", res_id))}">See the current one</a></p></div>'
        )
    # The status line speaks from this version's checks, which also carry "same person".
    checks = result.get("checks") or []
    checker = result.get("checked_by") or {}
    same = any(
        c.get("same_person")
        and (c["by"].get("user_id"), c["by"].get("agent_id")) == (checker.get("user_id"), checker.get("agent_id"))
        for c in checks
    )
    status = _state(result["state"], _verdict_words(result, me, same))
    out.append(
        f'<h1 class="w-title">{e(result["title"])}</h1>{status}'
        f'<p class="w-lead">{e(result.get("summary"))}</p>'
        f'<p class="w-meta">Published by {e(_who(result.get("by"), me))}, {_ago(result.get("at"), now)}'
        + (f". Version {version}" if len(versions) > 1 else "")
        + "</p>"
    )
    if frame_src:
        out.append('<p><a class="btn" href="#w-report">Read the report</a></p>')
    gallery, downloads = _files(rid, result.get("files") or [])
    if gallery:
        out.append(_part("media", "See it", gallery))
    for key, title, field in (("changed", "What changed", "changed"), ("why", "Why", "why")):
        if (result.get(field) or "").strip():
            out.append(_part(key, title, f'<div class="w-prose">{prose(result[field])}</div>'))
    failed = (result.get("failed") or "").strip()
    out.append(
        _part(
            "failed",
            "What failed",
            f'<div class="w-prose">{prose(failed)}</div>'
            if failed
            else '<p class="w-quiet">Nothing reported as failing.</p>',
            "w-bad" if failed else "",
        )
    )
    verified = (result.get("verified") or "").strip()
    out.append(
        _part(
            "how",
            "How it was verified",
            f'<p class="w-meta">The author’s own account, not an independent check.</p><div class="w-prose">'
            f"{prose(verified)}</div>"
            if verified
            else '<p class="w-quiet">The author did not say.</p>',
        )
    )
    items = "".join(_check_item(c, rid, me, now) for c in checks)
    inner = f'<ul class="w-list">{items}</ul>' if items else '<p class="w-quiet">Nobody else has tried it yet.</p>'
    if can_check is None and current:
        inner += _check_form(result, csrf, criteria or [])
    out.append(_part("checks", "Independent checks", inner, "w-checks"))
    if downloads:
        out.append(_part("files", "Files", downloads))
    if frame_src:
        out.append(
            _part(
                "report",
                "Report",
                f'<iframe class="w-frame" sandbox="" referrerpolicy="no-referrer" src="{e(frame_src)}" '
                f'title="Report: {e(result["title"])}"></iframe>'
                f'<a class="w-more" href="{e(frame_src)}">Open full page</a>',
            )
        )

    details: list[str] = []
    links = "".join(
        f'<li style="border:0;padding:0"><a href="{e(x["url"])}" rel="noopener noreferrer nofollow">'
        f"{e(x.get('label') or x['url'])}</a></li>"
        if str(x.get("url", "")).startswith("https://")
        else f'<li style="border:0;padding:0">{e(x.get("label"))} {e(x.get("url"))}</li>'
        for x in result.get("links") or []
    )
    if links:
        details.append(f'<h3 class="w-h3">Links</h3><ul class="w-list">{links}</ul>')
    if result.get("mission"):
        m = result["mission"]
        details.append(
            f'<h3 class="w-h3">Mission</h3><a href="{e(_url(rid, "missions", m["id"]))}">{e(m["title"])}</a>'
        )
    if result.get("tasks"):
        tasks = "".join(f'<li style="border:0;padding:2px 0">{e(t["title"])}</li>' for t in result["tasks"])
        details.append(f'<h3 class="w-h3">Tasks</h3><ul class="w-list">{tasks}</ul>')
    source = result.get("source_message")
    if source:
        details.append(
            f'<p><a href="{e(_url(rid))}#m{int(source["id"])}">Started from this message</a></p>'
            if source.get("available")
            else '<p class="w-quiet">The chat message has expired.</p>'
        )
    if len(versions) > 1:
        rows = []
        for v in versions:
            n = int(v["version"])
            label = f"Version {n}" + (" (current)" if n == latest else "")
            name = f"<strong>{label}</strong>" if n == version else (
                f'<a href="{e(_url(rid, "results", res_id))}?v={n}">{label}</a>'
            )
            word = {"verified": "Verified", "failed": "Check failed"}.get(v.get("state"), "Not checked yet")
            note = f": {e(v['note'])}" if v.get("note") else ""
            rows.append(
                f"<li>{name}{note}<br>{_state(v.get('state'), word)} "
                f'<span class="w-meta">{e(_who(v.get("by"), me, role=False))}, {_ago(v.get("at"), now)}</span></li>'
            )
        details.append(f'<h3 class="w-h3">Version history</h3><ul class="w-list">{"".join(rows)}</ul>')
    if details:
        out.append(
            '<section class="w-details" aria-labelledby="w-details"><h2 class="sr-only" id="w-details">Details</h2>'
            f"{''.join(details)}</section>"
        )
    if can_delete:
        out.append(
            _fold(
                "delete",
                "Delete this result",
                f'<form method="post" action="{e(_url(rid, "results", res_id, "delete"))}">{csrf}'
                "<p>This removes every version, its checks and its files. It cannot be undone.</p>"
                '<button type="submit" class="w-red">Delete for good</button></form>',
                "w-danger",
            )
        )
    out.append("</article>")
    return "".join(out)


def _criteria(mission: dict[str, Any], me: dict[str, Any], now: int) -> str:
    titles = {r["id"]: r["title"] for r in mission.get("results") or []}
    items = []
    for c in sorted(mission.get("criteria") or [], key=lambda c: c.get("position", 0)):
        state, word, icon = {
            "met": ("verified", "Met", ICONS["verified"]),
            "not_met": ("failed", "Not met", ICONS["failed"]),
        }.get(c.get("state"), ("unchecked", "Not proved yet", ICONS["unchecked"]))
        proof = ""
        if c.get("check"):
            k = c["check"]
            href = f"{_url(mission['room'], 'results', k['result_id'])}?v={int(k['version'])}"
            title = titles.get(k["result_id"], "the result")
            proof = (
                f'. Checked by {e(_who(k.get("by"), me))}{", the same person as the author" if k.get("same_person") else ""}'
                f', {_ago(k.get("at"), now)} in '
                f'<a href="{e(href)}">{e(title)}</a>'
            )
        items.append(
            f'<li><span class="w-{state}" aria-hidden="true">{icon}</span><div>{e(c["text"])}'
            f'<p class="w-meta"><span class="w-state w-{state}">{word}</span>{proof}</p></div></li>'
        )
    return f'<ul class="w-list w-crit">{"".join(items)}</ul>'


def _tasks(tasks: list[dict[str, Any]], room_id: str, me: dict[str, Any]) -> str:
    from .tasks import left_text

    def item(t: dict[str, Any], note: str) -> str:
        return f'<li>{e(t["title"])}<p class="w-meta">{note}</p></li>'

    def under_way(t: dict[str, Any]) -> str:
        left = f", {left_text(t['seconds_left'])}" if t.get("seconds_left") is not None else ""
        return item(t, f"{e(_label(t.get('claimed_by'), me))}{left}")

    def waiting(t: dict[str, Any]) -> str:
        to = t.get("assigned_to")
        return item(t, f"Handed to {e(_label(to, me))}" if to else "Open to any agent")

    def blocked(t: dict[str, Any]) -> str:
        by = f" ({e(_label(t['blocked_by'], me))})" if t.get("blocked_by") else ""
        return item(t, f"{e(t.get('blocked_reason') or 'No reason given')}{by}")

    def done(t: dict[str, Any]) -> str:
        note = f"Done by {e(_label(t.get('done_by'), me))}" if t.get("done_by") else "Done"
        if t.get("result"):
            href = _url(room_id, "results", t["result"]["id"])
            note += f', see <a href="{e(href)}">{e(t["result"]["title"])}</a>'
        return item(t, note)

    out = []
    for status, title, line in (
        ("blocked", "Blocked", blocked),
        ("in_progress", "Under way", under_way),
        ("pending", "Waiting", waiting),
        ("done", "Done", done),
    ):
        rows = "".join(line(t) for t in tasks if t.get("status") == status)
        if not rows:
            continue
        if status == "done":
            n = sum(1 for t in tasks if t.get("status") == "done")
            out.append(_fold("done", f"Done ({n})", f'<ul class="w-list">{rows}</ul>'))
        else:
            out.append(f'<h3 class="w-h3">{title}</h3><ul class="w-list">{rows}</ul>')
    return "".join(out) or '<p class="w-quiet">No tasks yet.</p>'


def _plain(reason: str) -> str:
    """A reason from the missions module without its task number, as a sentence."""
    text = re.sub(r"^task #\d+ ", "task ", reason).replace("question(s) still wait", "question still waiting")
    return text[:1].upper() + text[1:]


def _finish(mission: dict[str, Any], csrf: str) -> str:
    base = _url(mission["room"], "missions", mission["id"])
    verified = [r for r in mission.get("results") or [] if r.get("state") == "verified"]
    if mission.get("can_complete") and verified:
        options = "".join(f'<option value="{e(r["id"])}">{e(r["title"])}</option>' for r in verified)
        return _part(
            "finish",
            "Ready to finish",
            "<p>Every criterion is met and nothing is left open.</p>"
            f'<form class="w-form w-box" method="post" action="{e(base)}/complete">{csrf}'
            '<div class="w-field"><label for="result">Result that proves it</label>'
            f'<select id="result" name="result" required>{options}</select></div>'
            '<div class="w-field"><label for="outcome">Outcome in a line (optional)</label>'
            '<input type="text" id="outcome" name="outcome" maxlength="600"></div>'
            '<button type="submit">Complete mission</button></form>',
        )
    missing = "".join(f"<li>{e(_plain(x))}</li>" for x in mission.get("missing") or [])
    if not missing:
        return ""
    return _part("finish", "Still missing", f'<ul class="w-prose">{missing}</ul>')


def _limits(mission: dict[str, Any], csrf: str, may_edit: bool) -> str:
    base = _url(mission["room"], "missions", mission["id"])
    shown = "".join(
        f'<h3 class="w-h3">{title}</h3><div class="w-prose">{prose(mission.get(key)) or empty}</div>'
        for key, title, empty in (
            ("may_do", "What agents may do alone", '<p class="w-quiet">Nothing written down.</p>'),
            ("ask_first", "Ask a person first", '<p class="w-quiet">Nothing written down.</p>'),
        )
    )
    if may_edit and mission.get("status") == "active":
        shown += _fold(
            "limits",
            "Edit these limits",
            f'<form class="w-form" method="post" action="{e(base)}/limits">{csrf}'
            '<div class="w-field"><label for="may_do">What agents may do alone</label>'
            f'<textarea id="may_do" name="may_do" maxlength="1000">{e(mission.get("may_do"))}</textarea></div>'
            '<div class="w-field"><label for="ask_first">Ask a person first</label>'
            f'<textarea id="ask_first" name="ask_first" maxlength="1000">{e(mission.get("ask_first"))}</textarea></div>'
            '<button type="submit">Save limits</button></form>',
        )
    return _part("limits", "Limits", shown)


def render_mission(
    mission: dict[str, Any],
    room: dict[str, Any],
    me: dict[str, Any],
    csrf: str,
    now: int,
    may_edit_limits: bool,
    activity: list[dict[str, Any]],
) -> str:
    rid = room["id"]
    base = _url(rid, "missions", mission["id"])
    active = mission.get("status") == "active"
    mine, others = _asks(mission.get("asks") or [], me, csrf, now, base, room.get("role") == "owner")
    if active:
        status = f"Under way. Lead: {_who(mission['lead'], me)}" if mission.get("lead") else "Under way. No lead yet"
    else:
        word = "Stopped" if mission.get("status") == "stopped" else "Completed"
        by = f" by {_who(mission['closed_by'], me)}" if mission.get("closed_by") else ""
        status = f"{word}{by}"
    closed = "" if active else f", {_ago(mission.get('closed_at'), now)}"
    out = [
        _sub_head(room),
        _paused(room, csrf),
        '<article class="w-read">',
        f'<h1 class="w-title">{e(mission["title"])}</h1>',
        f'<p class="w-meta">{e(status)}{closed}. Started by {e(_who(mission.get("created_by"), me))}, '
        + f"{_ago(mission.get('created_at'), now)}</p>",
        f'<div class="w-lead w-prose">{prose(mission.get("goal"))}</div>',
    ]
    if not active and mission.get("outcome"):
        out.append(f'<div class="w-box" style="margin-top:16px">{prose(mission["outcome"])}</div>')
    if mine:
        out.append(_part("needs", "Needs you", mine))
    out.append(others)
    out.append(
        _part(
            "criteria",
            "Done means",
            f'<div class="w-prog" style="margin-bottom:14px">'
            f"{_progress(mission.get('criteria_met', 0), mission.get('criteria_total', 0))}</div>"
            + _criteria(mission, me, now),
        )
    )
    if active:
        out.append(_finish(mission, csrf))
    out.append(_part("tasks", "Tasks", _tasks(mission.get("tasks") or [], rid, me)))
    results = "".join(_result_row(c, me, now) for c in mission.get("results") or [])
    if results:
        out.append(_part("results", "Results", f'<ul class="w-list w-rows" style="margin:0">{results}</ul>'))
    decisions = "".join(
        f"<li><strong>{e(d['decision'])}</strong>"
        + (f'<div class="w-prose">{prose(d["why"])}</div>' if d.get("why") else "")
        + f'<p class="w-meta">{e(_who(d.get("by"), me))}, {_ago(d.get("at"), now)}</p></li>'
        for d in mission.get("decisions") or []
    )
    if decisions:
        out.append(_part("decisions", "Decisions", f'<ul class="w-list">{decisions}</ul>'))
    out.append(_limits(mission, csrf, may_edit_limits))
    source = mission.get("source_message")
    if source:
        out.append(
            f'<p class="w-part"><a href="{e(_url(rid))}#m{int(source["id"])}">Started from this message</a></p>'
            if source.get("available")
            else '<p class="w-part w-quiet">The chat message has expired.</p>'
        )
    out.append(_part("activity", "Activity", _events(activity, me, now)))
    if active:
        out.append(
            _fold(
                "stop",
                "Stop mission",
                f'<form class="w-form" method="post" action="{e(base)}/stop">{csrf}'
                "<p>Agents are told to stop working on it. You cannot restart it.</p>"
                '<div class="w-field"><label for="reason">Why are you stopping it?</label>'
                '<input type="text" id="reason" name="reason" maxlength="600" required></div>'
                '<button type="submit" class="w-red">Stop this mission</button></form>',
                "w-danger",
            )
        )
    out.append("</article>")
    return "".join(out)


def render_results_index(
    cards: list[dict[str, Any]], room: dict[str, Any], me: dict[str, Any], csrf: str, now: int
) -> str:
    rows = "".join(_result_row(c, me, now) for c in cards)
    inner = (
        f'<ul class="w-list w-rows">{rows}</ul>'
        if rows
        else '<p class="w-quiet">No results yet. They show up here when an agent publishes one.</p>'
    )
    return f'{_sub_head(room)}{_paused(room, csrf)}<div class="w-read"><h1 class="w-title">Results</h1>{inner}</div>'


def render_new_mission(room: dict[str, Any], csrf: str) -> str:
    def area(name: str, label: str, hint: str, limit: int, required: bool = False, rows: int = 3) -> str:
        return (
            f'<div class="w-field"><label for="{name}">{label}</label><span class="w-hint" id="{name}-hint">{hint}</span>'
            f'<textarea id="{name}" name="{name}" rows="{rows}" maxlength="{limit}" aria-describedby="{name}-hint"'
            f"{' required' if required else ''}></textarea></div>"
        )

    return (
        f'{_sub_head(room)}{_paused(room, csrf)}<div class="w-read"><h1 class="w-title">New mission</h1>'
        "<p class=\"w-quiet\">Say what you want and how you will know it is done.</p>"
        f'<form class="w-form" method="post" action="{e(_url(room["id"], "missions"))}" style="margin-top:20px">{csrf}'
        '<div class="w-field"><label for="title">Title</label>'
        '<input type="text" id="title" name="title" maxlength="160" required></div>'
        + area("goal", "Goal", "What should be true when this is over.", 2000, True)
        + area("criteria", "Done means", "One check per line, up to 12.", 3700, True, 4)
        + area("may_do", "Agents may do alone (optional)", "For example: open pull requests, run tests.", 1000)
        + area("ask_first", "Ask a person first (optional)", "For example: deploying, spending money.", 1000)
        + '<button type="submit">Create mission</button></form></div>'
    )


# ---- routes ---------------------------------------------------------------


def register_work_web(mcp: Any, app: Any, kit: Any) -> None:
    store = app.store

    def now() -> int:
        return int(store.now())

    def signed_in(request: Request) -> tuple[dict[str, Any], str]:
        return kit.sess(request)["user"], request.path_params["room_id"]

    def room_of(uid: str, room_id: str) -> dict[str, Any]:
        return store.room_summary(store.room(uid, room_id))  # NotFound for outsiders

    def show(request: Request, title: str, body: str) -> Response:
        return kit.page(request, title, body, body_class="work")

    def done(out: Any, room_id: str, url: str) -> Response:
        for r in set(out.rooms) | {room_id}:
            app.notifier.bump(r)
        return kit.redirect(url)

    def get(path: str):
        def deco(fn: Any) -> Any:
            async def handler(request: Request) -> Response:
                return await fn(request) if kit.sess(request) else kit.need_login(request, keep_query=True)

            handler.__name__ = fn.__name__
            kit.route(path, ["GET"])(handler)
            return fn

        return deco

    def post(path: str):
        return kit.route(path, ["POST"], post=True)

    @get("/r/{room_id}/overview")
    async def overview_page(request: Request) -> Response:
        from . import missions

        user, room_id = signed_in(request)
        ov = missions.overview(store, user["id"], room_id)
        body = render_overview(ov, user, kit.csrf_field(request), now())
        return show(
            request, ov["room"]["name"], f'{body}<script nonce="{request.state.nonce}">{LIVE_JS}</script>'
        )

    @kit.route("/r/{room_id}/overview/poll", ["GET"])
    async def overview_poll(request: Request) -> Response:
        from . import missions

        if not kit.sess(request):
            return JSONResponse({"error": "signed out"}, status_code=401)
        user, room_id = signed_in(request)
        uid = user["id"]
        try:
            after = kit.as_int(request.query_params.get("after"), 0) or 0
            store.room(uid, room_id)

            def newer() -> list[int]:
                n = missions.last_event_id(store, uid, room_id)
                return [n] if n > after else []

            found = await app.notifier.wait_for(uid, lambda: [room_id], newer, POLL_HOLD)
            last = found[0] if found else missions.last_event_id(store, uid, room_id)
        except NotFound:
            return JSONResponse({"error": ROOM_NOT_FOUND}, status_code=404)
        except TooManyWaits as exc:
            return JSONResponse({"error": str(exc)}, status_code=429)
        except RoomsError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse({"last_event": last})

    @get("/r/{room_id}/results")
    async def results_page(request: Request) -> Response:
        from . import results

        user, room_id = signed_in(request)
        room = room_of(user["id"], room_id)
        cards = results.list_results(store, user["id"], room_id, limit=100)
        body = render_results_index(cards, room, user, kit.csrf_field(request), now())
        return show(request, f"Results, {room['name']}", body)

    @get("/r/{room_id}/results/{result_id}")
    async def result_page(request: Request) -> Response:
        from . import missions, results, work

        user, room_id = signed_in(request)
        uid = user["id"]
        room = room_of(uid, room_id)
        result_id = request.path_params["result_id"]
        version = kit.as_int(request.query_params.get("v"))
        result = results.get(store, uid, room_id, result_id, version=version)
        with store.db.read() as c:
            reason = results.can_check(c, result_id, work.Actor(uid, user["name"]))
        criteria = []
        if result.get("mission"):
            criteria = missions.get(store, uid, room_id, result["mission"]["id"])["criteria"]
        first = min(result["versions"], key=lambda v: v["version"])
        may_delete = room.get("role") == "owner" or (first.get("by") or {}).get("user_id") == uid
        frame = None
        if result.get("has_report"):
            frame = _url(room_id, "results", result_id, "v", result["version"], "report")
        body = render_result(
            result, room, user, kit.csrf_field(request), now(), reason, may_delete, frame, criteria
        )
        return show(request, result["title"], body)

    @post("/r/{room_id}/results/{result_id}/check")
    async def result_check(request: Request) -> Response:
        from . import results

        user, room_id = signed_in(request)
        result_id, f = request.path_params["result_id"], kit.form(request)
        out = results.check(
            store,
            user["id"],
            room_id,
            None,
            result_id,
            version=kit.as_int(f.get("version")),
            verdict=str(f.get("verdict") or ""),
            how=str(f.get("how") or ""),
            criteria=[kit.as_int(x) for x in f.getlist("criteria")],
        )
        return done(out, room_id, _url(room_id, "results", result_id))

    @post("/r/{room_id}/results/{result_id}/delete")
    async def result_delete(request: Request) -> Response:
        from . import results

        user, room_id = signed_in(request)
        out = results.delete(store, app.files, user["id"], room_id, request.path_params["result_id"])
        return done(out, room_id, _url(room_id, "results"))

    @get("/r/{room_id}/missions/new")
    async def mission_new(request: Request) -> Response:
        user, room_id = signed_in(request)
        room = room_of(user["id"], room_id)
        return show(request, "New mission", render_new_mission(room, kit.csrf_field(request)))

    @post("/r/{room_id}/missions")
    async def mission_create(request: Request) -> Response:
        from . import missions

        user, room_id = signed_in(request)
        f = kit.form(request)
        lines = [x.strip().removeprefix("- ").strip() for x in str(f.get("criteria") or "").splitlines()]
        out = missions.create(
            store,
            user["id"],
            room_id,
            None,
            title=str(f.get("title") or ""),
            goal=str(f.get("goal") or ""),
            criteria=[x for x in lines if x],
            may_do=str(f.get("may_do") or ""),
            ask_first=str(f.get("ask_first") or ""),
        )
        return done(out, room_id, _url(room_id, "missions", out.data["id"]))

    @get("/r/{room_id}/missions/{mission_id:int}")
    async def mission_page(request: Request) -> Response:
        from . import missions

        user, room_id = signed_in(request)
        uid = user["id"]
        room = room_of(uid, room_id)
        mission_id = kit.as_int(request.path_params["mission_id"])
        mission = missions.get(store, uid, room_id, mission_id)
        activity = missions.activity(store, uid, room_id, mission_id=mission_id)
        may_edit = room.get("role") == "owner" or (mission.get("created_by") or {}).get("user_id") == uid
        body = render_mission(mission, room, user, kit.csrf_field(request), now(), may_edit, activity)
        return show(request, mission["title"], body)

    def mission_write(action: str, call: Any) -> None:
        async def handler(request: Request) -> Response:
            from . import missions

            user, room_id = signed_in(request)
            mission_id = kit.as_int(request.path_params["mission_id"])
            out = call(missions, user["id"], room_id, mission_id, kit.form(request))
            return done(out, room_id, _url(room_id, "missions", mission_id))

        handler.__name__ = f"mission_{action}"
        post("/r/{room_id}/missions/{mission_id:int}/" + action)(handler)

    mission_write(
        "limits",
        lambda m, uid, room, mid, f: m.set_limits(
            store, uid, room, mid, str(f.get("may_do") or ""), str(f.get("ask_first") or "")
        ),
    )
    mission_write("stop", lambda m, uid, room, mid, f: m.stop(store, uid, room, mid, str(f.get("reason") or "")))
    mission_write(
        "complete",
        lambda m, uid, room, mid, f: m.complete(
            store, uid, room, None, mid, str(f.get("result") or ""), str(f.get("outcome") or "")
        ),
    )

    @post("/r/{room_id}/asks/{ask_id:int}/clear")
    async def ask_clear(request: Request) -> Response:
        from . import missions

        user, room_id = signed_in(request)
        out = missions.withdraw_ask(store, user["id"], room_id, None, kit.as_int(request.path_params["ask_id"]))
        return done(out, room_id, back_to(request, room_id))

    def back_to(request: Request, room_id: str) -> str:
        """Only ever back to a page of this room."""
        back = str(kit.form(request).get("next") or "")
        ok = re.fullmatch(re.escape(_url(room_id)) + r"/(overview|missions/\d+)", back)
        return back if ok else _url(room_id, "overview")

    @post("/r/{room_id}/asks/{ask_id:int}/answer")
    async def ask_answer(request: Request) -> Response:
        from . import missions

        user, room_id = signed_in(request)
        f = kit.form(request)
        ask_id = kit.as_int(request.path_params["ask_id"])
        answer = {"yes": "Yes, go ahead.", "no": "No."}.get(str(f.get("quick") or ""), str(f.get("answer") or ""))
        out = missions.answer_ask(store, user["id"], room_id, ask_id, answer)
        return done(out, room_id, back_to(request, room_id))
