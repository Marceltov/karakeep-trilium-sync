# What gets imported

Each bookmark becomes one text note, titled with the bookmark's title (or the page title, or the URL).

| Bookmark | Note content | Labels |
|---|---|---|
| Link, crawled | Source link, author, publisher and publish date, then the article as Karakeep extracted it, without scripts, styles, frames, `on…` handlers and `javascript:` links | `#karakeepId`, `#sourceUrl`, `#fetchedOn` (crawl date), `#fetchedVia=karakeep` |
| Link, crawl failed | Just the source link | `#karakeepId`, `#sourceUrl`, `#fetchedVia=link-only` |
| Link, still crawling | Nothing yet; retried on the next run | |
| Text | The text, as paragraphs | `#karakeepId`, `#sourceUrl` if set |
| PDF or image | The text Karakeep extracted; the file stays in Karakeep | `#karakeepId`, `#sourceUrl` if set, `#fetchedOn`, `#fetchedVia=karakeep` |

Every note starts with a link back to the bookmark in Karakeep. The bookmark's own note, if you wrote one, is quoted below it, followed by the source link and details from the table. Then come Karakeep's AI summary, if the bookmark has one, and your highlights in the order they appear in the text, each with its comment, and then the content itself.

Karakeep writes summaries only if its `INFERENCE_ENABLE_AUTO_SUMMARIZATION` is on (it's off by default), or when you ask for one on the bookmark. Images in the article stay links to their original URLs; nothing is downloaded into Trilium. Your `TRILIUM_NOTE_LABELS` are added after these labels.

## Fetching a link-only note again

A note labelled `#fetchedVia=link-only` holds just the link: Karakeep's crawl failed or produced no article. The sync doesn't retry it by itself. To fetch one again:

1. In Trilium, find these notes with the search `#fetchedVia=link-only` and delete the one to refetch.
2. In Karakeep, remove the done tag (`trilium-imported`) from its bookmark.

The next run imports the bookmark again.

## Each bookmark once

After importing, the sync tags the bookmark `KARAKEEP_DONE_TAG` and skips it from then on.

Independently of that tag, a bookmark that already has a note with its `#karakeepId` below the parent is never imported again. If a run fails after creating the note but before tagging the bookmark, the next run only adds the tag. The same holds with an empty done tag.

To import a bookmark again, delete its note in Trilium, then remove the done tag in Karakeep.

## Later changes

A note is written once. Highlights, a summary or edits added in Karakeep after the import don't reach it, and deleting the bookmark leaves the note. To bring in what changed, re-import the bookmark as above.

## Timing

Each run goes through every bookmark with the tag (or in the list) and imports everything pending, however much that is. A new note goes into the folder for the day it's *imported*, not the day it was bookmarked.
