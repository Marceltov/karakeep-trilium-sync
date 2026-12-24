# Webhooks, highlights and summaries: design

Approved by Marcel on 2026-12-24.

## Intent

A bookmark tagged in Karakeep should land in Trilium within seconds, not after up to 15 minutes, and the sync should be something other Karakeep users can set up, so that it can be listed on Karakeep's [community projects page](https://github.com/karakeep-app/karakeep/blob/main/docs/docs/07-community/01-community-projects.md) next to the Obsidian plugin ([jhofker/obsidian-hoarder](https://github.com/jhofker/obsidian-hoarder)). From that plugin we take what fits a one-way import: a link back to Karakeep, the bookmark's highlights and its AI summary.

## Goals

- Karakeep's webhooks trigger the import of the bookmark they name.
- The sync registers its own webhook in Karakeep on startup, so users don't click it together.
- The periodic run stays as the fallback for missed calls.
- Every imported note links back to its bookmark in Karakeep, and carries the bookmark's highlights and AI summary when it has them.
- Docs a stranger can follow: a Compose example, setup in a few steps.

## Non-goals

- Updating or deleting notes when the bookmark changes in Karakeep. Notes under the LLM wiki's Sources are raw material that summaries are written from; they must not change after import. (The Obsidian plugin does this; a user who wants it can ask later, as an opt-in.)
- Note templates, syncing notes back to Karakeep.
- Highlights or summaries added after the import: they don't reach the note, because notes are not updated.

## Anti-goals

- A webhook call that imports anything the sync wouldn't import on its own: the call is only a trigger.
- An open endpoint: without a token the endpoint does not start.

## How Karakeep's webhooks work (Karakeep 0.36.0)

- Configured per user (Settings → Webhooks, or tRPC `webhooks.*`): a URL, the events, an optional token sent as `Authorization: Bearer <token>`.
- Events: `created`, `edited`, `crawled`, `ai tagged`, `deleted`. Adding or removing a tag fires `edited`; a finished crawl fires `crawled`; finished AI tagging fires `ai tagged`.
- Body: `{jobId, bookmarkId, userId, url, type, operation}`.
- 5 s timeout, 3 retries (`WEBHOOK_TIMEOUT_SEC`, `WEBHOOK_RETRY_TIMES`), then the call is dropped.
- There is no REST route for user webhooks; registration goes through tRPC with the API key (`/api/trpc/webhooks.list`, `.create`, `.update`), which is internal API and may change.

## Approaches

1. **Webhook as a trigger, periodic run as fallback (chosen).** A call names a bookmark; the sync fetches it through the API and imports it under the existing rules. The periodic run catches what a call missed (sync down during a deploy, Karakeep giving up after its retries).
2. Webhook only, no periodic run. Simpler, but a call lost while the sync restarts is lost for good.
3. Keep polling, just more often (every minute). No new moving parts, but many API calls for nothing, and still not instant.

## Design

### Endpoint and queue

- New settings: `WEBHOOK_URL` (the URL Karakeep should call, e.g. `http://192.168.178.106:8090/webhook`), `WEBHOOK_TOKEN` (required when `WEBHOOK_URL` is set; the sync refuses to start without it), `WEBHOOK_PORT` (default `8090`), `WEBHOOK_BIND` (default `0.0.0.0`).
- Without `WEBHOOK_URL` nothing changes: no endpoint, periodic run as today.
- `POST /webhook` (stdlib `http.server`, in a thread): checks the bearer token in constant time (401 otherwise), reads `bookmarkId` from the JSON body (400 if missing), puts it on a queue, answers `202` at once. Body size capped (e.g. 16 KB). Every other path or method: 404/405. `GET /health` answers 200 for container health checks.
- One worker (the main thread) does all imports, from the queue and the periodic run, so two imports of the same bookmark can never race. It waits on the queue with the time left to the next periodic run as timeout.
- With webhooks on, `SYNC_INTERVAL` defaults to `3600` instead of `900`. `SYNC_INTERVAL=0` (run once and exit) together with `WEBHOOK_URL` is a configuration error: the sync refuses to start. (Builder's call: a one-shot run can't serve calls.)

### Importing one bookmark

- `import_bookmark(id)`: fetch it (`GET /bookmarks/{id}?includeContent=true`); skip unless it has the tag or is in the list, doesn't have the done tag, and isn't already in Trilium (the existing checks); then render and create exactly as `sync_once` does today. `sync_once` and the webhook path share this one function.
- A bookmark whose crawl is still pending is skipped; its `crawled` event triggers it again.
- A bookmark from a call whose summarization is `pending` goes back on the queue with a due time (60 s later, at most 10 times), then is imported without a summary. The worker never sleeps on one bookmark: other calls go first. The periodic run doesn't wait: it imports what it finds. (Builder's call: by the time the fallback sees a bookmark its summary has usually long finished, and a wait there would stall the whole run.) With automatic summaries off, Karakeep leaves the status empty, so nothing waits.
- A failed import from a call (Trilium down) is logged; the periodic run retries it.

### Registration

- On startup with `WEBHOOK_URL` set: list the user's webhooks; if one has that URL, update its events and token; else create one with events `edited`, `crawled`, `ai tagged` and the token. Log what was done. A failure to register is logged, not fatal: the periodic run still works, and the docs describe registering by hand.
- `shortcut:` comment that this uses Karakeep's internal tRPC API.

### Note content

- Header line `Karakeep: <link>` to `<KARAKEEP_URL>/dashboard/preview/<id>`, for every kind of bookmark. `KARAKEEP_URL` is a new optional setting, the address people open Karakeep at; it defaults to `KARAKEEP_API_ADDR`, which in Compose is often an internal name no browser reaches. (Builder's call: notes are never updated, so a wrong link stays wrong.)
- `summary` when present: a block "Summary (Karakeep AI)" below the header.
- Highlights (`GET /bookmarks/{id}/highlights`) when present: a "Highlights" section with each highlight's text as a quote and its note below, in their order in the text.
- Nothing else in the note changes.

### Docs

- README and `docs/getting-started.md` written for someone who has never seen this homelab: what it does, a Compose example with Trilium and the sync, the three settings for instant imports, how to check it works.
- `docs/configuration.md`: the new settings. `docs/operations.md`: health check, what happens with missed calls, the internal-API caveat. `docs/what-gets-imported.md`: link back, summary, highlights.
- Then a docs PR on karakeep-app/karakeep adding the sync to the community projects page. Not part of this plan: it is drafted after the release and shown to Marcel before it is opened.

### Homelab (separate repo, after a release)

- `stacks/trilium-marcel`: publish the port on CT 115 for Karakeep on CT 103, set `WEBHOOK_URL` and `WEBHOOK_TOKEN` (vault).
- Optional, Marcel's call: `INFERENCE_ENABLE_AUTO_SUMMARIZATION=true` in Karakeep, so bookmarks have summaries to import (off by default; on 2026-12-24 none of 100 bookmarks had one).

## Left to the builder

- The exact retry timing for pending summaries, the body cap, and the HTML of the highlights section.
- Tests: the endpoint (token, bad body, 202, queue), registration (create, update, failure), the summary wait, highlights and the Karakeep link in the note, and that `sync_once` still behaves as before.
