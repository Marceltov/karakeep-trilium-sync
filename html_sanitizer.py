# SPDX-License-Identifier: AGPL-3.0-or-later
#
# karakeep-trilium-sync — copy Karakeep bookmarks into Trilium notes.
# Copyright (C) 2026 Marcel Bruckner
#
# This program is free software: you can redistribute it and/or modify it under
# the terms of the GNU Affero General Public License as published by the Free
# Software Foundation, either version 3 of the License, or (at your option) any
# later version.
#
# This program is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
# PARTICULAR PURPOSE. See the GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License along
# with this program. If not, see <https://www.gnu.org/licenses/>.

"""Karakeep's article HTML, cleaned before it is stored in Trilium."""

import html
from html.parser import HTMLParser

_DROP_WITH_CONTENT = {"script", "style"}  # the parser always finds their end, even if unclosed
# Only the tag: what's inside is fallback content, and an unclosed one mustn't eat the article.
_DROP_TAG = {"iframe", "object", "noscript", "template", "embed", "link", "meta", "base", "frame"}


class _Sanitizer(HTMLParser):
    """Re-serializes HTML without scripts, styles, frames, on* handlers and javascript: URLs."""

    def __init__(self):
        """An empty output and no open dropped element."""
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skipping: list[str] = []  # open elements whose content is dropped

    def _tag(self, tag, attrs, close=""):
        """Write a tag without event handlers and script URLs."""
        kept = []
        for name, value in attrs:
            plain = "".join((value or "").split()).lower()
            if name.startswith("on") or plain.startswith(("javascript:", "vbscript:")):
                continue
            kept.append(f" {name}" if value is None else f' {name}="{html.escape(value)}"')
        self.out.append(f"<{tag}{''.join(kept)}{close}>")

    def handle_starttag(self, tag, attrs):
        """Keep the tag unless it's dropped or inside a dropped element."""
        if self.skipping or tag in _DROP_WITH_CONTENT:
            if tag in _DROP_WITH_CONTENT:
                self.skipping.append(tag)
        elif tag not in _DROP_TAG:
            self._tag(tag, attrs)

    def handle_startendtag(self, tag, attrs):
        """Keep a self-closing tag unless it's dropped."""
        if not self.skipping and tag not in _DROP_TAG | _DROP_WITH_CONTENT:
            self._tag(tag, attrs, " /")

    def handle_endtag(self, tag):
        """Close a kept tag, or leave a dropped element."""
        if self.skipping:
            if tag == self.skipping[-1]:
                self.skipping.pop()
        elif tag not in _DROP_TAG | _DROP_WITH_CONTENT:
            self.out.append(f"</{tag}>")

    def handle_data(self, data):
        """Text, escaped; raw-text frame content, sanitized as HTML."""
        if self.skipping:
            return
        if getattr(self, "cdata_elem", None) not in (None, "script", "style"):
            # Python 3.14+ reads iframe/noscript/... content as raw text: it is HTML,
            # and with an unclosed tag it is the rest of the article.
            self.out.append(sanitize_html(data))
        else:
            self.out.append(html.escape(data, quote=False))


def sanitize_html(markup: str) -> str:
    """Karakeep's article HTML, safe to store.

    Trilium stores ETAPI content as given (apps/server/src/etapi/notes.ts ->
    createNewNote); only its web client sanitizes when rendering, while share
    pages of old versions, exports and API readers such as trilium-mcp get it raw.
    """
    parser = _Sanitizer()
    parser.feed(markup)
    parser.close()
    return "".join(parser.out)
