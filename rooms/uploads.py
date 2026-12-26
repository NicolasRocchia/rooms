"""Private files for results: one-time upload links, safe serving and cleanup.

Bytes live in one folder under the file id. Nothing a caller sends ever becomes a path,
and nothing uploaded is served as something a browser would run.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import string
import time
import unicodedata
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from urllib.parse import quote

import anyio
from starlette.requests import ClientDisconnect, Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response

from . import work
from .store import Conflict, Forbidden, Invalid, NotFound, RateLimited, RoomsError, Store, Unauthenticated, iso, sha256

FILE_MAX = 50 * 1024 * 1024
ROOM_MAX = 1024 * 1024 * 1024
PERSON_MAX = 5 * ROOM_MAX
DISK_KEEP = 1024 * 1024 * 1024  # stop taking files while the disk has less than this left
UPLOAD_SECONDS = 15 * 60
NAME_MAX = 120
WAITING_MAX = 20
SLOT_SECONDS = 30 * 60
TICKET_SECONDS = 15 * 60
UNATTACHED_SECONDS = 24 * 3600
ORPHAN_SECONDS = 3600
WRITE_CHUNK = 1024 * 1024

IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")
VIDEO_TYPES = ("video/mp4", "video/webm")
BINARY = "application/octet-stream"
FILE_NOT_FOUND = "file not found"
BAD_LINK = "upload link not valid, already used or expired"

FILE_CSP = "default-src 'none'; sandbox"
REPORT_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; media-src data:;"
    " form-action 'none'; base-uri 'none'; frame-ancestors 'self'; sandbox"
)

_FILE_ID = re.compile(r"f_[a-z0-9]{16}")
_TEMP = re.compile(r"\.tmp-f_[a-z0-9]{16}-[a-f0-9]{8}")
_MIME = re.compile(r"[a-z0-9][a-z0-9.+\-]{0,60}/[a-z0-9][a-z0-9.+\-]{0,80}")
_MP4_BRANDS = set(b"isom,iso2,iso3,iso4,iso5,iso6,mp41,mp42,avc1,M4V ,dash,MSNV".split(b","))
_UNATTACHED = (
    "NOT EXISTS (SELECT 1 FROM result_version_files v WHERE v.file_id = result_files.id)"
    " AND NOT EXISTS (SELECT 1 FROM result_check_files k WHERE k.file_id = result_files.id)"
)


class TooLarge(Invalid):
    pass


def new_id(prefix: str, length: int) -> str:
    return prefix + "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(length))


def inline_kind(mime: str) -> str | None:
    """'image' or 'video' for the types shown in the page. Stored mimes of these types were sniffed."""
    return "image" if mime in IMAGE_TYPES else "video" if mime in VIDEO_TYPES else None


def sniff(head: bytes) -> str | None:
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head[4:8] == b"ftyp" and head[8:12] in _MP4_BRANDS:
        return "video/mp4"
    if head.startswith(b"\x1a\x45\xdf\xa3") and b"webm" in head[:64]:
        return "video/webm"
    return None


def clean_name(name: Any) -> str:
    """A safe basename: no folders, control or bidi characters. Keeps the extension."""
    if not isinstance(name, str):
        raise Invalid("file name must be text")
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    base = "".join(ch for ch in base if unicodedata.category(ch) not in {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
    base = " ".join(base.split())
    if base.strip(". ") == "":
        return "file"
    if len(base) > NAME_MAX:
        stem, ext = os.path.splitext(base)
        base = stem[: NAME_MAX - len(ext)] + ext if len(ext) <= 16 else base[:NAME_MAX]
    return base


class FileStore:
    """The uploads folder. File names are file ids; temp files are renamed into place."""

    def __init__(self, path: str):
        self.root = os.path.abspath(path)
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        os.chmod(self.root, 0o700)
        self.busy: dict[str, int] = {}  # size of each upload running now, by token hash (one server process)

    def free(self) -> int:
        """Bytes left on the disk that holds the files."""
        return shutil.disk_usage(self.root).free

    def path(self, file_id: str) -> str:
        if not isinstance(file_id, str) or not _FILE_ID.fullmatch(file_id):
            raise NotFound(FILE_NOT_FOUND)
        return os.path.join(self.root, file_id)

    def temp(self, file_id: str) -> tuple[int, str]:
        path = os.path.join(self.root, f".tmp-{os.path.basename(self.path(file_id))}-{secrets.token_hex(4)}")
        return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), path

    def read(self, file_id: str) -> bytes:
        with open(self.path(file_id), "rb") as f:
            return f.read()

    def remove(self, file_id: str) -> None:
        _unlink(self.path(file_id))

    def stale(self, older_than: float) -> list[str]:
        """Names we made (ids and temp files) that have not changed since `older_than`."""
        out = []
        with os.scandir(self.root) as entries:
            for entry in entries:
                if not (_FILE_ID.fullmatch(entry.name) or _TEMP.fullmatch(entry.name)):
                    continue
                try:
                    if entry.stat(follow_symlinks=False).st_mtime < older_than:
                        out.append(entry.name)
                except FileNotFoundError:
                    pass
        return out


def _unlink(path: str) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass


def create_slot(
    store: Store, user_id: str, room_id: str, agent: str | None, name: str, mime: str, size: int
) -> tuple[dict[str, Any], str]:
    """Reserve a file and return (file, one-time `ru_` upload token)."""
    name = clean_name(name)
    mime = str(mime or "").split(";")[0].strip().lower()
    if not _MIME.fullmatch(mime):
        mime = BINARY
    if not isinstance(size, int) or isinstance(size, bool) or not 1 <= size <= FILE_MAX:
        raise Invalid(f"size must be 1 to {FILE_MAX} bytes")
    with store.db.tx() as c:
        _, actor = work.enter(c, store, user_id, room_id, agent)
        store._rate(user_id, "upload")
        now = store.now()
        waiting = c.execute(
            "SELECT COUNT(*) FROM result_files WHERE user_id = ? AND state = 'waiting' AND expires_at > ?",
            (user_id, now),
        ).fetchone()[0]
        if waiting >= WAITING_MAX:
            raise Invalid(f"you have {WAITING_MAX} uploads waiting; finish them or let them expire")
        used = c.execute(
            "SELECT COALESCE(SUM(size), 0) FROM result_files WHERE room_id = ? AND (state = 'ready' OR expires_at > ?)",
            (room_id, now),
        ).fetchone()[0]
        mine = c.execute(
            "SELECT COALESCE(SUM(size), 0) FROM result_files WHERE user_id = ? AND (state = 'ready' OR expires_at > ?)",
            (user_id, now),
        ).fetchone()[0]
        if mine + size > PERSON_MAX:
            raise Invalid("you are out of file space (5 GB over all rooms); delete old results first")
        if used + size > ROOM_MAX:
            raise Invalid("this room is out of file space (1 GB); delete old results first")
        file_id, token = new_id("f_", 16), "ru_" + secrets.token_urlsafe(32)
        c.execute(
            "INSERT INTO result_files (id, room_id, user_id, agent_id, name, mime, size, token_hash, expires_at,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (file_id, room_id, user_id, actor.agent_id, name, mime, size, sha256(token), now + SLOT_SECONDS, now),
        )
    file = {"id": file_id, "name": name, "mime": mime, "size": size, "expires_at": iso(now + SLOT_SECONDS)}
    return file, token


def _slot(c: Any, store: Store, token: str) -> dict[str, Any]:
    """The waiting row behind a live token, if its person may still upload to the room."""
    r = c.execute(
        "SELECT f.*, a.name AS agent_name FROM result_files f LEFT JOIN agents a ON a.id = f.agent_id"
        " WHERE f.token_hash = ? AND f.state = 'waiting' AND f.expires_at > ?",
        (sha256(token), store.now()),
    ).fetchone()
    if not r:
        raise Unauthenticated(BAD_LINK)
    room = store._room(c, r["user_id"], r["room_id"])
    # Checked here, not with work.enter: this must also work as a plain read.
    if r["agent_name"] is not None and room["paused"]:
        raise Forbidden("room is paused; agents cannot upload until a person resumes it")
    return dict(r)


def _put(fd: int, digest: Any, data: bytes) -> None:
    digest.update(data)
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]


async def receive(
    store: Store, files: FileStore, token: str, stream: AsyncIterator[bytes]
) -> dict[str, Any]:
    """Stream the bytes for a waiting slot and mark it ready. One upload at a time per token; one
    that breaks off gives the token back."""
    key = sha256(token)
    with store.db.read() as c:
        slot = _slot(c, store, token)
    if key in files.busy:
        raise Conflict("this upload is already running")
    if files.free() - sum(files.busy.values()) - slot["size"] < DISK_KEEP:
        raise Invalid("Rooms is low on disk space, so uploads are off for now")
    files.busy[key] = slot["size"]
    try:
        with anyio.fail_after(UPLOAD_SECONDS):
            return await _receive(store, files, token, stream, slot)
    except TimeoutError:
        raise Invalid(f"the upload took longer than {UPLOAD_SECONDS // 60} minutes") from None
    finally:
        files.busy.pop(key, None)


async def _receive(
    store: Store, files: FileStore, token: str, stream: AsyncIterator[bytes], slot: dict[str, Any]
) -> dict[str, Any]:
    fd, temp = files.temp(slot["id"])
    digest, size, head, buffer = hashlib.sha256(), 0, b"", bytearray()
    try:
        try:
            async for chunk in stream:
                size += len(chunk)
                if size > slot["size"]:
                    raise TooLarge(f"more than the {slot['size']} bytes this upload link was made for")
                if len(head) < 64:
                    head += chunk[: 64 - len(head)]
                buffer += chunk
                if len(buffer) >= WRITE_CHUNK:
                    await anyio.to_thread.run_sync(_put, fd, digest, bytes(buffer))
                    buffer.clear()
            if not size:
                raise Invalid("the upload is empty")
            await anyio.to_thread.run_sync(_put, fd, digest, bytes(buffer))
        finally:
            os.close(fd)
        mime = sniff(head)
        if mime is None:
            mime = BINARY if slot["mime"].startswith(("image/", "video/")) else slot["mime"]
        with store.db.tx() as c:
            _slot(c, store, token)
            c.execute(
                "UPDATE result_files SET state = 'ready', token_hash = NULL, mime = ?, size = ?, sha256 = ?,"
                " expires_at = ? WHERE id = ?",
                (mime, size, digest.hexdigest(), store.now() + UNATTACHED_SECONDS, slot["id"]),
            )
            os.replace(temp, files.path(slot["id"]))
    finally:
        _unlink(temp)
    return {"id": slot["id"], "name": slot["name"], "mime": mime, "size": size}


def ticket(store: Store, user_id: str, room_id: str) -> str:
    """A `rf_` token that downloads this room's files for TICKET_SECONDS."""
    token = "rf_" + secrets.token_urlsafe(32)
    with store.db.tx() as c:
        store._room(c, user_id, room_id)
        c.execute(
            "INSERT INTO file_tickets (token_hash, room_id, user_id, expires_at) VALUES (?, ?, ?, ?)",
            (sha256(token), room_id, user_id, store.now() + TICKET_SECONDS),
        )
    return token


def open_for_member(
    store: Store, files: FileStore, user_id: str, room_id: str, file_id: str
) -> tuple[dict[str, Any], str]:
    """(row, path) of a file this member may read: attached to something, or their own."""
    path = files.path(file_id)
    with store.db.read() as c:
        store._room(c, user_id, room_id)
        r = c.execute(
            "SELECT * FROM result_files WHERE id = ? AND room_id = ? AND state = 'ready'"
            f" AND (user_id = ? OR NOT ({_UNATTACHED}))",
            (file_id, room_id, user_id),
        ).fetchone()
    if not r or not os.path.isfile(path):
        raise NotFound(FILE_NOT_FOUND)
    return dict(r), path


def sweep(store: Store, files: FileStore) -> int:
    """Drop expired slots, files nothing uses, and bytes without a row. Returns how many went."""
    old = files.stale(time.time() - ORPHAN_SECONDS)
    with store.db.tx() as c:
        now = store.now()
        dead = [
            r[0]
            for r in c.execute(
                f"DELETE FROM result_files WHERE expires_at <= ? AND (state = 'waiting' OR ({_UNATTACHED}))"
                " RETURNING id",
                (now,),
            ).fetchall()
        ]
        known = {r[0] for r in c.execute("SELECT id FROM result_files").fetchall()}
    orphans = [n for n in old if n not in known and n not in dead]
    for file_id in dead:
        files.remove(file_id)
    for name in orphans:
        _unlink(os.path.join(files.root, name))
    return len(dead) + len(orphans)


# ---- HTTP ------------------------------------------------------------

_STATUS: list[tuple[type[RoomsError], int]] = [
    (TooLarge, 413),
    (Unauthenticated, 401),
    (Forbidden, 403),
    (NotFound, 404),
    (Conflict, 409),
    (RateLimited, 429),
    (RoomsError, 400),
]


def _json(data: dict[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(data, status, {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


def _error(exc: RoomsError) -> JSONResponse:
    return _json({"error": str(exc)}, next(code for kind, code in _STATUS if isinstance(exc, kind)))


def _bearer(request: Request, prefix: str) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token.startswith(prefix):
        raise Unauthenticated(f"send Authorization: Bearer {prefix}...")
    return token


def _serve(row: dict[str, Any], path: str) -> FileResponse:
    kind = inline_kind(row["mime"])
    disposition = "inline" if kind else "attachment"
    return FileResponse(
        path,
        media_type=row["mime"] if kind else BINARY,
        headers={
            "Content-Disposition": f"{disposition}; filename*=utf-8''{quote(row['name'], safe='')}",
            "Content-Security-Policy": FILE_CSP,
            "Cross-Origin-Resource-Policy": "same-origin",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


class _Report(HTMLResponse):
    """A report names no referrer, even where the route wrapper sets the site's usual policy."""

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        self.headers["Referrer-Policy"] = "no-referrer"
        await super().__call__(scope, receive, send)


def register_files(
    mcp: Any,
    app: Any,
    route: Callable[..., Callable[..., Any]],
    need_login: Callable[[Request], Response],
) -> None:
    """The four file routes. `app.store` is the Store and `app.files` the FileStore."""

    @mcp.custom_route("/api/upload", methods=["PUT"])
    async def upload(request: Request) -> Response:
        try:
            token = _bearer(request, "ru_")
            declared = request.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > FILE_MAX:
                raise TooLarge("the file is too large")
            return _json({"file": await receive(app.store, app.files, token, request.stream())})
        except ClientDisconnect:
            return _json({"error": "upload interrupted"}, 400)
        except RoomsError as exc:
            return _error(exc)

    @mcp.custom_route("/api/files/{file_id}", methods=["GET"])
    async def download(request: Request) -> Response:
        try:
            token = _bearer(request, "rf_")
            t = app.store.db.one(
                "SELECT room_id, user_id FROM file_tickets WHERE token_hash = ? AND expires_at > ?",
                (sha256(token), app.store.now()),
            )
            if not t:
                raise Unauthenticated("download ticket not valid or expired")
            return _serve(
                *open_for_member(app.store, app.files, t["user_id"], t["room_id"], request.path_params["file_id"])
            )
        except RoomsError as exc:
            return _error(exc)

    def signed_in(fn: Callable[[Request, str], Awaitable[Response]]) -> Callable[[Request], Awaitable[Response]]:
        async def endpoint(request: Request) -> Response:
            session = request.state.session
            return await fn(request, session["user"]["id"]) if session else need_login(request)

        endpoint.__name__ = fn.__name__
        return endpoint

    async def web_file(request: Request, user_id: str) -> Response:
        p = request.path_params
        return _serve(*open_for_member(app.store, app.files, user_id, p["room_id"], p["file_id"]))

    async def report(request: Request, user_id: str) -> Response:
        from . import results  # here, because results imports this module

        p = request.path_params
        html = await anyio.to_thread.run_sync(
            results.report_html, app.store, app.files, user_id, p["room_id"], p["result_id"], p["n"]
        )
        headers = {
            "Content-Security-Policy": REPORT_CSP,
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        }
        return _Report(html, headers=headers)

    route("/r/{room_id}/files/{file_id}", ["GET"])(signed_in(web_file))
    route("/r/{room_id}/results/{result_id}/v/{n}/report", ["GET"])(signed_in(report))
