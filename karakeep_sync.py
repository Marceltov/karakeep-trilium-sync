# SPDX-License-Identifier: AGPL-3.0-or-later
#
# karakeep-trilium-sync — copy Karakeep bookmarks into Trilium notes.
# Copyright (C) 2026 Marcel Bruckner
#
# This program is free software: you can redistribute it and/or modify it under
# the terms of the GNU Affero General Public License as published by the Free
# Software Foundation, either version 3 of the License, or (at your option) any
# later version.
#
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License along
# with this program. If not, see <https://www.gnu.org/licenses/>.

"""Copy Karakeep bookmarks into Trilium as notes.

Every bookmark carrying KARAKEEP_TAG (or in KARAKEEP_LIST) becomes one text
note under the configured parent note, optionally in dated subfolders, holding
the article text Karakeep already crawled. The bookmark then gets
KARAKEEP_DONE_TAG. A #karakeepId label on the note makes a rerun idempotent even
if tagging the bookmark failed. All configuration is environment variables; see
Config.from_env and the README.
"""

import contextlib
import heapq
import hmac
import html
import itertools
import json
import logging
import os
import shlex
import signal
import sys
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

log = logging.getLogger("karakeep_sync")

PAGE_SIZE = 50
RETRY_AFTER = 60  # seconds before a failed run is tried again, e.g. Trilium still starting


# ---- Configuration ----

def parse_labels(spec: str) -> list[tuple[str, str]]:
    """'#a #b=c #d="e f"' -> [("a", ""), ("b", "c"), ("d", "e f")], Trilium's syntax."""
    labels = []
    for token in shlex.split(spec):
        if not token.startswith("#") or len(token) < 2:
            raise ValueError(f"label {token!r} must look like #name or #name=value")
        name, _, value = token[1:].partition("=")
        labels.append((name, value))
    return labels


def _required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ValueError(f"{name} is not set")
    return value


@dataclass
class Config:
    karakeep_addr: str = ""
    karakeep_key: str = ""
    tag: str = "trilium"                  # bookmarks with this tag are imported...
    list_name: str = ""                   # ...or, if set, the bookmarks in this list
    done_tag: str = "trilium-imported"    # set once imported; "" = don't tag
    trilium_url: str = "http://trilium:8080"
    trilium_token: str = ""
    parent_note: str = "root"             # note id the notes go under...
    parent_search: str = ""               # ...or the one note this search finds
    folder: str = ""                      # strftime path below the parent, e.g. %Y or %Y/%m
    folder_labels: str = ""               # labels for new folders; {name} = folder title
    note_labels: str = ""                 # extra labels on every imported note
    interval: int = 900                   # seconds between runs; 0 = run once
    karakeep_url: str = ""                # where people open Karakeep; "" = karakeep_addr
    webhook_url: str = ""                 # the URL Karakeep calls; "" = no webhook
    webhook_token: str = ""               # Karakeep sends it as a bearer token
    webhook_port: int = 8090
    webhook_bind: str = "0.0.0.0"

    @classmethod
    def from_env(cls) -> "Config":
        env = os.environ.get
        cfg = cls(
            karakeep_addr=_required_env("KARAKEEP_API_ADDR").rstrip("/"),
            karakeep_key=_required_env("KARAKEEP_API_KEY"),
            tag=env("KARAKEEP_TAG", cls.tag),
            list_name=env("KARAKEEP_LIST", ""),
            done_tag=env("KARAKEEP_DONE_TAG", cls.done_tag),
            trilium_url=env("TRILIUM_SERVER_URL", cls.trilium_url),
            trilium_token=_required_env("TRILIUM_ETAPI_TOKEN"),
            parent_note=env("TRILIUM_PARENT_NOTE", "") or cls.parent_note,
            parent_search=env("TRILIUM_PARENT_SEARCH", ""),
            folder=env("TRILIUM_FOLDER", "").strip("/"),
            folder_labels=env("TRILIUM_FOLDER_LABELS", ""),
            note_labels=env("TRILIUM_NOTE_LABELS", ""),
            karakeep_url=env("KARAKEEP_URL", "").rstrip("/"),
            webhook_url=env("WEBHOOK_URL", ""),
            webhook_token=env("WEBHOOK_TOKEN", ""),
            webhook_port=int(env("WEBHOOK_PORT", cls.webhook_port)),
            webhook_bind=env("WEBHOOK_BIND", cls.webhook_bind),
        )
        # the periodic run is only the fallback once Karakeep calls the sync
        cfg.interval = int(env("SYNC_INTERVAL", 3600 if cfg.webhook_url else cls.interval))
        cfg.karakeep_url = cfg.karakeep_url or cfg.karakeep_addr
        cfg.validate()
        return cfg

    def validate(self) -> None:
        if not self.list_name and not self.tag:
            raise ValueError("set KARAKEEP_TAG or KARAKEEP_LIST")
        parse_labels(self.note_labels)
        parse_labels(self.folder_labels)
        if self.webhook_url:
            if not self.webhook_token:
                raise ValueError("WEBHOOK_URL needs WEBHOOK_TOKEN")
            if len(self.webhook_token) > 100:
                raise ValueError("WEBHOOK_TOKEN is longer than Karakeep's 100 characters")
            if self.interval == 0:
                raise ValueError("SYNC_INTERVAL=0 runs once and exits; it can't serve WEBHOOK_URL")

    @property
    def etapi_url(self) -> str:
        url = self.trilium_url.rstrip("/")
        return url if url.endswith("/etapi") else f"{url}/etapi"


def karakeep_client(cfg: Config) -> httpx.Client:
    return httpx.Client(
        base_url=f"{cfg.karakeep_addr}/api/v1",
        headers={"Authorization": f"Bearer {cfg.karakeep_key}"},
        timeout=30,
    )


def trilium_client(cfg: Config) -> httpx.Client:
    return httpx.Client(
        base_url=cfg.etapi_url, headers={"Authorization": cfg.trilium_token}, timeout=30
    )


# ---- Karakeep side ----

def _paged(kk: httpx.Client, path: str, key: str, params: dict):
    cursor = None
    while True:
        page = kk.get(path, params={**params, **({"cursor": cursor} if cursor else {})})
        page = page.raise_for_status().json()
        yield from page[key]
        cursor = page.get("nextCursor")
        if not cursor:
            return


def find_tag_id(kk: httpx.Client, name: str) -> str | None:
    for tag in _paged(kk, "/tags", "tags", {"nameContains": name}):
        if tag["name"] == name:
            return tag["id"]
    return None


def find_list_id(kk: httpx.Client, name: str) -> str | None:
    lists = kk.get("/lists").raise_for_status().json()["lists"]
    return next((lst["id"] for lst in lists if lst["name"] == name), None)


def pending_bookmarks(kk: httpx.Client, cfg: Config):
    """The bookmarks to import, or None if the tag/list doesn't exist yet."""
    if cfg.list_name:
        list_id = find_list_id(kk, cfg.list_name)
        path = list_id and f"/lists/{list_id}/bookmarks"
    else:
        tag_id = find_tag_id(kk, cfg.tag)
        path = tag_id and f"/tags/{tag_id}/bookmarks"
    if not path:
        return None
    return _paged(kk, path, "bookmarks", {"includeContent": "true", "limit": PAGE_SIZE})


def mark_done(kk: httpx.Client, bookmark_id: str, done_tag: str) -> None:
    if not done_tag:
        return
    kk.post(
        f"/bookmarks/{bookmark_id}/tags", json={"tags": [{"tagName": done_tag}]}
    ).raise_for_status()


# ---- Bookmark -> note ----

def _day(timestamp: str | None) -> str:
    if not timestamp:
        return date.today().isoformat()
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00")).date().isoformat()


def _paragraphs(text: str) -> str:
    blocks = [b.strip() for b in text.replace("\r\n", "\n").split("\n\n") if b.strip()]
    return "".join(
        f"<p>{html.escape(b).replace(chr(10), '<br>')}</p>" for b in blocks
    )


_DROP_WITH_CONTENT = {"script", "style"}  # the parser always finds their end, even if unclosed
# Only the tag: what's inside is fallback content, and an unclosed one mustn't eat the article.
_DROP_TAG = {"iframe", "object", "noscript", "template", "embed", "link", "meta", "base", "frame"}


class _Sanitizer(HTMLParser):
    """Re-serializes HTML without scripts, styles, frames, on* handlers and javascript: URLs."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skipping: list[str] = []  # open elements whose content is dropped

    def _tag(self, tag, attrs, close=""):
        kept = []
        for name, value in attrs:
            plain = "".join((value or "").split()).lower()
            if name.startswith("on") or plain.startswith(("javascript:", "vbscript:")):
                continue
            kept.append(f" {name}" if value is None else f' {name}="{html.escape(value)}"')
        self.out.append(f"<{tag}{''.join(kept)}{close}>")

    def handle_starttag(self, tag, attrs):
        if self.skipping or tag in _DROP_WITH_CONTENT:
            if tag in _DROP_WITH_CONTENT:
                self.skipping.append(tag)
        elif tag not in _DROP_TAG:
            self._tag(tag, attrs)

    def handle_startendtag(self, tag, attrs):
        if not self.skipping and tag not in _DROP_TAG | _DROP_WITH_CONTENT:
            self._tag(tag, attrs, " /")

    def handle_endtag(self, tag):
        if self.skipping:
            if tag == self.skipping[-1]:
                self.skipping.pop()
        elif tag not in _DROP_TAG | _DROP_WITH_CONTENT:
            self.out.append(f"</{tag}>")

    def handle_data(self, data):
        if self.skipping:
            return
        if getattr(self, "cdata_elem", None) not in (None, "script", "style"):
            # Python 3.14+ reads iframe/noscript/... content as raw text: it is HTML,
            # and with an unclosed tag it is the rest of the article.
            self.out.append(sanitize_html(data))
        else:
            self.out.append(html.escape(data, quote=False))


def sanitize_html(markup: str) -> str:
    """Karakeep's article HTML, safe to store.

    Trilium stores ETAPI content as given (apps/server/src/etapi/notes.ts ->
    createNewNote); only its web client sanitizes when rendering, while share
    pages of old versions, exports and API readers such as trilium-mcp get it raw.
    """
    parser = _Sanitizer()
    parser.feed(markup)
    parser.close()
    return "".join(parser.out)


def _link(url: str) -> str:
    u = html.escape(url, quote=True)
    return f'<a href="{u}">{html.escape(url)}</a>'


def fetch_highlights(kk: httpx.Client, bookmark_id: str) -> list[dict]:
    resp = kk.get(f"/bookmarks/{bookmark_id}/highlights").raise_for_status()
    return sorted(resp.json()["highlights"], key=lambda h: h.get("startOffset") or 0)


def _extras(bookmark: dict, highlights) -> str:
    """Karakeep's AI summary and the bookmark's highlights, above the article."""
    out = []
    if bookmark.get("summary"):
        out.append(f"<h2>Summary (Karakeep AI)</h2>{_paragraphs(bookmark['summary'])}")
    if highlights:
        out.append("<h2>Highlights</h2>")
        for h in highlights:
            out.append(f"<blockquote><p>{html.escape(h.get('text') or '')}</p></blockquote>")
            if h.get("note"):
                out.append(_paragraphs(h["note"]))
    return "".join(out)


def render_note(
    bookmark: dict, highlights=(), karakeep_url: str = ""
) -> tuple[str, str, list[tuple[str, str]]] | None:
    """(title, html, labels) for a bookmark, or None if it isn't ready yet.

    A link whose crawl is still pending is retried on the next run. A link whose
    crawl produced no article becomes a note holding just the link.
    """
    content = bookmark.get("content") or {}
    kind = content.get("type")
    labels = [("karakeepId", bookmark["id"])]
    header = []
    if karakeep_url:
        view = f"{karakeep_url}/dashboard/preview/{bookmark['id']}"
        header.append(f"<p>Karakeep: {_link(view)}</p>")
    if bookmark.get("note"):
        header.append(
            f"<blockquote><p><strong>Note from the bookmark:</strong></p>"
            f"{_paragraphs(bookmark['note'])}</blockquote>"
        )

    if kind == "link":
        if content.get("crawlStatus") == "pending":
            return None
        url = content["url"]
        title = bookmark.get("title") or content.get("title") or url
        labels.append(("sourceUrl", url))
        meta = [f"Source: {_link(url)}"]
        for key, label in (("author", "Author"), ("publisher", "Publisher")):
            if content.get(key):
                meta.append(f"{label}: {html.escape(content[key])}")
        if content.get("datePublished"):
            meta.append(f"Published: {_day(content['datePublished'])}")
        header.append(f"<p>{'<br>'.join(meta)}</p>")
        header.append(_extras(bookmark, highlights))
        article = content.get("htmlContent")
        if article:
            labels += [
                ("fetchedOn", _day(content.get("crawledAt"))),
                ("fetchedVia", "karakeep"),
            ]
            return title, "".join(header) + "<hr>" + sanitize_html(article), labels
        return title, "".join(header), labels + [("fetchedVia", "link-only")]

    if kind == "text":
        text = content.get("text") or ""
        title = bookmark.get("title") or text.strip().split("\n", 1)[0][:80] or "Karakeep note"
        if content.get("sourceUrl"):
            labels.append(("sourceUrl", content["sourceUrl"]))
            header.append(f"<p>Source: {_link(content['sourceUrl'])}</p>")
        header.append(_extras(bookmark, highlights))
        return title, "".join(header) + _paragraphs(text), labels

    if kind == "asset":
        title = bookmark.get("title") or content.get("fileName") or "Karakeep asset"
        if content.get("sourceUrl"):
            labels.append(("sourceUrl", content["sourceUrl"]))
            header.append(f"<p>Source: {_link(content['sourceUrl'])}</p>")
        name = html.escape(content.get("fileName") or content.get("assetType") or "file")
        header.append(f"<p>Extracted text of {name} (the file itself stays in Karakeep).</p>")
        header.append(_extras(bookmark, highlights))
        labels += [("fetchedOn", _day(bookmark.get("createdAt"))), ("fetchedVia", "karakeep")]
        return title, "".join(header) + "<hr>" + _paragraphs(content.get("content") or ""), labels

    log.warning("bookmark %s has unsupported content type %r; skipped", bookmark["id"], kind)
    return None


# ---- Trilium side ----

def search(tr: httpx.Client, query: str, **params) -> list[dict]:
    resp = tr.get("/notes", params={"search": query, **params}).raise_for_status()
    return resp.json()["results"]


def resolve_parent(tr: httpx.Client, cfg: Config) -> str:
    if not cfg.parent_search:
        tr.get(f"/notes/{cfg.parent_note}").raise_for_status()  # fail early on a typo
        return cfg.parent_note
    found = search(tr, cfg.parent_search)
    if len(found) != 1:
        raise RuntimeError(
            f"TRILIUM_PARENT_SEARCH {cfg.parent_search!r} must find one note, found {len(found)}"
        )
    return found[0]["noteId"]


def add_label(tr: httpx.Client, note_id: str, name: str, value: str = "") -> None:
    tr.post(
        "/attributes", json={"noteId": note_id, "type": "label", "name": name, "value": value}
    ).raise_for_status()


def create_note(
    tr: httpx.Client, parent_id: str, title: str, content: str, labels=()
) -> str:
    """Create a text note with its labels; if a label can't be added, delete the note again.

    So no note lacks its #karakeepId (the next run would duplicate it) and no folder
    lacks its labels (it would be reused as it is).
    """
    resp = tr.post(
        "/create-note",
        json={"parentNoteId": parent_id, "title": title, "type": "text", "content": content},
    ).raise_for_status()
    note_id = resp.json()["note"]["noteId"]
    try:
        for name, value in labels:
            add_label(tr, note_id, name, value)
    except Exception:
        with contextlib.suppress(httpx.HTTPError):  # keep the label's error, not this one
            tr.delete(f"/notes/{note_id}").raise_for_status()
        raise
    return note_id


class Folders:
    """Finds or creates the TRILIUM_FOLDER path (e.g. 2026/10) below the parent.

    A folder is an existing child note with the folder's title; a missing one is
    created and given TRILIUM_FOLDER_LABELS. Lookups are cached for one run.
    """

    def __init__(self, tr: httpx.Client, cfg: Config, parent_id: str):
        self.tr, self.cfg, self.parent_id = tr, cfg, parent_id
        self._cache: dict[tuple[str, str], str] = {}

    def _child(self, parent_id: str, title: str) -> str:
        key = (parent_id, title)
        if key not in self._cache:
            parent = self.tr.get(f"/notes/{parent_id}").raise_for_status().json()
            for child_id in parent["childNoteIds"]:
                child = self.tr.get(f"/notes/{child_id}").raise_for_status().json()
                self._cache[(parent_id, child["title"])] = child_id
        if key not in self._cache:
            labels = [  # substituted after parsing, so a title may hold spaces or quotes
                (name.replace("{name}", title), value.replace("{name}", title))
                for name, value in parse_labels(self.cfg.folder_labels)
            ]
            note_id = create_note(self.tr, parent_id, title, "", labels)
            log.info("created folder %s (%s)", title, note_id)
            self._cache[key] = note_id
        return self._cache[key]

    def for_today(self) -> str:
        note_id = self.parent_id
        if self.cfg.folder:
            for title in date.today().strftime(self.cfg.folder).split("/"):
                note_id = self._child(note_id, title)
        return note_id


def already_imported(tr: httpx.Client, parent_id: str, bookmark_id: str) -> bool:
    found = search(
        tr, f'#karakeepId="{bookmark_id}"', ancestorNoteId=parent_id,
        includeArchivedNotes="true",  # an archived note is still imported
    )
    return bool(found)


# ---- One run ----

def import_bookmark(
    kk: httpx.Client, tr: httpx.Client, cfg: Config, parent_id: str, folders: "Folders",
    bookmark: dict,
) -> str | None:
    """Import one bookmark; return the new note's id, or None if there was nothing to do."""
    if cfg.done_tag and any(t["name"] == cfg.done_tag for t in bookmark.get("tags", [])):
        return None
    if already_imported(tr, parent_id, bookmark["id"]):
        mark_done(kk, bookmark["id"], cfg.done_tag)
        return None
    if (bookmark.get("content") or {}).get("crawlStatus") == "pending":
        return None  # retried on the next run
    rendered = render_note(bookmark, fetch_highlights(kk, bookmark["id"]), cfg.karakeep_url)
    if rendered is None:
        return None
    title, content, labels = rendered
    labels += parse_labels(cfg.note_labels)  # #karakeepId first
    note_id = create_note(tr, folders.for_today(), title, content, labels)
    mark_done(kk, bookmark["id"], cfg.done_tag)
    log.info("imported %r as %s", title, note_id)
    return note_id


def sync_once(kk: httpx.Client, tr: httpx.Client, cfg: Config) -> int:
    """Import every pending bookmark; return how many notes were created."""
    bookmarks = pending_bookmarks(kk, cfg)
    if bookmarks is None:
        what = f"list {cfg.list_name!r}" if cfg.list_name else f"tag {cfg.tag!r}"
        log.info("no Karakeep %s yet; nothing to import", what)
        return 0
    parent_id = resolve_parent(tr, cfg)
    folders = Folders(tr, cfg, parent_id)
    created = 0
    for bookmark in bookmarks:
        try:
            created += import_bookmark(kk, tr, cfg, parent_id, folders, bookmark) is not None
        except httpx.TransportError:
            raise  # Trilium or Karakeep unreachable: every bookmark would fail
        except Exception as exc:  # one odd bookmark mustn't stop the others
            log.error("import of %s failed: %r (the next run retries it)", bookmark.get("id"), exc)
    return created


def _wanted(kk: httpx.Client, cfg: Config, bookmark: dict) -> bool:
    """Whether the bookmark carries the tag or sits in the list the sync imports."""
    if cfg.list_name:
        list_id = find_list_id(kk, cfg.list_name)
        lists = kk.get(f"/bookmarks/{bookmark['id']}/lists").raise_for_status().json()["lists"]
        return list_id is not None and any(lst["id"] == list_id for lst in lists)
    return any(t["name"] == cfg.tag for t in bookmark.get("tags", []))


def import_by_id(
    kk: httpx.Client, tr: httpx.Client, cfg: Config, bookmark_id: str, wait_for_summary: bool
) -> str:
    """Import the bookmark a webhook named, under the same rules as a run.

    Returns "created", "skipped", "not ready" (crawl pending) or "summary pending".
    """
    resp = kk.get(f"/bookmarks/{bookmark_id}", params={"includeContent": "true"})
    if resp.status_code == 404:
        return "skipped"  # deleted since the call
    bookmark = resp.raise_for_status().json()
    if not _wanted(kk, cfg, bookmark):
        return "skipped"
    if cfg.done_tag and any(t["name"] == cfg.done_tag for t in bookmark.get("tags", [])):
        return "skipped"
    if wait_for_summary and bookmark.get("summarizationStatus") == "pending":
        return "summary pending"
    if (bookmark.get("content") or {}).get("crawlStatus") == "pending":
        return "not ready"  # its "crawled" call comes later
    parent_id = resolve_parent(tr, cfg)
    note_id = import_bookmark(kk, tr, cfg, parent_id, Folders(tr, cfg, parent_id), bookmark)
    return "created" if note_id else "skipped"


# ---- Webhooks ----

WEBHOOK_EVENTS = ["edited", "crawled", "ai tagged"]
MAX_BODY = 16384
SUMMARY_RETRIES = 10  # a pending AI summary is waited for this many times...
SUMMARY_DELAY = 60    # ...this many seconds apart, then the note is made without it


class Jobs:
    """Bookmark ids to import, each due at a time; safe across threads."""

    def __init__(self):
        self._heap: list = []
        self._seq = itertools.count()
        self._cond = threading.Condition()

    def put(self, bookmark_id: str, attempt: int = 0, delay: float = 0) -> None:
        """Queue a bookmark, unless it's queued already (one event per change is enough)."""
        with self._cond:
            if any(job[2] == bookmark_id for job in self._heap):
                return
            due = time.monotonic() + delay
            heapq.heappush(self._heap, (due, next(self._seq), bookmark_id, attempt))
            self._cond.notify()

    def next(self, timeout: float) -> tuple[str, int] | None:
        """The earliest due job, or None once timeout seconds pass without one."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                now = time.monotonic()
                if self._heap and self._heap[0][0] <= now:
                    _, _, bookmark_id, attempt = heapq.heappop(self._heap)
                    return bookmark_id, attempt
                if now >= deadline:
                    return None
                wake = min(deadline, self._heap[0][0]) if self._heap else deadline
                self._cond.wait(wake - now)


def make_server(cfg: Config, jobs: Jobs) -> ThreadingHTTPServer:
    """POST /webhook queues the bookmark Karakeep names; GET /health answers 200."""
    expected = f"Bearer {cfg.webhook_token}".encode()

    class Handler(BaseHTTPRequestHandler):
        timeout = 10  # a silent client can't hold a thread forever

        def _reply(self, code: int) -> None:
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            self._reply(200 if self.path == "/health" else 404)

        def _not_allowed(self):
            self._reply(405)

        do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _not_allowed

        def do_POST(self):
            if self.path != "/webhook":
                return self._reply(404)
            given = self.headers.get("Authorization", "").encode()
            if not hmac.compare_digest(given, expected):
                return self._reply(401)
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._reply(400)
            if length < 0:
                return self._reply(400)
            if length > MAX_BODY:
                self.close_connection = True
                return self._reply(413)
            try:
                body = json.loads(self.rfile.read(length))
            except ValueError:
                return self._reply(400)
            bookmark_id = body.get("bookmarkId") if isinstance(body, dict) else None
            if not isinstance(bookmark_id, str) or not bookmark_id:
                return self._reply(400)
            if body.get("operation") != "deleted":  # notes stay; see the docs
                jobs.put(bookmark_id)
                log.debug("queued %s (%s)", bookmark_id, body.get("operation"))
            self._reply(202)

        def log_message(self, format, *args):
            log.debug("webhook: " + format, *args)

    return ThreadingHTTPServer((cfg.webhook_bind, cfg.webhook_port), Handler)


def handle_job(
    kk: httpx.Client, tr: httpx.Client, cfg: Config, jobs: Jobs, bookmark_id: str, attempt: int
) -> None:
    try:
        outcome = import_by_id(kk, tr, cfg, bookmark_id, attempt < SUMMARY_RETRIES)
    except Exception as exc:  # anyone with the token can name a bookmark: never crash on one
        log.error("webhook import of %s failed: %r (the next run retries it)", bookmark_id, exc)
        return
    if outcome == "summary pending":
        jobs.put(bookmark_id, attempt + 1, SUMMARY_DELAY)
    log.info("webhook for %s: %s", bookmark_id, outcome)


def _trpc(kk: httpx.Client, cfg: Config, proc: str, payload=None) -> dict:
    # shortcut: Karakeep's internal tRPC API (no REST route for webhooks), may break on a Karakeep upgrade; switch when Karakeep adds REST
    url = f"{cfg.karakeep_addr}/api/trpc/webhooks.{proc}"
    resp = kk.post(url, json={"json": payload}) if payload is not None else kk.get(url)
    return resp.raise_for_status().json()["result"]["data"]["json"]


def register_webhook(kk: httpx.Client, cfg: Config) -> str:
    """Create or update this sync's webhook in Karakeep: "created", "updated" or "failed"."""
    try:
        hooks = _trpc(kk, cfg, "list")["webhooks"]
        mine = next((h for h in hooks if h["url"] == cfg.webhook_url), None)
        hook = {"events": WEBHOOK_EVENTS, "token": cfg.webhook_token}
        if mine:
            _trpc(kk, cfg, "update", {"webhookId": mine["id"], **hook})
            outcome = "updated"
        else:
            _trpc(kk, cfg, "create", {"url": cfg.webhook_url, **hook})
            outcome = "created"
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        log.warning(
            "could not register the webhook in Karakeep (%s); give the API key the "
            "'webhooks' scope, or add it by hand in Karakeep under Settings > Webhooks. "
            "Until then the periodic run imports.", exc,
        )
        return "failed"
    log.info("webhook %s in Karakeep: %s", outcome, cfg.webhook_url)
    return outcome


def main() -> None:
    # as PID 1 in a container SIGTERM is ignored without a handler, so Docker waits, then kills
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request is noise
    try:
        cfg = Config.from_env()
    except ValueError as exc:
        log.error("invalid configuration: %s", exc)
        sys.exit(2)
    with karakeep_client(cfg) as kk, trilium_client(cfg) as tr:
        jobs = None
        if cfg.webhook_url:
            jobs = Jobs()
            server = make_server(cfg, jobs)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            log.info("listening for webhooks on %s:%d", cfg.webhook_bind, cfg.webhook_port)
        registered = False
        while True:
            if jobs is not None and not registered:  # Karakeep may still be starting
                registered = register_webhook(kk, cfg) != "failed"
            wait = cfg.interval
            try:
                count = sync_once(kk, tr, cfg)
                log.info("run finished: %d new note(s)", count)
            except (httpx.HTTPError, RuntimeError) as exc:
                log.error("run failed: %s", exc)
                if cfg.interval == 0:
                    sys.exit(1)
                wait = min(cfg.interval, RETRY_AFTER)
            if cfg.interval == 0:
                return
            next_run = time.monotonic() + wait
            if jobs is None:
                time.sleep(wait)
                continue
            # one worker: webhook imports and runs never overlap
            while (left := next_run - time.monotonic()) > 0:
                job = jobs.next(left)
                if job:
                    handle_job(kk, tr, cfg, jobs, *job)


if __name__ == "__main__":
    main()
