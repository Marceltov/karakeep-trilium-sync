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

import html
import ipaddress
import logging
import mimetypes
import os
import re
import shlex
import socket
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import quote, unquote, urljoin, urlsplit

import httpx
import yt_dlp
from markdown_it import MarkdownIt

log = logging.getLogger("karakeep_sync")

PAGE_SIZE = 50

# Reddit serves crawlers a cookie/login wall (also for .json and old.reddit), so
# Karakeep's capture of a Reddit post is useless. Reddit's feeds and API are
# closed too, so posts come through sharp-search, which gets past the wall.
REDDIT_POST = re.compile(r"^https?://(?:[a-z]+\.)?reddit\.com/r/[^/]+/(?:comments|s)/", re.I)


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
    sharp_search_url: str = ""            # sharp-search's MCP endpoint, for Reddit posts
    max_video_mb: int = 50                # larger videos stay links; 0 = store none
    interval: int = 900                   # seconds between runs; 0 = run once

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
            sharp_search_url=env("SHARP_SEARCH_URL", "").strip(),
            max_video_mb=int(env("MAX_VIDEO_MB", cls.max_video_mb)),
            interval=int(env("SYNC_INTERVAL", cls.interval)),
        )
        cfg.validate()
        return cfg

    def validate(self) -> None:
        if not self.list_name and not self.tag:
            raise ValueError("set KARAKEEP_TAG or KARAKEEP_LIST")
        parse_labels(self.note_labels)
        parse_labels(self.folder_labels.replace("{name}", "x"))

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


# ---- Reddit, via sharp-search ----

class SharpSearchError(Exception):
    pass


# The fetch tool's text: the page wrapped in untrusted-web-content tags, and a
# trailer when the page continues in another chunk.
UNTRUSTED = re.compile(r"\A<untrusted-web-content>\n\n(.*)\n\n</untrusted-web-content>\Z", re.S)
CONTINUES = re.compile(r"\n\n\[Characters \d+-(\d+) of \d+\. Use offset=\d+ to continue\]\Z")
PAGE_HEADER = re.compile(r"\A(?:# .*\n)?\S+(?:\n\n|\Z)")  # "# title\nurl", already on the note
# shortcut: a guess; 27 posts fetched ~1.5 s apart drew Reddit's bot check. Tune if it still shows up.
PAUSE = 10  # seconds between two pages
MAX_CHUNKS = 10  # shortcut: a page over 10 chunks (400,000 characters) is cut off; raise if posts get that long


class SharpSearch:
    """Reads pages through sharp-search's fetch tool (github.com/Belluxx/sharp-search).

    A minimal MCP client over Streamable HTTP: initialize once, then tools/call.
    The server answers each POST with one JSON message. It refuses any Origin
    but localhost, so none is sent.
    """

    def __init__(self, url: str, transport: httpx.BaseTransport | None = None):
        self.url = url
        self.http = httpx.Client(timeout=120, transport=transport)
        self.session: str | None = None
        self.ids = 0
        self.ready = False
        self.last_fetch = None  # time.monotonic() of the last page, for PAUSE

    def _post(self, method: str, params: dict, notify: bool = False) -> dict:
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            self.ids += 1
            message["id"] = self.ids
        headers = {"Accept": "application/json, text/event-stream"}
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        resp = self.http.post(self.url, json=message, headers=headers).raise_for_status()
        self.session = resp.headers.get("mcp-session-id", self.session)
        if notify:
            return {}
        body = resp.json()
        if "error" in body:
            raise SharpSearchError(body["error"].get("message", "MCP error"))
        return body["result"]

    def _chunk(self, url: str, offset: int) -> str:
        if not self.ready:
            self._post("initialize", {
                "protocolVersion": "2025-11-25", "capabilities": {},
                "clientInfo": {"name": "karakeep-trilium-sync", "version": "1.0"},
            })
            self._post("notifications/initialized", {}, notify=True)
            self.ready = True
        result = self._post("tools/call", {"name": "fetch", "arguments": {"url": url, "offset": offset}})
        text = "".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")
        if result.get("isError"):
            raise SharpSearchError(text or "fetch failed")
        return text

    def fetch(self, url: str) -> str:
        """The page as Markdown, without sharp-search's wrapper and header."""
        if self.last_fetch is not None:
            time.sleep(max(0, self.last_fetch + PAUSE - time.monotonic()))
        self.last_fetch = time.monotonic()
        parts, offset = [], 0
        for _ in range(MAX_CHUNKS):
            text = self._chunk(url, offset)
            more = CONTINUES.search(text)
            body = text[: more.start()] if more else text
            if body.endswith("(the page has no text)"):
                raise SharpSearchError("fetch returned no page text")
            # Releases before upstream PR #5 send the page without the wrapper.
            page = UNTRUSTED.match(body)
            body = page.group(1) if page else body
            parts.append(body if offset else PAGE_HEADER.sub("", body, count=1))
            if not more:
                break
            offset = int(more.group(1))
        markdown = "".join(parts).strip()
        if not markdown:
            raise SharpSearchError("fetch returned no page text")
        return fix_markdown(markdown)


def fix_markdown(markdown: str) -> str:
    """Repairs lists and tables in sharp-search's Markdown.

    shortcut: works around https://github.com/Belluxx/sharp-search/issues/9; drop when fixed upstream.
    A list item comes out as "-", a blank line and its paragraph; a table as
    "| a | b" rows without the separator row and the closing pipe.
    """
    lines, out, fence, i = markdown.split("\n"), [], False, 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("```"):
            fence = not fence
        if not fence and line.strip() == "-":
            text = lines[i + 2] if i + 2 < len(lines) and not lines[i + 1].strip() else ""
            if text.strip() and not text.startswith(("-", "#", "|", "```")):
                if len(out) >= 2 and not out[-1] and out[-2].startswith("- "):
                    out.pop()  # keep consecutive items as one tight list
                out.append(f"- {text}")
                i += 3
            else:
                i += 1  # a "-" without a paragraph of its own is dropped
            continue
        if not fence and line.startswith("| "):
            rows = []
            while i < len(lines) and lines[i].startswith("| "):
                row = lines[i].rstrip()
                rows.append(row if row.endswith("|") else row + " |")
                i += 1
            out += [rows[0], "|" + " --- |" * (rows[0].count("|") - 1), *rows[1:]]
            continue
        out.append(line)
        i += 1
    return "\n".join(out)


def _blocks(markdown: str) -> list[str]:
    """The Markdown's blocks, split at blank lines outside code fences."""
    blocks, current, fence = [], [], False
    for line in markdown.split("\n"):
        if line.startswith("```"):
            fence = not fence
        if line.strip() or fence:
            current.append(line)
        elif current:
            blocks.append("\n".join(current))
            current = []
    if current:
        blocks.append("\n".join(current))
    return blocks


# shortcut: matches Reddit's page layout as of 2026-12; breaks when Reddit changes it.
SITE = r"(?:https://www\.reddit\.com)?"  # newer sharp-search releases make links absolute
SUBREDDIT = re.compile(rf"\[r/[^\]]+\]\({SITE}/r/[^)]+\)")
USER = re.compile(rf"\[\s*(?:u/)?([^\]]+?)\]\({SITE}/user/[^)]+\)")
AGE = re.compile(r"\d+\s*\w+ ago")
COMMENT_AGE = re.compile(r"(\[\d+\s*\w+ ago\]\([^)]+\))(?:\s+Edited\s.*)?")
FLAIR = re.compile(r"\[[^\]]*\]\([^)]*\?f=flair_name[^)]*\)")
NOISE = re.compile(
    r"\[[Mm]ore repl(?:y|ies)\]\([^)]*\)"  # links to load more replies
    r"|Top \d+% \w+"  # user flair such as "Top 1% Commenter"
    r"|Moderator Announcement.*"
    r"|Sorry, something went wrong when loading this video\.|View in app"
)
# Reddit's bot check, served instead of the post when it suspects a scraper.
CAPTCHA = re.compile(r"^# Prove your humanity$", re.M)
# Images that are page furniture, not the post's: avatars and icons, the broken-video placeholder,
# and a gallery's blurred backdrop (no alt text). A link left without text by dropping them goes too.
IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\s]*)\)[ \t]*")
FURNITURE = re.compile(r"[^\]]*\b(?:avatar|icon)|Media error|", re.I)
EMPTY_LINK = re.compile(r"\[\s*\]\([^)]*\)")
PREVIEW = re.compile(r"https://preview\.redd\.it/(?:[^/?)]*-v0-)?([^/?)]+)")
SORT_MENU = {"Best", "Top", "New", "Controversial", "Old", "Q&A", "Open comment sort options", "View More"}


def clean_reddit_markdown(markdown: str) -> str:
    """A Reddit page down to the post and its comments, without the site around them."""
    blocks = [b.strip() for b in _blocks(markdown)]
    title = next((i for i, b in enumerate(blocks) if b.startswith("# ")), None)
    if title is None:
        return markdown
    full = set(re.findall(r"!\[[^\]]*\]\(https://i\.redd\.it/([^/?)\s]+)", markdown))

    def furniture(m: re.Match) -> bool:
        preview = PREVIEW.match(m[2])  # a smaller copy of a full-size i.redd.it image on the page
        return bool(FURNITURE.fullmatch(m[1]) or "redditstatic.com/" in m[2]
                    or (preview and m[1] != "Video poster" and preview[1] in full))

    def strip(block: str, header: bool) -> str:
        block = IMAGE.sub(lambda m: "" if header or furniture(m) else m[0], block)
        return EMPTY_LINK.sub("", block).strip()

    blocks = [kept for i, b in enumerate(blocks) if (kept := strip(b, i < title))]
    title = next(i for i, b in enumerate(blocks) if b.startswith("# "))
    byline = [f"r/{b[3:b.index(']')]}" for b in blocks[:title] if SUBREDDIT.fullmatch(b)]
    byline += [f"u/{m[1]}" for b in blocks[:title] if (m := USER.fullmatch(b))]
    byline += [b for b in blocks[:title] if AGE.fullmatch(b)]
    out = ["# " + blocks[title][1:].strip(), " · ".join(byline)]
    rest = blocks[title + 1:]
    if rest and FLAIR.fullmatch(rest[0]):
        rest = rest[1:]
    skipping = None  # "ad", "login" or "automod": drop blocks until that part ends
    i = 0
    while i < len(rest):
        block, i = rest[i], i + 1
        author = USER.fullmatch(block)
        age = COMMENT_AGE.fullmatch(rest[i]) if author and i < len(rest) else None
        if skipping == "ad" and (author or block in SORT_MENU or block.startswith("#")):
            skipping = None
        if skipping == "login" and block.startswith("By continuing"):
            skipping = None
            continue
        if skipping == "automod" and age:
            skipping = None
        if skipping:
            continue
        if block.startswith("• [Ad]("):
            if out and USER.fullmatch(out[-1]):
                out.pop()  # the advertiser
            skipping = "ad"
        elif block == "Join the most real place on the internet":
            skipping = "login"
        elif age and author[1] == "AutoModerator":
            skipping, i = "automod", i + 1
        elif age:
            out.append(f"**{block}** · {age[1]}")
            i += 1
        elif re.fullmatch(r"#+\s*Comments Section", block):
            out.append("## Comments")
        elif not (
            NOISE.fullmatch(block)
            or "[Reddit, Inc. ©" in block  # the sidebar and footer links
            or all(line.removeprefix("- ").strip() in SORT_MENU for line in block.split("\n"))
        ):
            out.append(block)
    return "\n\n".join(b for b in out if b)


# Raw HTML in a page is escaped, and javascript:, data: and the like are no links.
MARKDOWN = MarkdownIt("commonmark", {"html": False}).enable("table")


def markdown_html(markdown: str, base_url: str) -> str:
    """Markdown as Trilium text-note HTML, with links made absolute against base_url."""
    tokens = MARKDOWN.parse(markdown)
    for token in tokens:
        for child in token.children or ():
            for attr in ("href", "src"):
                if child.attrGet(attr):
                    child.attrSet(attr, urljoin(base_url, child.attrGet(attr)))
    rendered = MARKDOWN.renderer.render(tokens, MARKDOWN.options, {})
    # Trilium's editor wraps tables in a figure and needs a language on code blocks.
    # With html off, these tags can only come from the renderer.
    return (
        rendered.replace("<table>", '<figure class="table"><table>')
        .replace("</table>", "</table></figure>")
        .replace("<pre><code>", '<pre><code class="language-text-plain">')
    )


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


def _link(url: str) -> str:
    u = html.escape(url, quote=True)
    return f'<a href="{u}">{html.escape(url)}</a>'


def render_note(
    bookmark: dict, reddit: SharpSearch | None = None
) -> tuple[str, str, list[tuple[str, str]]] | None:
    """(title, html, labels) for a bookmark, or None if it isn't ready yet.

    A link whose crawl is still pending is retried on the next run. A link whose
    crawl produced no article becomes a note holding just the link. A Reddit
    post is fetched through sharp-search instead of Karakeep's capture, which is
    a login wall; without sharp-search, or if its fetch fails, the post becomes a
    link-only note.
    """
    content = bookmark.get("content") or {}
    kind = content.get("type")
    labels = [("karakeepId", bookmark["id"])]
    header = []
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
        if REDDIT_POST.match(url):
            header.append(f"<p>{'<br>'.join(meta[:1])}</p>")  # Karakeep's author/publisher are the login wall's
            if reddit is None:
                return title, "".join(header), labels + [("fetchedVia", "link-only")]
            try:
                page = clean_reddit_markdown(reddit.fetch(url))
                if CAPTCHA.search(page):
                    raise SharpSearchError("Reddit served its bot check instead of the post")
                if title in ("Reddit", url) and page.startswith("# "):
                    title = page[2:].split("\n", 1)[0].strip()  # Karakeep only saw the login wall
                article = markdown_html(page, url)
            except (httpx.HTTPError, SharpSearchError, ValueError, KeyError) as exc:
                log.warning("Reddit post %s unavailable via sharp-search: %s", url, exc)
                return title, "".join(header), labels + [("fetchedVia", "link-only")]
            labels += [("fetchedOn", date.today().isoformat()), ("fetchedVia", "sharp-search")]
            return title, "".join(header) + "<hr>" + article, labels
        header.append(f"<p>{'<br>'.join(meta)}</p>")
        article = content.get("htmlContent")
        if article:
            labels += [
                ("fetchedOn", _day(content.get("crawledAt"))),
                ("fetchedVia", "karakeep"),
            ]
            return title, "".join(header) + "<hr>" + article, labels
        return title, "".join(header), labels + [("fetchedVia", "link-only")]

    if kind == "text":
        text = content.get("text") or ""
        title = bookmark.get("title") or text.strip().split("\n", 1)[0][:80] or "Karakeep note"
        if content.get("sourceUrl"):
            labels.append(("sourceUrl", content["sourceUrl"]))
            header.append(f"<p>Source: {_link(content['sourceUrl'])}</p>")
        return title, "".join(header) + _paragraphs(text), labels

    if kind == "asset":
        title = bookmark.get("title") or content.get("fileName") or "Karakeep asset"
        if content.get("sourceUrl"):
            labels.append(("sourceUrl", content["sourceUrl"]))
            header.append(f"<p>Source: {_link(content['sourceUrl'])}</p>")
        name = html.escape(content.get("fileName") or content.get("assetType") or "file")
        header.append(f"<p>Extracted text of {name} (the file itself stays in Karakeep).</p>")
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


def create_note(tr: httpx.Client, parent_id: str, title: str, content: str) -> str:
    resp = tr.post(
        "/create-note",
        json={"parentNoteId": parent_id, "title": title, "type": "text", "content": content},
    ).raise_for_status()
    return resp.json()["note"]["noteId"]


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
            note_id = create_note(self.tr, parent_id, title, "")
            labels = self.cfg.folder_labels.replace("{name}", title)
            for name, value in parse_labels(labels):
                add_label(self.tr, note_id, name, value)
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
    return bool(search(tr, f'#karakeepId="{bookmark_id}"', ancestorNoteId=parent_id))


# ---- Media: a new note's images and videos, copied into Trilium ----

class MediaError(Exception):
    pass


MAX_IMAGE_BYTES = 10 * 2**20
# Sites such as Wikimedia refuse clients that don't say who they are.
USER_AGENT = "karakeep-trilium-sync/1.0 (+https://github.com/Marceltov/karakeep-trilium-sync)"
MAX_REDIRECTS = 5
VIDEO_FILE = re.compile(r"\.(?:mp4|webm|mov)$", re.I)
VIDEO_STREAM = re.compile(r"\.(?:m3u8|mpd)$", re.I)
VIDEO_TAG = re.compile(r"<video\b([^>]*)>(.*?)</video>", re.I | re.S)
SOURCE_TAG = re.compile(r"<source\b[^>]*>", re.I)
LINK_TAG = re.compile(r"<a\b([^>]*)>.*?</a>", re.I | re.S)
IMG_TAG = re.compile(r"<img\b[^>]*>", re.I)


def _attr_re(name: str) -> re.Pattern:
    return re.compile(rf"""(\s{name}\s*=\s*)(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""", re.I)


SRC, HREF, POSTER, SRCSET = _attr_re("src"), _attr_re("href"), _attr_re("poster"), _attr_re("(?:srcset|sizes)")


def _attr(pattern: re.Pattern, tag: str) -> str | None:
    found = pattern.search(tag)
    return html.unescape(next(g for g in found.groups()[1:] if g is not None)) if found else None


def resolve(host: str) -> set[str]:
    return {info[4][0] for info in socket.getaddrinfo(host, None)}


def check_url(url: str) -> None:
    """Refuses anything but http(s) to a host whose every address is public.

    The URLs come from web pages and are fetched from inside the homelab.
    shortcut: the host is resolved again for the request, so DNS rebinding between the two
    lookups gets through; pin the checked address if that matters.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise MediaError("not an http(s) URL")
    try:
        addresses = [ipaddress.ip_address(a) for a in resolve(parts.hostname)]
    except (OSError, UnicodeError, ValueError) as exc:
        raise MediaError(f"cannot resolve {parts.hostname}: {exc}") from exc
    mapped = [getattr(a, "ipv4_mapped", None) or a for a in addresses]
    if not mapped or not all(a.is_global for a in mapped):
        raise MediaError(f"{parts.hostname} is not a public host")


def download(http: httpx.Client, url: str, limit: int, kind: str) -> tuple[bytes, str]:
    """(body, media type) of url, which must be of kind (e.g. "image/") and at most limit bytes.

    Redirects are followed by hand, so every hop passes check_url.
    """
    for _ in range(MAX_REDIRECTS + 1):
        check_url(url)
        with http.stream("GET", url) as resp:
            if resp.is_redirect:
                url = urljoin(url, resp.headers["location"])
                continue
            return _read(resp, limit, kind)
    raise MediaError("redirects too often")


def _read(resp: httpx.Response, limit: int, kind: str) -> tuple[bytes, str]:
    resp.raise_for_status()
    mime = resp.headers.get("content-type", "").split(";")[0].strip().lower()
    if not mime.startswith(kind):
        raise MediaError(f"is {mime or 'untyped'}, not {kind}*")
    data = bytearray()
    for chunk in resp.iter_bytes():
        data += chunk
        if len(data) > limit:  # Content-Length can lie
            raise MediaError(f"is over {limit // 2**20} MB")
    return bytes(data), mime


def _title(url: str, mime: str, fallback: str) -> str:
    segments = unquote(urlsplit(url).path).split("/")
    if VIDEO_STREAM.search(segments[-1]):  # a playlist's name says nothing; its folder may
        segments.pop()
    name = segments[-1][-100:] or fallback
    ext = mimetypes.guess_extension(mime) or ""
    return name if "." in name or not ext else name + ext


class Media:
    """Copies a new note's images and videos into attachments of the note.

    Images become image attachments the note shows; videos up to MAX_VIDEO_MB
    become file attachments, linked next to where the page had them. Whatever
    can't be stored stays a link to the original site.
    """

    def __init__(self, tr: httpx.Client, kk: httpx.Client | None, max_video_mb: int,
                 transport: httpx.BaseTransport | None = None):
        self.tr, self.kk = tr, kk
        self.video_limit = max_video_mb * 2**20
        self.http = httpx.Client(timeout=30, transport=transport,
                                 headers={"User-Agent": USER_AGENT})

    def _attach(self, note_id: str, role: str, mime: str, title: str, data: bytes) -> str:
        att = self.tr.post("/attachments", json={
            "ownerId": note_id, "role": role, "mime": mime, "title": title, "content": "",
        }).raise_for_status().json()
        self.tr.put(f"/attachments/{att['attachmentId']}/content", content=data,
                    headers={"Content-Type": "application/octet-stream"}).raise_for_status()
        return att["attachmentId"]

    def _yt_dlp(self, url: str) -> tuple[bytes, str]:
        """A stream (HLS, DASH) as one file, with yt-dlp and ffmpeg.

        yt-dlp's max_filesize doesn't stop a stream's fragments, so a progress hook enforces the cap.
        shortcut: yt-dlp fetches the manifest's segment URLs itself, unchecked; only the
        URL it is given passed check_url.
        """
        def cap(progress: dict) -> None:
            if (progress.get("downloaded_bytes") or 0) > self.video_limit:
                raise MediaError(f"is over {self.video_limit // 2**20} MB")

        with tempfile.TemporaryDirectory() as tmp:
            options = {
                "quiet": True, "no_warnings": True, "noprogress": True, "noplaylist": True,
                "cachedir": False, "allowed_extractors": ["generic"], "socket_timeout": 30,
                "max_filesize": self.video_limit, "format_sort": ["res:720"], "merge_output_format": "mp4",
                "outtmpl": os.path.join(tmp, "video.%(ext)s"), "progress_hooks": [cap],
            }
            try:
                with yt_dlp.YoutubeDL(options) as ydl:
                    ydl.download([url])
            except yt_dlp.utils.YoutubeDLError as exc:
                raise MediaError(str(exc).removeprefix("ERROR: ")[-300:]) from exc
            files = [f for f in os.listdir(tmp) if not f.endswith(".part")]
            if len(files) != 1:
                raise MediaError("over the size limit or no video")
            path = os.path.join(tmp, files[0])
            if os.path.getsize(path) > self.video_limit:  # video and audio are each capped, not their sum
                raise MediaError(f"is over {self.video_limit // 2**20} MB")
            with open(path, "rb") as f:
                return f.read(), mimetypes.guess_type(path)[0] or "video/mp4"

    def _karakeep(self, asset: dict) -> tuple[bytes, str]:
        """A video Karakeep downloaded for the bookmark. Karakeep is trusted, so its redirects are too."""
        if (asset.get("size") or 0) > self.video_limit:
            raise MediaError(f"is over {self.video_limit // 2**20} MB")
        with self.kk.stream("GET", f"/assets/{asset['id']}", follow_redirects=True) as resp:
            return _read(resp, self.video_limit, "video/")

    def _video(self, url: str) -> tuple[bytes, str]:
        parts = urlsplit(url)
        if parts.hostname == "v.redd.it" and not VIDEO_STREAM.search(parts.path):
            # shortcut: Reddit's playlist path as of 2026-12, the one yt-dlp falls back to too.
            url = f"https://v.redd.it/{parts.path.strip('/').split('/')[0]}/DASHPlaylist.mpd"
        check_url(url)
        if VIDEO_STREAM.search(urlsplit(url).path):
            return self._yt_dlp(url)
        return download(self.http, url, self.video_limit, "video/")

    def store(self, note_id: str, content: str, bookmark: dict) -> str:
        """content with its media stored as attachments of note_id."""
        base = (bookmark.get("content") or {}).get("url") or ""
        saved: dict[str, tuple[str, str] | None] = {}  # url -> (attachmentId, title), None if it failed

        def save(url: str, fetch, role: str, fallback: str, name: str = "") -> tuple[str, str] | None:
            url = urljoin(base, url)
            if url not in saved:
                saved[url] = None
                try:
                    data, mime = fetch(url)
                    title = name or _title(url, mime, fallback)
                    saved[url] = self._attach(note_id, role, mime, title, data), title
                except (httpx.HTTPError, MediaError, OSError) as exc:
                    log.warning("note %s: %s %s stays a link: %s", note_id, fallback, url, exc)
            return saved[url]

        def ref(found: tuple[str, str]) -> str:
            href = html.escape(f"#root/{note_id}?viewMode=attachments&attachmentId={found[0]}")
            return f'<a class="reference-link" href="{href}">{html.escape(found[1])}</a>'

        def image(url: str) -> tuple[bytes, str]:
            data, mime = download(self.http, url, MAX_IMAGE_BYTES, "image/")
            if mime == "image/svg+xml":  # could run script in Trilium's origin
                raise MediaError("SVG is not stored")
            return data, mime

        def is_video_link(url: str) -> bool:
            parts = urlsplit(url)
            return parts.hostname == "v.redd.it" or bool(VIDEO_FILE.search(parts.path) or VIDEO_STREAM.search(parts.path))

        def video_link(m: re.Match) -> str:
            href = _attr(HREF, m[1])
            found = href and is_video_link(urljoin(base, href)) and save(href, self._video, "file", "video")
            return f"{m[0]} {ref(found)}" if found else m[0]

        def video_tag(m: re.Match) -> str:
            srcs = [s for s in [_attr(SRC, m[1])] + [_attr(SRC, t) for t in SOURCE_TAG.findall(m[2])] if s]
            if not srcs:
                return m[0]
            poster = _attr(POSTER, m[1])
            out = f'<img src="{html.escape(poster)}">' if poster else ""
            found = next(filter(None, (save(s, self._video, "file", "video") for s in srcs)), None)
            original = f'<a href="{html.escape(urljoin(base, srcs[0]))}">Video</a>'
            return out + f"<p>{original} {ref(found)}</p>" if found else out + f"<p>{original}</p>"

        def img_tag(m: re.Match) -> str:
            src = _attr(SRC, m[0])
            found = src and save(src, image, "image", "image")
            if not found:
                return m[0]
            new = html.escape(f"api/attachments/{found[0]}/image/{quote(found[1], safe='')}")
            return SRCSET.sub("", SRC.sub(lambda a: f'{a[1]}"{new}"', m[0], count=1))

        if self.video_limit:
            content = LINK_TAG.sub(video_link, content)
            content = VIDEO_TAG.sub(video_tag, content)  # Trilium's editor drops <video>, so it becomes links
        content = IMG_TAG.sub(img_tag, content)
        for asset in bookmark.get("assets") or ():
            if asset.get("assetType") == "video" and self.video_limit and self.kk is not None:
                found = save(f"karakeep:{asset['id']}", lambda _, a=asset: self._karakeep(a), "file", "video",
                             asset.get("fileName") or "video.mp4")
                if found:
                    para = f"<p>Video, saved by Karakeep: {ref(found)}</p>"
                    content = content.replace("<hr>", para + "<hr>", 1) if "<hr>" in content else content + para
        return content


# ---- One run ----

def sync_once(
    kk: httpx.Client, tr: httpx.Client, cfg: Config, reddit: SharpSearch | None = None,
    media: Media | None = None,
) -> int:
    """Import every pending bookmark; return how many notes were created."""
    bookmarks = pending_bookmarks(kk, cfg)
    if bookmarks is None:
        what = f"list {cfg.list_name!r}" if cfg.list_name else f"tag {cfg.tag!r}"
        log.info("no Karakeep %s yet; nothing to import", what)
        return 0
    parent_id = resolve_parent(tr, cfg)
    folders = Folders(tr, cfg, parent_id)
    extra_labels = parse_labels(cfg.note_labels)
    created = 0
    for bookmark in bookmarks:
        if cfg.done_tag and any(t["name"] == cfg.done_tag for t in bookmark.get("tags", [])):
            continue
        if already_imported(tr, parent_id, bookmark["id"]):
            mark_done(kk, bookmark["id"], cfg.done_tag)
            continue
        rendered = render_note(bookmark, reddit)
        if rendered is None:
            continue
        title, content, labels = rendered
        note_id = create_note(tr, folders.for_today(), title, content)
        for name, value in labels + extra_labels:
            add_label(tr, note_id, name, value)
        if media is not None:
            try:  # media never fails an import: the note keeps its links instead
                stored = media.store(note_id, content, bookmark)
                if stored != content:
                    tr.put(f"/notes/{note_id}/content", content=stored,
                           headers={"Content-Type": "text/plain"}).raise_for_status()
            except Exception as exc:
                log.warning("note %s keeps its media as links: %s", note_id, exc)
        mark_done(kk, bookmark["id"], cfg.done_tag)
        created += 1
        log.info("imported %r as %s", title, note_id)
    return created


def main() -> None:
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
    reddit = SharpSearch(cfg.sharp_search_url) if cfg.sharp_search_url else None
    with karakeep_client(cfg) as kk, trilium_client(cfg) as tr:
        media = Media(tr, kk, cfg.max_video_mb)
        while True:
            try:
                count = sync_once(kk, tr, cfg, reddit, media)
                log.info("run finished: %d new note(s)", count)
            except (httpx.HTTPError, RuntimeError) as exc:
                log.error("run failed: %s", exc)
                if cfg.interval == 0:
                    sys.exit(1)
            if cfg.interval == 0:
                return
            time.sleep(cfg.interval)


if __name__ == "__main__":
    main()
