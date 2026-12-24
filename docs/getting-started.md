# Getting started

This guide takes you from nothing to bookmarks arriving in Trilium. It assumes Karakeep and Trilium are already running and that you run containers with Docker Compose. Setup takes about ten minutes.

## 1. Create a Karakeep API key

In Karakeep, open *Settings → API Keys*, create a key named e.g. `trilium-sync`, and copy it. Karakeep shows it only once.

The key acts as your Karakeep user: the sync reads that user's bookmarks and tags and adds the done tag.

## 2. Create a Trilium ETAPI token

In Trilium, open *Options → ETAPI*, choose *Create new ETAPI token*, name it e.g. `karakeep-sync`, and copy it.

## 3. Choose where the notes go

The sync puts every imported bookmark below one parent note. Pick or create that note, e.g. *Bookmarks*, and point the sync at it in one of two ways:

- **By note ID** (`TRILIUM_PARENT_NOTE`). Open the note; *Note Info* in the ribbon shows its ID, e.g. `abc123XYZ`. The ID is also the last part of the note's URL, after the final `/`.
- **By label** (`TRILIUM_PARENT_SEARCH`). Give the note a label, e.g. `#bookmarkInbox`, and set `TRILIUM_PARENT_SEARCH: "#bookmarkInbox"`. This keeps working when you move the note. The search must find exactly one note, or each run fails with an error.

Without either, notes go straight into the root of your tree.

Optionally, sort them into folders by import date with `TRILIUM_FOLDER`, e.g. `%Y` for one folder per year or `%Y/%m` for year and month. See [Folders](configuration.md#folders).

## 4. Add the container

Put both secrets in a `.env` file next to your compose file, and keep it out of git:

```bash
KARAKEEP_API_KEY=ak2_...
TRILIUM_ETAPI_TOKEN=...
```

Then add the service:

=== "Same project as Trilium"

    If Trilium is in the same `docker-compose.yml`, add a service; it reaches Trilium by service name:

    ```yaml
    services:
      trilium:
        # ... your existing Trilium service ...

      karakeep-trilium-sync:
        image: ghcr.io/marceltov/karakeep-trilium-sync:latest
        container_name: karakeep-trilium-sync
        restart: unless-stopped
        environment:
          KARAKEEP_API_ADDR: https://karakeep.example.com
          KARAKEEP_API_KEY: ${KARAKEEP_API_KEY}
          TRILIUM_SERVER_URL: http://trilium:8080
          TRILIUM_ETAPI_TOKEN: ${TRILIUM_ETAPI_TOKEN}
          TRILIUM_PARENT_NOTE: abc123XYZ
          TRILIUM_FOLDER: "%Y"
    ```

=== "Separate project"

    Otherwise, join Trilium's network. `docker network ls` lists it, usually `<trilium project>_default`:

    ```yaml
    services:
      karakeep-trilium-sync:
        image: ghcr.io/marceltov/karakeep-trilium-sync:latest
        container_name: karakeep-trilium-sync
        restart: unless-stopped
        environment:
          KARAKEEP_API_ADDR: https://karakeep.example.com
          KARAKEEP_API_KEY: ${KARAKEEP_API_KEY}
          TRILIUM_SERVER_URL: http://trilium:8080   # Trilium's container name
          TRILIUM_ETAPI_TOKEN: ${TRILIUM_ETAPI_TOKEN}
          TRILIUM_PARENT_NOTE: abc123XYZ
        networks: [trilium]

    networks:
      trilium:
        external: true
        name: trilium_default
    ```

=== "Public URLs"

    The sync only makes outgoing requests, so it can run anywhere that reaches both services over HTTPS:

    ```yaml
    services:
      karakeep-trilium-sync:
        image: ghcr.io/marceltov/karakeep-trilium-sync:latest
        container_name: karakeep-trilium-sync
        restart: unless-stopped
        environment:
          KARAKEEP_API_ADDR: https://karakeep.example.com
          KARAKEEP_API_KEY: ${KARAKEEP_API_KEY}
          TRILIUM_SERVER_URL: https://trilium.example.com
          TRILIUM_ETAPI_TOKEN: ${TRILIUM_ETAPI_TOKEN}
          TRILIUM_PARENT_NOTE: abc123XYZ
    ```

All settings are on the [Configuration](configuration.md) page.

## 5. Start it and check the log

```bash
docker compose up -d karakeep-trilium-sync
docker logs -f karakeep-trilium-sync
```

A healthy run logs one line every `SYNC_INTERVAL` (15 minutes by default):

```
INFO run finished: 0 new note(s)
```

Before you tag anything it says `no Karakeep tag 'trilium' yet; nothing to import` instead. That's fine too. If the log shows an error, see [Troubleshooting](operations.md#troubleshooting).

## 6. Try it

Tag a bookmark `trilium` in Karakeep and wait for Karakeep to finish crawling it. On the next run the log shows `imported '<title>' as <noteId>`, the note appears in Trilium, and the bookmark gets the tag `trilium-imported`.

To skip the wait, restart the container: it runs once at startup.

```bash
docker restart karakeep-trilium-sync
```

## 7. Instant imports with a webhook

Without this section a bookmark arrives with the next run, up to 15 minutes later. With it, Karakeep calls the sync when you tag a bookmark, and the note appears within seconds.

1. **Give the sync an address Karakeep can reach.** In the same Compose project or Docker network as Karakeep, that's the service name; otherwise publish the port and use the host's address. Port 8090 needs no exposure beyond Karakeep.

    ```yaml
      karakeep-trilium-sync:
        # ... as above ...
        environment:
          # ... as above ...
          WEBHOOK_URL: http://karakeep-trilium-sync:8090/webhook
          WEBHOOK_TOKEN: ${WEBHOOK_TOKEN}
          KARAKEEP_URL: https://karakeep.example.com   # if KARAKEEP_API_ADDR is an internal name
        ports: ["8090:8090"]   # only if Karakeep runs on another host
        healthcheck:
          test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8090/health')"]
    ```

2. **Let Karakeep call a private address.** Karakeep refuses to call private and internal addresses, and webhooks are no exception. On Karakeep's own containers (the web and workers services), add the sync's host name or IP, as it appears in `WEBHOOK_URL`, to `CRAWLER_ALLOWED_INTERNAL_HOSTNAMES` (comma-separated), e.g. `CRAWLER_ALLOWED_INTERNAL_HOSTNAMES: karakeep-trilium-sync`, and restart Karakeep. A public HTTPS address needs nothing here.

3. **Create the token** and put it in `.env`: `WEBHOOK_TOKEN=` followed by the output of `openssl rand -hex 32`.

4. **Let the sync register itself.** On startup it creates (or updates) its webhook in Karakeep, for the events *edited*, *crawled* and *ai tagged*, and logs `webhook created in Karakeep: …`. If Karakeep isn't up yet, it tries again with each periodic run. That needs an API key allowed to manage webhooks; a key created under *Settings → API Keys* with full access is. If the log says `could not register the webhook`, add it by hand under *Settings → Webhooks* in Karakeep, with the same URL, token and events.

Then tag a bookmark: the log shows `webhook for <id>: created` a moment after Karakeep finishes crawling. The hourly run stays on and catches anything a call missed, for example while the sync was restarting.

## Next steps

- How Reddit posts are imported: [Reddit](reddit.md).
- See what each kind of bookmark turns into: [What gets imported](what-gets-imported.md).
- Run it from cron, update it, fix errors: [Operations](operations.md).
