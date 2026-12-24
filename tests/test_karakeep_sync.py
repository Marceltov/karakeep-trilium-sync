"""karakeep_sync against in-memory fakes of the Karakeep and Trilium APIs."""

import json
from datetime import date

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
        self.highlights = {}     # bookmark id -> highlights
        self.memberships = {}    # bookmark id -> list ids
        self.webhooks = []
        self.trpc_calls = []
        self.trpc_status = 200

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
        if request.method == "POST" and path.endswith("/tags"):
            bid = path.split("/")[2]
            self.attached.append((bid, json.loads(request.content)["tags"][0]["tagName"]))
            return httpx.Response(200, json={"attached": []})
        if path.startswith("/api/trpc/webhooks."):
            return self._trpc(request, path.rsplit(".", 1)[1])
        parts = path.split("/")
        if request.method == "GET" and len(parts) >= 3 and parts[1] == "bookmarks":
            bid = parts[2]
            if parts[3:] == ["highlights"]:
                return httpx.Response(200, json={"highlights": self.highlights.get(bid, [])})
            if parts[3:] == ["lists"]:
                return httpx.Response(200, json={"lists": [
                    {"id": lid} for lid in self.memberships.get(bid, [])
                ]})
            found = next((b for b in self.bookmarks if b["id"] == bid), None)
            return httpx.Response(200, json=found) if found else httpx.Response(404)
        return httpx.Response(404)

    def _trpc(self, request, proc):
        if self.trpc_status != 200:
            return httpx.Response(self.trpc_status, json={"error": {"message": "no"}})
        body = json.loads(request.content)["json"] if request.method == "POST" else None
        self.trpc_calls.append((proc, body))
        result = {"webhooks": self.webhooks} if proc == "list" else {"id": "w-new"}
        return httpx.Response(200, json={"result": {"data": {"json": result}}})


class FakeTrilium:
    def __init__(self, with_year=True):
        self.notes = {
            "root": {"title": "root", "parent": None, "labels": [], "content": ""},
            PARENT: {"title": "Sources", "parent": "root", "labels": [("llmWikiPart", "sources")], "content": ""},
        }
        if with_year:
            self.notes["year1"] = {"title": YEAR, "parent": PARENT, "labels": [("wikiSourceGroup", YEAR)], "content": ""}
        self.counter = 0
        self.failing_labels = set()  # (name, value) pairs whose POST /attributes fails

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
            archived_too = request.url.params.get("includeArchivedNotes") == "true"
            hits = [
                {"noteId": nid, "parentNoteIds": [n["parent"]]}
                for nid, n in self.notes.items()
                if self._matches(request.url.params["search"], n["labels"])
                and (under is None or under in list(self._ancestors(nid))[1:])
                and (archived_too or ("archived", "") not in n["labels"])
            ]
            return httpx.Response(200, json={"results": hits})
        if request.method == "GET" and path.startswith("/notes/"):
            nid = path.split("/")[2]
            if nid not in self.notes:
                return httpx.Response(404, json={"message": "not found"})
            children = [c for c, n in self.notes.items() if n["parent"] == nid]
            return httpx.Response(200, json={"noteId": nid, "title": self.notes[nid]["title"], "childNoteIds": children})
        if request.method == "DELETE" and path.startswith("/notes/"):
            del self.notes[path.split("/")[2]]
            return httpx.Response(204)
        body = json.loads(request.content)
        if path == "/create-note":
            self.counter += 1
            nid = f"new{self.counter}"
            self.notes[nid] = {"title": body["title"], "parent": body["parentNoteId"], "labels": [], "content": body["content"]}
            return httpx.Response(201, json={"note": {"noteId": nid}})
        if path == "/attributes":
            if (body["name"], body["value"]) in self.failing_labels:
                return httpx.Response(500, json={"message": "boom"})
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
    karakeep_url="https://kk.public",
)


def clients(kk_fake, tr_fake):
    kk = httpx.Client(base_url="http://kk/api/v1", headers={"Authorization": "Bearer kk-key"},
                      transport=httpx.MockTransport(kk_fake.handler))
    tr = httpx.Client(base_url="http://trilium/etapi", headers={"Authorization": "etapi-token"},
                      transport=httpx.MockTransport(tr_fake.handler))
    return kk, tr


def run(kk_fake, tr_fake, **overrides):
    cfg = ks.Config(**{**WIKI, **overrides})
    cfg.validate()
    return ks.sync_once(*clients(kk_fake, tr_fake), cfg)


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
        "TRILIUM_FOLDER": "/%Y/", "SYNC_INTERVAL": "0",
    }.items():
        monkeypatch.setenv(k, v)
    cfg = ks.Config.from_env()
    assert cfg.karakeep_addr == "https://kk.example"
    assert cfg.etapi_url == "http://tr:8080/etapi"
    assert (cfg.tag, cfg.done_tag, cfg.parent_note) == ("trilium", "trilium-imported", "root")
    assert cfg.folder == "%Y" and cfg.interval == 0


def test_webhook_config_from_env(monkeypatch):
    for k, v in {
        "KARAKEEP_API_ADDR": "https://kk.example/", "KARAKEEP_API_KEY": "k",
        "TRILIUM_ETAPI_TOKEN": "t", "WEBHOOK_URL": "http://sync:8090/webhook",
        "WEBHOOK_TOKEN": "s3cret", "KARAKEEP_URL": "https://kk.public/",
    }.items():
        monkeypatch.setenv(k, v)
    cfg = ks.Config.from_env()
    assert (cfg.interval, cfg.webhook_port, cfg.karakeep_url) == (3600, 8090, "https://kk.public")


def test_karakeep_url_defaults_to_api_addr(monkeypatch):
    for k, v in {"KARAKEEP_API_ADDR": "https://kk.example/", "KARAKEEP_API_KEY": "k",
                 "TRILIUM_ETAPI_TOKEN": "t"}.items():
        monkeypatch.setenv(k, v)
    cfg = ks.Config.from_env()
    assert (cfg.karakeep_url, cfg.interval) == ("https://kk.example", 900)


HOOK = "http://s/webhook"


@pytest.mark.parametrize("env", [
    {"KARAKEEP_API_KEY": ""}, {"TRILIUM_NOTE_LABELS": "unread"},
    {"WEBHOOK_URL": HOOK},
    {"WEBHOOK_URL": HOOK, "WEBHOOK_TOKEN": "t", "SYNC_INTERVAL": "0"},
    {"WEBHOOK_URL": HOOK, "WEBHOOK_TOKEN": "x" * 101},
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


def test_reddit_link_is_a_normal_karakeep_note():
    bm = link_bookmark("r1", url=POST_URL, title="A post", author="someone", publisher="r/selfhosted",
                       datePublished="2026-12-01T10:00:00Z", htmlContent="<p>Post body</p><p>A comment</p>")
    title, content, labels = ks.render_note(bm)
    assert title == "A post"
    assert "Publisher: r/selfhosted" in content and "Author: someone" in content
    assert "<p>Post body</p><p>A comment</p>" in content
    assert ("fetchedVia", "karakeep") in labels and ("sourceUrl", POST_URL) in labels


def test_reddit_link_with_empty_crawl_is_link_only():
    _, content, labels = ks.render_note(link_bookmark("r1", url=POST_URL, htmlContent=None))
    assert f'href="{POST_URL}"' in content and "<hr>" not in content
    assert ("fetchedVia", "link-only") in labels


# ---- Link back, summary, highlights ----

def test_note_links_back_to_karakeep():
    _, content, _ = ks.render_note(link_bookmark("b1"), karakeep_url="https://kk.public")
    assert 'href="https://kk.public/dashboard/preview/b1"' in content


def test_summary_and_highlights_go_above_the_article():
    bm = {**link_bookmark("b1"), "summary": "Short <b>sum</b>"}
    highlights = [
        {"text": "first & foremost", "startOffset": 1, "note": "mine"},
        {"text": "second", "startOffset": 9, "note": None},
    ]
    _, content, _ = ks.render_note(bm, highlights)
    head, _, article = content.partition("<hr>")
    assert "Summary (Karakeep AI)" in head and "Short &lt;b&gt;sum&lt;/b&gt;" in head
    assert head.index("first &amp; foremost") < head.index("second")
    assert "<p>mine</p>" in head and "Body of b1" in article


def test_sync_fetches_highlights_in_text_order():
    kk, tr = FakeKarakeep([link_bookmark("b1")]), FakeTrilium()
    kk.highlights["b1"] = [{"text": "later", "startOffset": 9}, {"text": "earlier", "startOffset": 1}]
    run(kk, tr)
    (note,) = tr.created().values()
    assert note["content"].index("earlier") < note["content"].index("later")
    assert "https://kk.public/dashboard/preview/b1" in note["content"]


# ---- Importing one bookmark by id ----

def by_id(kk_fake, tr_fake, bid, wait=True, **overrides):
    cfg = ks.Config(**{**WIKI, **overrides})
    return ks.import_by_id(*clients(kk_fake, tr_fake), cfg, bid, wait)


def test_import_by_id_creates_one_note():
    kk, tr = FakeKarakeep([link_bookmark("b1")]), FakeTrilium()
    assert by_id(kk, tr, "b1") == "created"
    assert by_id(kk, tr, "b1") == "skipped"  # e.g. "edited" then "crawled"
    assert len(tr.created()) == 1


def test_import_by_id_ignores_untagged_bookmark():
    kk, tr = FakeKarakeep([{**link_bookmark("b1"), "tags": []}]), FakeTrilium()
    assert by_id(kk, tr, "b1") == "skipped" and not tr.created()


def test_import_by_id_list_membership():
    kk, tr = FakeKarakeep([link_bookmark("b1"), link_bookmark("b2")], lists=("reading",)), FakeTrilium()
    kk.memberships["b1"] = ["l-reading"]
    assert by_id(kk, tr, "b1", list_name="reading") == "created"
    assert by_id(kk, tr, "b2", list_name="reading") == "skipped"


def test_import_by_id_deleted_bookmark():
    assert by_id(FakeKarakeep([]), FakeTrilium(), "gone") == "skipped"


def test_import_by_id_waits_for_summary():
    kk = FakeKarakeep([{**link_bookmark("b1"), "summarizationStatus": "pending"}])
    tr = FakeTrilium()
    assert by_id(kk, tr, "b1", wait=True) == "summary pending"
    assert by_id(kk, tr, "b1", wait=False) == "created"


def test_import_by_id_pending_crawl():
    kk = FakeKarakeep([link_bookmark("b1", crawlStatus="pending")])
    assert by_id(kk, FakeTrilium(), "b1") == "not ready"


# ---- Queue, endpoint, worker ----

def test_jobs_orders_by_due_time():
    jobs = ks.Jobs()
    jobs.put("late", delay=0.2)
    jobs.put("now")
    assert jobs.next(1) == ("now", 0)
    assert jobs.next(1) == ("late", 0)
    assert jobs.next(0.01) is None


def test_jobs_drops_a_bookmark_already_queued():
    jobs = ks.Jobs()
    for _ in range(3):  # edited, crawled, ai tagged
        jobs.put("b1")
    assert jobs.next(1) == ("b1", 0)
    assert jobs.next(0.01) is None


@pytest.fixture
def endpoint():
    import threading
    jobs = ks.Jobs()
    server = ks.make_server(ks.Config(webhook_token="s3cret", webhook_bind="127.0.0.1", webhook_port=0), jobs)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    host, port = server.server_address
    try:
        yield httpx.Client(base_url=f"http://{host}:{port}"), jobs
    finally:
        server.shutdown()
        server.server_close()


def test_webhook_endpoint(endpoint):
    http, jobs = endpoint
    ok = {"Authorization": "Bearer s3cret"}
    good = {"bookmarkId": "b1", "operation": "edited"}
    assert http.post("/webhook", json=good).status_code == 401
    assert http.post("/webhook", json=good, headers={"Authorization": "Bearer nope"}).status_code == 401
    assert http.post("/webhook", content=b"not json", headers=ok).status_code == 400
    assert http.post("/webhook", json={}, headers=ok).status_code == 400
    assert http.post("/webhook", content=b"x" * 20000, headers=ok).status_code == 413
    assert http.post("/webhook", json={"bookmarkId": "b1", "operation": "deleted"}, headers=ok).status_code == 202
    assert jobs.next(0.01) is None
    assert http.post("/webhook", json=good, headers=ok).status_code == 202
    assert jobs.next(1) == ("b1", 0)
    assert http.get("/health").status_code == 200
    assert http.get("/other").status_code == 404
    assert http.put("/webhook", headers=ok).status_code == 405
    import socket
    with socket.create_connection((http.base_url.host, http.base_url.port)) as raw:
        raw.sendall(b"POST /webhook HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer s3cret\r\n"
                    b"Content-Length: -1\r\n\r\n")
        assert raw.recv(64).startswith(b"HTTP/1.0 400")


def worker(kk_fake, tr_fake):
    kk, tr = clients(kk_fake, tr_fake)
    return kk, tr, ks.Config(**WIKI), ks.Jobs()


def test_handle_job_requeues_pending_summary():
    kk_fake = FakeKarakeep([{**link_bookmark("b1"), "summarizationStatus": "pending"}])
    tr_fake = FakeTrilium()
    kk, tr, cfg, jobs = worker(kk_fake, tr_fake)
    ks.handle_job(kk, tr, cfg, jobs, "b1", 0)
    assert jobs.next(0.01) is None  # due a minute later
    (due, _, bid, attempt), = jobs._heap
    assert (bid, attempt) == ("b1", 1) and due > ks.time.monotonic() + 50
    ks.handle_job(kk, tr, cfg, jobs, "b1", ks.SUMMARY_RETRIES)
    assert len(tr_fake.created()) == 1


def test_handle_job_survives_trilium_down():
    kk_fake, tr_fake = FakeKarakeep([link_bookmark("b1")]), FakeTrilium()
    kk, _, cfg, jobs = worker(kk_fake, tr_fake)

    def down(request):
        raise httpx.ConnectError("connection refused")

    dead = httpx.Client(base_url="http://trilium/etapi", transport=httpx.MockTransport(down))
    ks.handle_job(kk, dead, cfg, jobs, "b1", 0)  # logged, not raised

    def html(request):
        return httpx.Response(200, text="<html>proxy login</html>")

    proxy = httpx.Client(base_url="http://kk/api/v1", transport=httpx.MockTransport(html))
    ks.handle_job(proxy, dead, cfg, jobs, "b1", 0)  # not JSON: logged, not raised
    _, tr = clients(kk_fake, tr_fake)
    ks.handle_job(kk, tr, cfg, jobs, "b1", 0)
    assert len(tr_fake.created()) == 1


# ---- Registration ----

def register(kk_fake):
    kk, _ = clients(kk_fake, FakeTrilium())
    cfg = ks.Config(karakeep_addr="http://kk", webhook_url=HOOK, webhook_token="s3cret")
    return ks.register_webhook(kk, cfg)


def test_register_creates_webhook():
    kk = FakeKarakeep([])
    assert register(kk) == "created"
    assert ("create", {"url": HOOK, "events": ["edited", "crawled", "ai tagged"], "token": "s3cret"}) in kk.trpc_calls


def test_register_updates_existing():
    kk = FakeKarakeep([])
    kk.webhooks = [{"id": "w1", "url": HOOK, "events": ["created"], "hasToken": False}]
    assert register(kk) == "updated"
    assert ("update", {"webhookId": "w1", "events": ["edited", "crawled", "ai tagged"], "token": "s3cret"}) in kk.trpc_calls
    assert not any(proc == "create" for proc, _ in kk.trpc_calls)


def test_register_failure_is_not_fatal():
    kk = FakeKarakeep([])
    kk.trpc_status = 403
    assert register(kk) == "failed"


# ---- Partial failures ----

def test_one_bad_bookmark_does_not_stop_the_run():
    bad = link_bookmark("b1")
    del bad["content"]["url"]  # an odd bookmark: KeyError while rendering
    kk, tr = FakeKarakeep([bad, link_bookmark("b2")]), FakeTrilium()
    assert run(kk, tr) == 1
    assert {n["title"] for n in tr.created().values()} == {"Article b2"}
    assert kk.attached == [("b2", "wiki-imported")]


def test_trilium_down_mid_run_fails_the_run():
    kk, tr = FakeKarakeep([link_bookmark("b1")]), FakeTrilium()

    def down_on_create(request):
        """Trilium answers everything but the note creation, then is gone."""
        if request.url.path.endswith("/create-note"):
            raise httpx.ConnectError("connection refused")
        return tr.handler(request)

    kk_client, _ = clients(kk, tr)
    dead = httpx.Client(base_url="http://trilium/etapi", headers={"Authorization": "etapi-token"},
                        transport=httpx.MockTransport(down_on_create))
    with pytest.raises(httpx.ConnectError):
        ks.sync_once(kk_client, dead, ks.Config(**WIKI))


def test_note_whose_karakeep_id_fails_is_deleted_again():
    kk, tr = FakeKarakeep([link_bookmark("b1"), link_bookmark("b2")]), FakeTrilium()
    tr.failing_labels = {("karakeepId", "b1")}
    assert run(kk, tr) == 1
    assert {n["title"] for n in tr.created().values()} == {"Article b2"}  # no orphan of b1
    tr.failing_labels = set()
    assert run(kk, tr) == 1
    assert ("karakeepId", "b1") in tr.titled("Article b1")["labels"]


def test_folder_whose_label_fails_is_deleted_again():
    kk, tr = FakeKarakeep([link_bookmark("b1")]), FakeTrilium(with_year=False)
    tr.failing_labels = {("iconClass", "bx bx-folder")}
    assert run(kk, tr) == 0
    assert tr.created() == {}
    tr.failing_labels = set()
    assert run(kk, tr) == 1
    assert tr.titled(YEAR)["labels"] == [("wikiSourceGroup", YEAR), ("iconClass", "bx bx-folder")]


def test_archived_note_is_not_imported_again():
    kk, tr = FakeKarakeep([link_bookmark("b1")]), FakeTrilium()
    run(kk, tr, done_tag="")
    tr.titled("Article b1")["labels"].append(("archived", ""))
    assert run(kk, tr, done_tag="") == 0
    assert len(tr.created()) == 1


def test_folder_name_with_spaces_in_a_label():
    kk, tr = FakeKarakeep([link_bookmark("b1")]), FakeTrilium()
    month = date.today().strftime("%m %B")
    run(kk, tr, folder="%Y/%m %B", folder_labels='#month={name} #title="{name}"')
    assert tr.titled(month)["labels"] == [("month", month), ("title", month)]


def test_article_html_is_sanitized():
    article = (
        '<p onclick="steal()">Kept <b>bold</b> &amp; <a href=" JavaScript:alert(1)">x</a>'
        '<a href="https://ok.example/?a=1&amp;b=2">ok</a></p>'
        "<script>alert(1)</script><style>p{}</style><iframe src=x><p>in frame</p></iframe>"
        '<img src="a.png" onerror="x()"><br/>'
    )
    _, content, _ = ks.render_note(link_bookmark("b1", htmlContent=article))
    body = content.partition("<hr>")[2]
    assert body == (
        '<p>Kept <b>bold</b> &amp; <a>x</a><a href="https://ok.example/?a=1&amp;b=2">ok</a></p>'
        '<p>in frame</p><img src="a.png"><br />'
    )


def test_unclosed_frame_keeps_the_rest_of_the_article():
    article = '<p>before</p><iframe src="x"><p>after</p>'
    assert ks.sanitize_html(article) == "<p>before</p><p>after</p>"


def test_sigterm_stops_the_service_at_once():
    import os
    import signal
    previous = signal.getsignal(signal.SIGTERM)
    try:
        ks.stop_on_sigterm()
        with pytest.raises(SystemExit) as stopped:
            os.kill(os.getpid(), signal.SIGTERM)
        assert stopped.value.code == 0
    finally:
        signal.signal(signal.SIGTERM, previous)


# ---- main ----

WIKI_ENV = {
    "KARAKEEP_API_ADDR": "http://kk", "KARAKEEP_API_KEY": "kk-key", "TRILIUM_ETAPI_TOKEN": "etapi-token",
    "KARAKEEP_TAG": "wiki", "KARAKEEP_DONE_TAG": "wiki-imported",
    "TRILIUM_PARENT_SEARCH": "#llmWikiPart=sources", "TRILIUM_FOLDER": "%Y",
}


@pytest.fixture
def service(monkeypatch):
    """main() against the fakes: returns (env setter, Karakeep fake, Trilium fake)."""
    kk_fake, tr_fake = FakeKarakeep([link_bookmark("b1")]), FakeTrilium()
    kk, tr = clients(kk_fake, tr_fake)
    monkeypatch.setattr(ks, "karakeep_client", lambda cfg: kk)
    monkeypatch.setattr(ks, "trilium_client", lambda cfg: tr)
    monkeypatch.setattr(ks, "stop_on_sigterm", lambda: None)

    def env(**extra):
        """Set the wiki configuration plus extra settings in the environment."""
        for k, v in {**WIKI_ENV, **extra}.items():
            monkeypatch.setenv(k, v)

    return env, kk_fake, tr_fake


def test_main_runs_once_and_returns(service):
    env, kk, tr = service
    env(SYNC_INTERVAL="0")
    ks.main()
    assert len(tr.created()) == 1 and ("b1", "wiki-imported") in kk.attached


def test_main_run_once_failure_exits_1(service, monkeypatch):
    env, _, _ = service
    env(SYNC_INTERVAL="0", TRILIUM_PARENT_SEARCH="#nothing")
    with pytest.raises(SystemExit) as stopped:
        ks.main()
    assert stopped.value.code == 1


def test_main_bad_config_exits_2(service, monkeypatch):
    env, _, _ = service
    env(WEBHOOK_URL="http://sync/webhook")  # no WEBHOOK_TOKEN
    with pytest.raises(SystemExit) as stopped:
        ks.main()
    assert stopped.value.code == 2


def test_main_with_webhooks_registers_and_handles_calls(service, monkeypatch, caplog):
    env, _, tr = service
    env(WEBHOOK_URL="http://sync/webhook", WEBHOOK_TOKEN="s3cret")

    class Server:
        def serve_forever(self):
            """Serve nothing: the test feeds calls through Jobs.next."""

    class Stop(Exception):
        pass

    registered = []
    calls = iter([("b1", 0)])

    def next_job(self, timeout):
        """One call from Karakeep, then the test ends the loop."""
        try:
            return next(calls)
        except StopIteration:
            raise Stop from None

    monkeypatch.setattr(ks, "make_server", lambda cfg, jobs: Server())
    monkeypatch.setattr(ks, "register_webhook", lambda kk, cfg: registered.append(cfg.webhook_url) or "created")
    monkeypatch.setattr(ks.Jobs, "next", next_job)
    caplog.set_level("INFO", logger="karakeep_sync")
    with pytest.raises(Stop):
        ks.main()
    assert registered == ["http://sync/webhook"]
    assert len(tr.created()) == 1  # the run imported it; the call finds it done
    assert "webhook for b1: skipped" in caplog.text
