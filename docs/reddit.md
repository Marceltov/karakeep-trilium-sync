# Reddit

Reddit shows crawlers, Karakeep's included, a cookie and login page instead of the post, so Karakeep's capture of a Reddit post is useless. Reddit shut down its RSS feeds in November 2026 and doesn't give new apps API access, so the sync fetches Reddit posts through [sharp-search](https://github.com/Belluxx/sharp-search), which reads pages behind such walls.

With `SHARP_SEARCH_URL` set, the sync ignores Karakeep's capture of a Reddit post and asks sharp-search's `fetch` tool for the page instead. sharp-search returns Markdown, which the sync turns into formatted text: headings, bold, lists, tables and links, with links within Reddit made absolute. HTML inside the page is shown as text, never run. The note holds the post, with subreddit, author and age under its title, and the comments, each under its author; Reddit's menus, ads, login prompt and footer are left out. The post's images are stored in Trilium and its videos stay links (see [Images and videos](what-gets-imported.md#images-and-videos)); avatars, the subreddit icon, ad media and gallery backdrops are left out, and of an image Reddit shows as a preview and in full only the full one is kept. It is labelled `#fetchedVia=sharp-search`.

That cleanup follows Reddit's page layout of December 2026 and may let some clutter through when Reddit changes it. Share links from the app (`/r/…/s/…`) work too: sharp-search resolves them itself.

If sharp-search can't be reached (not started yet, a timeout), the bookmark waits for the next run. The sync waits 10 seconds between two Reddit posts: fetched faster, Reddit starts answering with its "Prove your humanity" bot check. Without `SHARP_SEARCH_URL`, or if sharp-search can't fetch the post or gets that bot check, the bookmark becomes a note holding just the link, labelled `#fetchedVia=link-only`, like a link whose crawl failed. It isn't retried by itself; [fetch it again](what-gets-imported.md#fetching-a-link-only-note-again) by hand. Link posts carry only the link, so open or fetch the linked article yourself.

## Running sharp-search

Run sharp-search's image next to the sync, in the same compose project, with its HTTP transport:

```yaml
services:
  sharp-search:
    image: ghcr.io/belluxx/sharp-search-mcp:latest
    command: ["--http"]
    restart: unless-stopped

  karakeep-trilium-sync:
    # ...
    environment:
      SHARP_SEARCH_URL: http://sharp-search:8080/mcp
```

sharp-search serves MCP over Streamable HTTP at `/mcp` on port 8080. It refuses requests from browsers on other sites, so keep it off public networks; the sync talks to it directly and sends no `Origin`.
