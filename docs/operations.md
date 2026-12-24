# Operations

## Logs

The sync logs to stdout, one line per imported bookmark and one per run:

```
INFO imported 'How VLANs work' as gpzpCN7pvxb0
INFO run finished: 1 new note(s)
```

`LOG_LEVEL: DEBUG` adds detail. A failed run is logged as `run failed: …` and tried again a minute later (or after `SYNC_INTERVAL`, if that's shorter); the container keeps running. Right after a restart that's normal while Trilium is still starting. A bookmark that can't be imported on its own (Trilium rejects its note, say) is logged as `import of <bookmark id> failed: …` and tried again on the next run; the run goes on with the other bookmarks. If a label can't be added, the sync deletes the note or folder it just created, so the next run starts clean instead of leaving a note without its `#karakeepId`. Notes you archive in Trilium count as imported: they aren't created again.

## Webhooks

With `WEBHOOK_URL` set, each call is logged as `webhook for <bookmark id>: <outcome>`: `created`, `skipped` (not tagged, already imported, or deleted since the call), `not ready` (still crawling; its *crawled* call follows) or `summary pending` (Karakeep is still writing the AI summary; the sync asks again every minute, up to ten times, then imports without it).

`GET /health` on the webhook port answers 200, for a container health check.

Calls for a deleted bookmark are accepted and ignored: its note stays. A call Karakeep gives up on (it tries three times, five seconds each) is caught by the next periodic run. The registration on startup uses Karakeep's internal tRPC API, which Karakeep may change in a release; if it breaks, the log says so, and a webhook added by hand keeps working.

## Run from cron instead

With `SYNC_INTERVAL: "0"` the container runs once and exits, with a non-zero exit code if the run failed. Drop `restart: unless-stopped` and start it from cron or a systemd timer:

```bash
*/30 * * * * docker compose -f /srv/trilium/docker-compose.yml run --rm karakeep-trilium-sync
```

## Updating

```bash
docker compose pull karakeep-trilium-sync && docker compose up -d karakeep-trilium-sync
```

`:latest` follows releases. Pin a version, e.g. `:0.1`, to update only on your terms. Images are built for `linux/amd64` and `linux/arm64`.

## Security

- The image runs as an unprivileged user and needs no volumes. It opens no port unless `WEBHOOK_URL` is set; then port 8090 accepts only calls carrying `WEBHOOK_TOKEN`, and a call only makes the sync look the bookmark up in Karakeep: it imports nothing the sync wouldn't import on its own.
- The Karakeep API key acts as your Karakeep user, and the ETAPI token has full access to Trilium. Keep both in a gitignored `.env`.

## Troubleshooting

| Log line | Cause |
|---|---|
| `invalid configuration: KARAKEEP_API_KEY is not set` | A required variable is missing; the container exits with code 2. Check that `.env` is next to the compose file. |
| `invalid configuration: label … must look like #name or #name=value` | Fix `TRILIUM_NOTE_LABELS` or `TRILIUM_FOLDER_LABELS`; see [Labels](configuration.md#labels). |
| `run failed: Client error '401 Unauthorized'` for `…/api/v1/…` | The Karakeep API key is wrong or deleted. |
| `run failed: Client error '401 Unauthorized'` for `…/etapi/…` | The ETAPI token is wrong or deleted. |
| `run failed: Client error '404 Not Found'` for `…/etapi/notes/<id>` | `TRILIUM_PARENT_NOTE` doesn't exist. |
| `TRILIUM_PARENT_SEARCH '…' must find one note, found 0` | No note carries that label, or more than one does. |
| `run failed: … Name or service not known` | The container can't resolve Trilium or Karakeep: check the network, or use public URLs. |
| A bookmark never imports, with no error | Karakeep is still crawling it, or it already has the done tag. |
| No `webhook for …` lines after tagging a bookmark | Karakeep refuses the private address: add the sync's host to `CRAWLER_ALLOWED_INTERNAL_HOSTNAMES` on Karakeep. Karakeep's workers log `Refusing to access disallowed IP address`. |
| `could not register the webhook in Karakeep` | The API key may not manage webhooks, or Karakeep isn't up yet (the sync tries again each run), or Karakeep is too old. Add the webhook by hand under *Settings → Webhooks*; imports keep working through the periodic run meanwhile. |
| `invalid configuration: WEBHOOK_URL needs WEBHOOK_TOKEN` | Set `WEBHOOK_TOKEN`; the endpoint never runs without one. |
