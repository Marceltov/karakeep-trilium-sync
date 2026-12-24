"""karakeep_sync against in-memory fakes of the Karakeep and Trilium APIs."""

import json
from datetime import date
from pathlib import Path

import httpx
import pytest

import karakeep_sync as ks

PARENT = "srcRoot"
YEAR = str(date.today().year)
MONTH = date.today().strftime("%m")


def link_bookmark(bid, **content):
    return {
        "id": bid,
        "title": None,
        "note": None,
        "tags": [{"id": "t-wiki", "name": "wiki", "attachedBy": "human"}],
        "createdAt": "2026-10-01T08:00:00.000Z",
        "content": {
            "type": "link",
            "url": f"https://example.com/{bid}",
            "title": f"Article {bid}",
            "crawlStatus": "success",
            "crawledAt": "2026-10-02T09:30:00.000Z",
            "htmlContent": f"<p>Body of {bid}</p>",
            **content,
        },
    }


class FakeKarakeep:
    def __init__(self, bookmarks, tags=("wiki",), lists=()):
        self.bookmarks = bookmarks
        self.tags = [{"id": f"t-{n}", "name": n} for n in tags]
        self.lists = [{"id": f"l-{n}", "name": n} for n in lists]
        self.attached = []
        self.assets = {}  # asset id -> bytes

    def _page(self, request):
        if request.url.params.get("cursor") == "p2":
            return httpx.Response(200, json={"bookmarks": self.bookmarks[1:], "nextCursor": None})
        return httpx.Response(200, json={"bookmarks": self.bookmarks[:1], "nextCursor": "p2"})

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer kk-key"
        path = request.url.path.removeprefix("/api/v1")
        if path == "/tags":
            needle = request.url.params["nameContains"]
            return httpx.Response(200, json={
                "tags": [t for t in self.tags if needle in t["name"]], "nextCursor": None,
            })
        if path == "/lists":
            return httpx.Response(200, json={"lists": self.lists})
        if path in ("/tags/t-wiki/bookmarks", "/lists/l-reading/bookmarks"):
            return self._page(request)
        if path.startswith("/assets/") and path[8:] in self.assets:
            return httpx.Response(200, headers={"content-type": "video/mp4"}, content=self.assets[path[8:]])
        if request.method == "POST" and path.endswith("/tags"):
            bid = path.split("/")[2]
            self.attached.append((bid, json.loads(request.content)["tags"][0]["tagName"]))
            return httpx.Response(200, json={"attached": []})
        return httpx.Response(404)


class FakeTrilium:
    def __init__(self, with_year=True):
        self.notes = {
            "root": {"title": "root", "parent": None, "labels": [], "content": ""},
            PARENT: {"title": "Sources", "parent": "root", "labels": [("llmWikiPart", "sources")], "content": ""},
        }
        if with_year:
            self.notes["year1"] = {"title": YEAR, "parent": PARENT, "labels": [("wikiSourceGroup", YEAR)], "content": ""}
        self.counter = 0
        self.attachments = {}  # attachmentId -> {"ownerId", "role", "mime", "title", "content"}
        self.fail_attachments = False

    def _matches(self, query, labels):
        name, _, value = query.lstrip("#").partition("=")
        return (name, value.strip('"')) in labels

    def _ancestors(self, nid):
        while nid:
            yield nid
            nid = self.notes[nid]["parent"]

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "etapi-token"
        path = request.url.path.removeprefix("/etapi")
        if path == "/notes":
            under = request.url.params.get("ancestorNoteId")
            hits = [
                {"noteId": nid, "parentNoteIds": [n["parent"]]}
                for nid, n in self.notes.items()
                if self._matches(request.url.params["search"], n["labels"])
                and (under is None or under in list(self._ancestors(nid))[1:])
            ]
            return httpx.Response(200, json={"results": hits})
        if request.method == "GET" and path.startswith("/notes/"):
            nid = path.split("/")[2]
            if nid not in self.notes:
                return httpx.Response(404, json={"message": "not found"})
            children = [c for c, n in self.notes.items() if n["parent"] == nid]
            return httpx.Response(200, json={"noteId": nid, "title": self.notes[nid]["title"], "childNoteIds": children})
        if request.method == "PUT" and path.endswith("/content"):
            kind, eid = path.split("/")[1:3]
            if kind == "attachments":
                assert request.headers["content-type"] == "application/octet-stream"
                self.attachments[eid]["content"] = request.content
            else:
                assert request.headers["content-type"] == "text/plain"
                self.notes[eid]["content"] = request.content.decode()
            return httpx.Response(204)
        body = json.loads(request.content)
        if path == "/attachments":
            if self.fail_attachments:
                return httpx.Response(500, json={"message": "disk full"})
            assert body["ownerId"] in self.notes
            aid = f"att{len(self.attachments) + 1}"
            self.attachments[aid] = body
            return httpx.Response(201, json={"attachmentId": aid, **body})
        if path == "/create-note":
            self.counter += 1
            nid = f"new{self.counter}"
            self.notes[nid] = {"title": body["title"], "parent": body["parentNoteId"], "labels": [], "content": body["content"]}
            return httpx.Response(201, json={"note": {"noteId": nid}})
        if path == "/attributes":
            self.notes[body["noteId"]]["labels"].append((body["name"], body["value"]))
            return httpx.Response(201, json={})
        return httpx.Response(404)

    def created(self):
        return {nid: n for nid, n in self.notes.items() if nid.startswith("new")}

    def titled(self, title):
        return next(n for n in self.notes.values() if n["title"] == title)


WIKI = dict(
    tag="wiki", done_tag="wiki-imported", parent_search="#llmWikiPart=sources", folder="%Y",
    folder_labels='#wikiSourceGroup={name} #iconClass="bx bx-folder"',
)


def run(kk_fake, tr_fake, web=None, **overrides):
    """One sync; with web (a handler for the sites' media), images and videos are stored too."""
    cfg = ks.Config(**{**WIKI, **overrides})
    cfg.validate()
    kk = httpx.Client(base_url="http://kk/api/v1", headers={"Authorization": "Bearer kk-key"},
                      transport=httpx.MockTransport(kk_fake.handler))
    tr = httpx.Client(base_url="http://trilium/etapi", headers={"Authorization": "etapi-token"},
                      transport=httpx.MockTransport(tr_fake.handler))
    media = web and ks.Media(tr, kk, cfg.max_video_mb, httpx.MockTransport(web))
    return ks.sync_once(kk, tr, cfg, media=media)


def test_imports_link_bookmarks_across_pages_into_year_folder():
    kk = FakeKarakeep([link_bookmark("b1"), link_bookmark("b2")])
    tr = FakeTrilium()
    assert run(kk, tr) == 2
    notes = tr.created()
    assert {n["title"] for n in notes.values()} == {"Article b1", "Article b2"}
    note = tr.titled("Article b1")
    assert note["parent"] == "year1"
    assert "<p>Body of b1</p>" in note["content"]
    assert 'href="https://example.com/b1"' in note["content"]
    assert ("karakeepId", "b1") in note["labels"]
    assert ("sourceUrl", "https://example.com/b1") in note["labels"]
    assert ("fetchedOn", "2026-10-02") in note["labels"]
    assert ("fetchedVia", "karakeep") in note["labels"]
    assert sorted(kk.attached) == [("b1", "wiki-imported"), ("b2", "wiki-imported")]


def test_rerun_is_idempotent():
    kk = FakeKarakeep([link_bookmark("b1")])
    tr = FakeTrilium()
    run(kk, tr)
    kk.attached.clear()
    assert run(kk, tr) == 0
    assert len(tr.created()) == 1
    # Already in Trilium but not yet tagged in Karakeep: tag it, don't duplicate.
    assert kk.attached == [("b1", "wiki-imported")]


def test_skips_bookmarks_already_tagged_done():
    bm = link_bookmark("b1")
    bm["tags"].append({"id": "t-done", "name": "wiki-imported", "attachedBy": "human"})
    kk = FakeKarakeep([bm])
    tr = FakeTrilium()
    assert run(kk, tr) == 0
    assert kk.attached == []


def test_empty_done_tag_tags_nothing_and_still_imports_once():
    kk = FakeKarakeep([link_bookmark("b1")])
    tr = FakeTrilium()
    assert run(kk, tr, done_tag="") == 1
    assert run(kk, tr, done_tag="") == 0
    assert kk.attached == []


def test_pending_crawl_waits_for_next_run():
    kk = FakeKarakeep([link_bookmark("b1", crawlStatus="pending", htmlContent=None)])
    tr = FakeTrilium()
    assert run(kk, tr) == 0
    assert kk.attached == []


def test_failed_crawl_becomes_link_only_note():
    kk = FakeKarakeep([link_bookmark("b1", crawlStatus="failure", htmlContent=None)])
    tr = FakeTrilium()
    assert run(kk, tr) == 1
    (note,) = tr.created().values()
    assert 'href="https://example.com/b1"' in note["content"]
    assert ("fetchedVia", "link-only") in note["labels"]


def test_creates_folder_with_its_labels_when_missing():
    kk = FakeKarakeep([link_bookmark("b1")])
    tr = FakeTrilium(with_year=False)
    run(kk, tr)
    folder = tr.titled(YEAR)
    assert folder["parent"] == PARENT
    assert folder["labels"] == [("wikiSourceGroup", YEAR), ("iconClass", "bx bx-folder")]
    assert tr.notes[tr.titled("Article b1")["parent"]] is folder


def test_nested_folder_path_reuses_existing_levels():
    kk = FakeKarakeep([link_bookmark("b1"), link_bookmark("b2")])
    tr = FakeTrilium()
    run(kk, tr, folder="%Y/%m", folder_labels="")
    months = [nid for nid, n in tr.created().items() if n["title"] == MONTH]
    assert len(months) == 1 and tr.notes[months[0]]["parent"] == "year1"
    assert tr.titled("Article b2")["parent"] == months[0]


def test_defaults_put_notes_under_root_without_folders():
    kk = FakeKarakeep([link_bookmark("b1")])
    tr = FakeTrilium()
    run(kk, tr, parent_search="", folder="")
    assert tr.titled("Article b1")["parent"] == "root"


def test_parent_note_id_and_extra_labels():
    kk = FakeKarakeep([link_bookmark("b1")])
    tr = FakeTrilium()
    run(kk, tr, parent_search="", parent_note=PARENT, folder="", note_labels='#unread #from="karakeep app"')
    note = tr.titled("Article b1")
    assert note["parent"] == PARENT
    assert note["labels"][-2:] == [("unread", ""), ("from", "karakeep app")]


def test_unknown_parent_note_fails_the_run():
    kk = FakeKarakeep([link_bookmark("b1")])
    with pytest.raises(httpx.HTTPStatusError):
        run(kk, FakeTrilium(), parent_search="", parent_note="typo")


def test_imports_from_a_list_instead_of_a_tag():
    kk = FakeKarakeep([link_bookmark("b1")], tags=(), lists=("reading",))
    tr = FakeTrilium()
    assert run(kk, tr, list_name="reading") == 1


def test_missing_tag_is_a_no_op():
    kk = FakeKarakeep([link_bookmark("b1")], tags=("other",))
    tr = FakeTrilium()
    assert run(kk, tr) == 0
    assert tr.created() == {}


def test_parent_search_must_be_unique():
    tr = FakeTrilium()
    tr.notes["dup"] = {"title": "Sources 2", "parent": "root", "labels": [("llmWikiPart", "sources")], "content": ""}
    kk = FakeKarakeep([link_bookmark("b1")])
    with pytest.raises(RuntimeError, match="found 2"):
        run(kk, tr)


def test_config_from_env(monkeypatch):
    for k, v in {
        "KARAKEEP_API_ADDR": "https://kk.example/", "KARAKEEP_API_KEY": "k",
        "TRILIUM_ETAPI_TOKEN": "t", "TRILIUM_SERVER_URL": "http://tr:8080",
        "TRILIUM_FOLDER": "/%Y/", "SHARP_SEARCH_URL": "http://sharp-search:8080/mcp", "SYNC_INTERVAL": "0",
        "MAX_VIDEO_MB": "20",
    }.items():
        monkeypatch.setenv(k, v)
    cfg = ks.Config.from_env()
    assert cfg.karakeep_addr == "https://kk.example"
    assert cfg.etapi_url == "http://tr:8080/etapi"
    assert (cfg.tag, cfg.done_tag, cfg.parent_note) == ("trilium", "trilium-imported", "root")
    assert cfg.folder == "%Y" and cfg.sharp_search_url == "http://sharp-search:8080/mcp" and cfg.interval == 0
    assert cfg.max_video_mb == 20


@pytest.mark.parametrize("env", [
    {"KARAKEEP_API_KEY": ""}, {"TRILIUM_NOTE_LABELS": "unread"},
])
def test_bad_config_is_rejected(monkeypatch, env):
    base = {"KARAKEEP_API_ADDR": "https://kk", "KARAKEEP_API_KEY": "k", "TRILIUM_ETAPI_TOKEN": "t"}
    for k, v in {**base, **env}.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(ValueError):
        ks.Config.from_env()


def test_text_bookmark_is_escaped():
    bm = {"id": "t1", "title": None, "note": "why I saved it", "tags": [],
          "content": {"type": "text", "text": "First line <b>\n\nSecond para"}}
    title, content, labels = ks.render_note(bm)
    assert title == "First line <b>"
    assert "&lt;b&gt;" in content and "<p>Second para</p>" in content
    assert "why I saved it" in content
    assert labels == [("karakeepId", "t1")]


def test_asset_bookmark_uses_extracted_text():
    bm = {"id": "a1", "title": None, "note": None, "tags": [], "createdAt": "2026-09-01T00:00:00Z",
          "content": {"type": "asset", "assetType": "pdf", "assetId": "x", "fileName": "paper.pdf",
                      "content": "Extracted text"}}
    title, content, labels = ks.render_note(bm)
    assert title == "paper.pdf"
    assert "<p>Extracted text</p>" in content
    assert ("fetchedOn", "2026-09-01") in labels


def test_unknown_content_type_skipped():
    assert ks.render_note({"id": "u1", "content": {"type": "unknown"}}) is None


POST_URL = "https://www.reddit.com/r/selfhosted/comments/abc123/a_post/"


def wrapped(text):
    return f"<untrusted-web-content>\n\n{text}\n\n</untrusted-web-content>"


class FakeSharpSearch:
    """sharp-search's MCP endpoint: one JSON answer per POST, refuses foreign origins."""

    def __init__(self, chunks):
        self.chunks = chunks  # offset -> tool result text, or an exception to raise
        self.calls = []

    def handler(self, request):
        assert request.url.path == "/mcp" and "origin" not in request.headers
        message = json.loads(request.content)
        method = message["method"]
        self.calls.append(method)
        if method == "notifications/initialized":
            return httpx.Response(202)
        if method == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": {}})
        args = message["params"]["arguments"]
        assert message["params"]["name"] == "fetch" and args["url"] == POST_URL
        chunk = self.chunks[args.get("offset", 0)]
        if isinstance(chunk, Exception):
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": {
                "content": [{"type": "text", "text": str(chunk)}], "isError": True}})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": message["id"], "result": {
            "content": [{"type": "text", "text": chunk}]}})

    def client(self):
        return ks.SharpSearch("http://sharp-search:8080/mcp", httpx.MockTransport(self.handler))


def reddit_bookmark(url=POST_URL):
    return link_bookmark("r1", url=url, title="A post", author="Log In", publisher="Log In",
                         htmlContent="<p>Let us know your cookie preferences</p>")


def test_reddit_post_comes_from_sharp_search():
    fake = FakeSharpSearch({0: wrapped(f"# A post : selfhosted\n{POST_URL}\n\nPost **body** & more\n\nA comment")})
    title, content, labels = ks.render_note(reddit_bookmark(), fake.client())
    assert fake.calls == ["initialize", "notifications/initialized", "tools/call"]
    assert "cookie preferences" not in content and "Log In" not in content
    assert "A post : selfhosted" not in content  # sharp-search's header is dropped; the note has title and link
    assert content.endswith("<hr><p>Post <strong>body</strong> &amp; more</p>\n<p>A comment</p>\n")
    assert ("fetchedVia", "sharp-search") in labels and ("sourceUrl", POST_URL) in labels


def test_long_reddit_post_is_fetched_in_chunks_and_initialized_once(monkeypatch):
    monkeypatch.setattr(ks, "PAUSE", 0)
    fake = FakeSharpSearch({
        0: wrapped(f"# A post\n{POST_URL}\n\nFirst part ") + "\n\n[Characters 0-40000 of 50000. Use offset=40000 to continue]",
        40000: wrapped("second part"),
    })
    client = fake.client()
    _, content, _ = ks.render_note(reddit_bookmark(), client)
    assert "<p>First part second part</p>" in content
    ks.render_note(reddit_bookmark(), client)
    assert fake.calls.count("initialize") == 1


@pytest.mark.parametrize("chunk", [
    RuntimeError("Reddit blocked the request"),
    wrapped(f"# A post\n{POST_URL}") + "\n\n(the page has no text)",
    f"# A post\n{POST_URL}\n\n(the page has no text)",
])
def test_failed_reddit_fetch_becomes_link_only_note(chunk):
    _, content, labels = ks.render_note(reddit_bookmark(), FakeSharpSearch({0: chunk}).client())
    assert "<hr>" not in content and POST_URL in content and "Log In" not in content
    assert [v for n, v in labels if n == "fetchedVia"] == ["link-only"]


def test_reddit_post_without_wrapper_from_older_sharp_search():
    fake = FakeSharpSearch({0: f"# A post\n{POST_URL}\n\nPost body"})
    _, content, labels = ks.render_note(reddit_bookmark(), fake.client())
    assert content.endswith("<hr><p>Post body</p>\n")
    assert ("fetchedVia", "sharp-search") in labels


def test_unreachable_sharp_search_becomes_link_only_note():
    def down(request):
        raise httpx.ConnectError("connection refused")

    client = ks.SharpSearch("http://sharp-search:8080/mcp", httpx.MockTransport(down))
    _, content, labels = ks.render_note(reddit_bookmark(), client)
    assert "<hr>" not in content and POST_URL in content and ("fetchedVia", "link-only") in labels


def test_reddit_without_sharp_search_is_a_link_only_note():
    _, content, labels = ks.render_note(reddit_bookmark("https://www.reddit.com/r/x/s/clJwh8lJvL"), None)
    assert "cookie preferences" not in content and "/r/x/s/clJwh8lJvL" in content
    assert [v for n, v in labels if n == "fetchedVia"] == ["link-only"]


def test_markdown_becomes_trilium_html():
    out = ks.markdown_html(
        "**bold** [sub](/r/hermesagent/) [ext](https://example.com/a)\n\n- one\n- two\n\n"
        "| a | b |\n|---|---|\n| 1 | 2 |\n\n```\ncode\n```\n",
        "https://www.reddit.com/r/hermesagent/s/Q3gyCdSvZW",
    )
    assert "<strong>bold</strong>" in out
    assert '<a href="https://www.reddit.com/r/hermesagent/">sub</a>' in out
    assert '<a href="https://example.com/a">ext</a>' in out
    assert "<ul>\n<li>one</li>\n<li>two</li>\n</ul>" in out
    assert '<figure class="table"><table>' in out and "</table></figure>" in out
    assert '<pre><code class="language-text-plain">code\n</code></pre>' in out


def test_markdown_from_the_page_cannot_inject_html():
    out = ks.markdown_html(
        '<script>alert(1)</script>\n\n<img src=x onerror="alert(1)">\n\n[click](javascript:alert(1))',
        POST_URL,
    )
    assert "<script" not in out and "<img" not in out and "&lt;script&gt;" in out
    assert "<a" not in out and "javascript:" in out  # left as text, not a link


@pytest.mark.parametrize("site", ["", "https://www.reddit.com"])  # newer sharp-search makes links absolute
def test_reddit_page_is_cleaned_to_post_and_comments(site):
    page = (Path(__file__).parent / "fixtures" / "reddit-hermes.md").read_text().replace("](/", f"]({site}/")
    _, content, _ = ks.render_note(reddit_bookmark(), FakeSharpSearch({0: page}).client())
    assert "<li></li>" not in content
    assert "<td>17.7 s</td>" in content and '<figure class="table"><table>' in content
    assert "<h2>TL;DR</h2>\n<ul>\n<li>Hardware: RTX 4070 SUPER" in content
    assert "<p>r/hermesagent · u/__smb · 6d ago</p>" in content
    assert "<h2>Comments</h2>" in content
    assert "Hermes summary of the discussion so far" in content and "I hope to find a post like this" in content
    assert '<strong><a href="https://www.reddit.com/user/jiggygent/">jiggygent</a></strong> · ' in content
    for noise in ("Skip to main content", "Showcase", ">Ad<", "Grand Theft Auto", "sparkasse", "Order Now",
                  "Join the most real place", "Continue with", "By continuing", "Open comment sort options",
                  "Controversial", "Reddit, Inc.", "Privacy Policy", "more repl", "Edited", "Top 1%", "Comments Section",
                  "AutoModerator", "RockstarGames_", "sparkasse"):
        assert noise not in content, noise


def test_fix_markdown_leaves_code_blocks_alone():
    md = "```\n-\n\nkeep\n| a | b\n```"
    assert ks.fix_markdown(md) == md


CAPTCHA_PAGE = (
    f"# Reddit\n{POST_URL}\n\n# Prove your humanity\n\nWe're committed to safety and security. But not for bots."
    " Complete the challenge below and let us know you're a real person.\n\n"
    "[User Agreement](https://www.reddit.com/help/useragreement)"
)


def test_reddit_bot_check_becomes_link_only_note():
    _, content, labels = ks.render_note(reddit_bookmark(), FakeSharpSearch({0: wrapped(CAPTCHA_PAGE)}).client())
    assert "humanity" not in content and POST_URL in content
    assert [v for n, v in labels if n == "fetchedVia"] == ["link-only"]


@pytest.mark.parametrize("bookmark_title", ["Reddit", POST_URL])
def test_reddit_note_takes_the_post_title_when_karakeep_has_none(bookmark_title):
    bm = reddit_bookmark()
    bm["title"] = bookmark_title
    page = wrapped(f"# x\n{POST_URL}\n\n[r/selfhosted](/r/selfhosted/)\n\n#  The real title\n\nBody")
    title, _, _ = ks.render_note(bm, FakeSharpSearch({0: page}).client())
    assert title == "The real title"


def test_reddit_video_notice_is_dropped():
    page = wrapped(f"# x\n{POST_URL}\n\n# Title\n\nSorry, something went wrong when loading this video.\n\nView in app\n\nBody")
    _, content, _ = ks.render_note(reddit_bookmark(), FakeSharpSearch({0: page}).client())
    assert "video" not in content and "View in app" not in content and "<p>Body</p>" in content


def test_pages_are_fetched_with_a_pause_between_them(monkeypatch):
    slept = []
    monkeypatch.setattr(ks.time, "sleep", slept.append)
    client = FakeSharpSearch({0: wrapped(f"# A post\n{POST_URL}\n\nPost body")}).client()
    client.fetch(POST_URL)
    client.fetch(POST_URL)
    assert len(slept) == 1 and ks.PAUSE - 1 < slept[0] <= ks.PAUSE


# ---- Media ----

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 100


@pytest.fixture
def dns(monkeypatch):
    """Hosts ending in .internal resolve to the homelab, everything else to the internet."""
    looked_up = []

    def resolve(host):
        looked_up.append(host)
        return {"10.0.0.5"} if host.endswith(".internal") else {"127.0.0.1"} if host == "localhost" else {"93.184.215.14"}

    monkeypatch.setattr(ks, "resolve", resolve)
    return looked_up


class FakeWeb:
    """The sites a page's media live on: url -> (content type, body) or a redirect target."""

    def __init__(self, pages):
        self.pages, self.requests = pages, []

    def handler(self, request):
        url = str(request.url)
        self.requests.append(url)
        page = self.pages.get(url)
        if page is None:
            return httpx.Response(404)
        if isinstance(page, str):
            return httpx.Response(302, headers={"location": page})
        return httpx.Response(200, headers={"content-type": page[0]}, content=page[1])


def attachment_src(tr, title):
    aid = next(a for a, att in tr.attachments.items() if att["title"] == title)
    return aid, f'src="api/attachments/{aid}/image/{title}"'


def test_images_and_videos_of_a_page_become_attachments(dns):
    page = (
        '<p><img src="https://img.example/a%20b.png" srcset="https://img.example/a-2x.png 2x" alt="A"></p>'
        '<p><img src="/rel/c.jpg"><img src="https://img.example/a%20b.png"></p>'
        '<p><a href="https://cdn.example/clip.mp4">the clip</a></p>'
        '<video poster="https://img.example/poster.jpg" controls><source src="https://cdn.example/v.webm"></video>'
    )
    web = FakeWeb({
        "https://img.example/a%20b.png": ("image/png", PNG),
        "https://example.com/rel/c.jpg": ("image/jpeg", b"jpeg"),
        "https://img.example/poster.jpg": ("image/jpeg", b"poster"),
        "https://cdn.example/clip.mp4": ("video/mp4", b"mp4"),
        "https://cdn.example/v.webm": ("video/webm", b"webm"),
    })
    kk, tr = FakeKarakeep([link_bookmark("b1", htmlContent=page)]), FakeTrilium()
    run(kk, tr, web.handler)
    note_id, note = next(iter(tr.created().items()))
    content = note["content"]
    assert {a["title"]: (a["role"], a["mime"], a["content"]) for a in tr.attachments.values()} == {
        "a b.png": ("image", "image/png", PNG), "c.jpg": ("image", "image/jpeg", b"jpeg"),
        "poster.jpg": ("image", "image/jpeg", b"poster"),
        "clip.mp4": ("file", "video/mp4", b"mp4"), "v.webm": ("file", "video/webm", b"webm"),
    }
    assert web.requests.count("https://img.example/a%20b.png") == 1  # a repeated picture is stored once
    aid, src = attachment_src(tr, "a b.png")
    assert src.replace("a b", "a%20b") in content and content.count(aid) == 2 and "srcset" not in content
    assert "img.example" not in content and attachment_src(tr, "c.jpg")[1] in content
    clip = next(a for a, att in tr.attachments.items() if att["title"] == "clip.mp4")
    assert (f'<a href="https://cdn.example/clip.mp4">the clip</a> <a class="reference-link" '
            f'href="#root/{note_id}?viewMode=attachments&amp;attachmentId={clip}">clip.mp4</a>') in content
    assert "<video" not in content and '<a href="https://cdn.example/v.webm">Video</a> <a class="reference-link"' in content


def test_media_from_private_hosts_is_never_fetched(dns):
    page = (
        '<img src="http://nas.internal/secret.png"><img src="http://localhost:8080/x.png">'
        '<img src="https://img.example/redirect.png"><img src="file:///etc/passwd">'
        '<a href="http://nas.internal/movie.mp4">movie</a>'
    )
    web = FakeWeb({"https://img.example/redirect.png": "http://nas.internal/inner.png"})
    kk, tr = FakeKarakeep([link_bookmark("b1", htmlContent=page)]), FakeTrilium()
    run(kk, tr, web.handler)
    assert web.requests == ["https://img.example/redirect.png"]  # and not the hop it redirects to
    assert not tr.attachments
    assert tr.titled("Article b1")["content"].endswith(page)


@pytest.mark.parametrize("response", [
    ("image/png", b"x" * (ks.MAX_IMAGE_BYTES + 1)),
    ("text/html", b"<html>"),
    ("image/svg+xml", b"<svg onload=alert(1)>"),
])
def test_oversized_or_wrong_media_stays_a_link(dns, response):
    page = '<img src="https://img.example/big.png">'
    kk, tr = FakeKarakeep([link_bookmark("b1", htmlContent=page)]), FakeTrilium()
    run(kk, tr, FakeWeb({"https://img.example/big.png": response}).handler)
    assert not tr.attachments and tr.titled("Article b1")["content"].endswith(page)


def test_size_cap_does_not_trust_content_length(dns):
    def lying(request):
        return httpx.Response(200, headers={"content-type": "image/png", "content-length": "10"},
                              content=iter([b"x" * 2**20] * 11))
    page = '<img src="https://img.example/big.png">'
    kk, tr = FakeKarakeep([link_bookmark("b1", htmlContent=page)]), FakeTrilium()
    run(kk, tr, lying)
    assert not tr.attachments


def test_failing_media_never_fails_the_import(dns):
    page = '<img src="https://img.example/a.png">'
    kk, tr = FakeKarakeep([link_bookmark("b1", htmlContent=page)]), FakeTrilium()
    tr.fail_attachments = True
    assert run(kk, tr, FakeWeb({"https://img.example/a.png": ("image/png", PNG)}).handler) == 1
    assert tr.titled("Article b1")["content"].endswith(page) and kk.attached == [("b1", "wiki-imported")]


def test_karakeep_video_asset_is_stored_within_the_limit(dns):
    bm = link_bookmark("b1", url="https://youtube.com/watch?v=x")
    bm["assets"] = [{"id": "v1", "assetType": "video", "fileName": "talk.mp4", "size": 3},
                    {"id": "v2", "assetType": "video", "size": 30 * 2**20},
                    {"id": "s1", "assetType": "screenshot"}]
    kk, tr = FakeKarakeep([bm]), FakeTrilium()
    kk.assets = {"v1": b"vid", "v2": b"big"}
    run(kk, tr, FakeWeb({}).handler, max_video_mb=20)
    assert [(a["title"], a["content"]) for a in tr.attachments.values()] == [("talk.mp4", b"vid")]
    content = tr.titled("Article b1")["content"]
    assert "<p>Video, saved by Karakeep: <a class=\"reference-link\"" in content.split("<hr>")[0]


def test_no_videos_with_max_video_mb_zero(dns):
    page = '<a href="https://cdn.example/clip.mp4">clip</a>'
    kk, tr = FakeKarakeep([link_bookmark("b1", htmlContent=page)]), FakeTrilium()
    web = FakeWeb({"https://cdn.example/clip.mp4": ("video/mp4", b"mp4")})
    run(kk, tr, web.handler, max_video_mb=0)
    assert not web.requests and not tr.attachments


class FakeYtDlp:
    """yt_dlp.YoutubeDL: "downloads" size bytes in 1 MB steps, reporting progress like a stream."""

    size = 6

    def __init__(self, options):
        self.options = options

    @classmethod
    def install(cls, monkeypatch):
        calls = []
        monkeypatch.setattr(ks.yt_dlp, "YoutubeDL", lambda options: cls(options).record(calls))
        return calls

    def record(self, calls):
        self.calls = calls
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def download(self, urls):
        self.calls.append((urls[0], self.options))
        try:
            for done in range(1, self.size + 1):
                for hook in self.options["progress_hooks"]:
                    hook({"status": "downloading", "downloaded_bytes": done * 2**20})
        except Exception as exc:  # what yt-dlp does with an error in a hook
            raise ks.yt_dlp.utils.DownloadError(f"ERROR: {exc}") from exc
        with open(self.options["outtmpl"].replace("%(ext)s", "mp4"), "wb") as f:
            f.write(b"merged")


def test_stream_over_the_limit_stops_and_stays_a_link(dns, monkeypatch):
    calls = FakeYtDlp.install(monkeypatch)
    monkeypatch.setattr(FakeYtDlp, "size", 30)
    page = '<a href="https://cdn.example/live.m3u8">stream</a>'
    kk, tr = FakeKarakeep([link_bookmark("b1", htmlContent=page)]), FakeTrilium()
    run(kk, tr, FakeWeb({}).handler, max_video_mb=5)
    assert len(calls) == 1 and not tr.attachments and tr.titled("Article b1")["content"].endswith(page)


def test_reddit_images_and_video_from_sharp_search(dns, monkeypatch):
    """sharp-search's contract: images as ![alt](url), a video as [Video](url) after its poster."""
    md = (f"# A post\n{POST_URL}\n\n# A post\n\nLook:\n\n![a cat](https://preview.redd.it/cat.jpg?width=640&s=abc)\n\n"
          "![Video poster](https://external-preview.redd.it/poster.png)\n[Video](https://v.redd.it/abc123/HLSPlaylist.m3u8?a=1)\n\n"
          "[Clip](https://v.redd.it/def456)")
    calls = FakeYtDlp.install(monkeypatch)
    web = FakeWeb({
        "https://preview.redd.it/cat.jpg?width=640&s=abc": ("image/jpeg", b"cat"),
        "https://external-preview.redd.it/poster.png": ("image/png", PNG),
    })
    bm = reddit_bookmark()
    _, content, _ = ks.render_note(bm, FakeSharpSearch({0: wrapped(md)}).client())
    tr = FakeTrilium()
    tr.notes["n1"] = {"title": "A post", "parent": PARENT, "labels": [], "content": content}
    trc = httpx.Client(base_url="http://trilium/etapi", headers={"Authorization": "etapi-token"},
                       transport=httpx.MockTransport(tr.handler))
    stored = ks.Media(trc, None, 50, httpx.MockTransport(web.handler)).store("n1", content, bm)
    assert "redd.it/cat.jpg" not in stored and 'alt="a cat"' in stored
    assert attachment_src(tr, "cat.jpg")[1] in stored and attachment_src(tr, "poster.png")[1] in stored
    assert '<a href="https://v.redd.it/abc123/HLSPlaylist.m3u8?a=1">Video</a> <a class="reference-link"' in stored
    assert '<a href="https://v.redd.it/def456">Clip</a> <a class="reference-link"' in stored
    videos = [(a["title"], a["role"], a["mime"], a["content"]) for a in tr.attachments.values() if a["role"] == "file"]
    assert videos == [("abc123.mp4", "file", "video/mp4", b"merged"), ("def456.mp4", "file", "video/mp4", b"merged")]
    # The playlist sharp-search gives is used as is; a bare v.redd.it link gets Reddit's DASH playlist.
    assert [url for url, _ in calls] == ["https://v.redd.it/abc123/HLSPlaylist.m3u8?a=1",
                                         "https://v.redd.it/def456/DASHPlaylist.mpd"]
    assert calls[0][1]["allowed_extractors"] == ["generic"]
    assert "v.redd.it" in dns


@pytest.mark.parametrize("addresses", [
    {"127.0.0.1"}, {"::1"}, {"10.1.2.3"}, {"192.168.1.1"}, {"169.254.169.254"}, {"100.64.0.1"},
    {"fe80::1"}, {"fd00::1"}, {"::ffff:192.168.1.1"}, {"0.0.0.0"}, {"93.184.215.14", "10.0.0.1"},
])
def test_check_url_refuses_non_global_addresses(monkeypatch, addresses):
    monkeypatch.setattr(ks, "resolve", lambda host: addresses)
    with pytest.raises(ks.MediaError):
        ks.check_url("https://img.example/a.png")


def test_check_url_allows_public_http_only(monkeypatch):
    monkeypatch.setattr(ks, "resolve", lambda host: {"93.184.215.14", "2606:2800:21f:cb07:6820:80da:af6b:8b2c"})
    ks.check_url("http://img.example/a.png")
    for url in ("ftp://img.example/a.png", "data:image/png;base64,AA==", "javascript:alert(1)", "https:///x"):
        with pytest.raises(ks.MediaError):
            ks.check_url(url)


def test_reddit_page_media_keeps_only_the_posts_own():
    page = (Path(__file__).parent / "fixtures" / "reddit-media.md").read_text()
    _, content, _ = ks.render_note(reddit_bookmark(), FakeSharpSearch({0: page}).client())
    assert "<p>r/selfhosted · u/poster · 2d ago</p>" in content
    assert '<img src="https://i.redd.it/rack123.jpeg" alt="r/selfhosted - My rack" />' in content
    assert ('<p><img src="https://external-preview.redd.it/tour.png?format=pjpg&amp;s=def" alt="Video poster" />\n'
            '<a href="https://v.redd.it/tour42/HLSPlaylist.m3u8?a=1&amp;f=sd">Video</a></p>') in content
    assert 'href="https://i.redd.it/back9.jpeg"><img src="https://preview.redd.it/the-back-v0-back9.jpeg' in content
    assert content.count("<img") == 3
    for author in ("jiggygent", "Kiulg"):
        assert f'<strong><a href="https://www.reddit.com/user/{author}/">{author}</a></strong> · ' in content
    for noise in ("avatar", "icon", "rack123.jpeg?width", "blur", "Media error", "gta6", "Order Now"):
        assert noise not in content, noise
