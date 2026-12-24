# Reddit

Karakeep crawls Reddit posts itself: a Reddit bookmark gets the post's title, author, the subreddit as publisher (`r/…`), the publish date and the post with its top comments as article text. The homelab runs this from a fork with [karakeep-app/karakeep#3222](https://github.com/karakeep-app/karakeep/pull/3222); once a Karakeep release includes it, the official image does the same.

The sync treats a Reddit bookmark like any link: the note holds what Karakeep stored, labelled `#fetchedVia=karakeep`. If Karakeep's crawl produced nothing, the note holds just the link, labelled `#fetchedVia=link-only`; [fetch it again](what-gets-imported.md#fetching-a-link-only-note-again) once Karakeep can crawl it.
