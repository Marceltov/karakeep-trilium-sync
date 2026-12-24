<p align="center"><img src="docs/logo.svg" width="120" alt=""></p>

# karakeep-trilium-sync

Copies bookmarks from [Karakeep](https://karakeep.app) into [Trilium](https://triliumnotes.org) as notes. Tag a bookmark `trilium` in Karakeep, from the browser extension or the phone's share sheet, and it shows up in Trilium with the article text Karakeep saved, its highlights, Karakeep's AI summary and a link back to the bookmark.

It's one small container that talks to both REST APIs. It needs a Karakeep API key and a Trilium ETAPI token. On its own it checks Karakeep every 15 minutes; give it a webhook address Karakeep can reach and it imports a bookmark seconds after you tag it.

**Documentation: https://karakeep-trilium-sync.marceltov.de/**

```yaml
services:
  karakeep-trilium-sync:
    image: ghcr.io/marceltov/karakeep-trilium-sync:latest
    container_name: karakeep-trilium-sync
    restart: unless-stopped
    environment:
      KARAKEEP_API_ADDR: https://karakeep.example.com
      KARAKEEP_API_KEY: ${KARAKEEP_API_KEY}
      TRILIUM_SERVER_URL: http://trilium:8080
      TRILIUM_ETAPI_TOKEN: ${TRILIUM_ETAPI_TOKEN}
      TRILIUM_PARENT_NOTE: abc123XYZ   # the note to put bookmarks under
      # optional, for instant imports: Karakeep calls this address
      WEBHOOK_URL: http://karakeep-trilium-sync:8090/webhook
      WEBHOOK_TOKEN: ${WEBHOOK_TOKEN}   # and allow the host in Karakeep, see Instant imports
```

- [Getting started](https://karakeep-trilium-sync.marceltov.de/getting-started/): from API keys to the first imported bookmark
- [Instant imports](https://karakeep-trilium-sync.marceltov.de/getting-started/#7-instant-imports-with-a-webhook): Karakeep calls the sync instead of waiting for the next run
- [Configuration](https://karakeep-trilium-sync.marceltov.de/configuration/): every setting, folders, labels and examples
- [Reddit](https://karakeep-trilium-sync.marceltov.de/reddit/): how Reddit posts are imported

## License

AGPL-3.0-or-later.
