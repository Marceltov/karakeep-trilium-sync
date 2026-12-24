# What gets imported

Each bookmark becomes one text note, titled with the bookmark's title (or the page title, or the URL).

| Bookmark | Note content | Labels |
|---|---|---|
| Link, crawled | Source link, author, publisher and publish date, then the article as Karakeep extracted it | `#karakeepId`, `#sourceUrl`, `#fetchedOn` (crawl date), `#fetchedVia=karakeep` |
| Link, crawl failed | Just the source link | `#karakeepId`, `#sourceUrl`, `#fetchedVia=link-only` |
| Link, still crawling | Nothing yet; retried on the next run | |
| Reddit post | The post and its comments, fetched through sharp-search, as formatted text; just the link without it, see [Reddit](reddit.md) | `#karakeepId`, `#sourceUrl`, `#fetchedOn`, `#fetchedVia=sharp-search`, or `#fetchedVia=link-only` |
| Text | The text, as paragraphs | `#karakeepId`, `#sourceUrl` if set |
| PDF or image | The text Karakeep extracted; the file stays in Karakeep | `#karakeepId`, `#sourceUrl` if set, `#fetchedOn`, `#fetchedVia=karakeep` |

The bookmark's own note, if you wrote one, is quoted at the top. Your `TRILIUM_NOTE_LABELS` are added after these labels.

## Images and videos

A new note carries its media inside Trilium, so it still shows them when the original site is gone:

- **Images** in the article or the Reddit post are downloaded and stored as image attachments of the note, which shows them from there. An image over 10 MB, one that isn't an image, an SVG, or one that can't be downloaded stays a link to its original address.
- **Videos** up to `MAX_VIDEO_MB` (50 MB by default) are stored as file attachments. The note keeps the link to the original and gets a link to the stored file next to it. Videos come from `<video>` elements in the article (Trilium's editor can't show those, so they become links), from links to video files (`.mp4`, `.webm`, `.mov`), streams (`.m3u8`, `.mpd`) and Reddit's `v.redd.it`, and from a video Karakeep downloaded for the bookmark. Streams are fetched with yt-dlp, which prefers 720p; a stream that grows past the limit while downloading is dropped. A larger video, or one that fails, stays a link.

Media is fetched only from public addresses: an address on the local network, loopback or link-local is refused, at every redirect too, so a web page can't make the sync read from inside your network. A download that fails is logged as a warning and never stops the import.

This costs space: every stored image and video lives in Trilium's database and its backups, up to 50 MB per video. Set `MAX_VIDEO_MB=0` to store no videos. Only new imports get media; notes imported before keep their links.

## Fetching a link-only note again

A note labelled `#fetchedVia=link-only` holds just the link: Karakeep's crawl failed, or a Reddit post couldn't be fetched (sharp-search failed or `SHARP_SEARCH_URL` is not set). The sync doesn't retry it by itself. To fetch one again:

1. In Trilium, find these notes with the search `#fetchedVia=link-only` and delete the one to refetch.
2. In Karakeep, remove the done tag (`trilium-imported`) from its bookmark.

The next run imports the bookmark again.

Highlights and Karakeep's AI tags and summaries aren't copied.

## Each bookmark once

After importing, the sync tags the bookmark `KARAKEEP_DONE_TAG` and skips it from then on.

Independently of that tag, a bookmark that already has a note with its `#karakeepId` below the parent is never imported again. If a run fails after creating the note but before tagging the bookmark, the next run only adds the tag. The same holds with an empty done tag.

To import a bookmark again, delete its note in Trilium, then remove the done tag in Karakeep.

## Timing

Each run goes through every bookmark with the tag (or in the list) and imports everything pending, however much that is. A new note goes into the folder for the day it's *imported*, not the day it was bookmarked.
