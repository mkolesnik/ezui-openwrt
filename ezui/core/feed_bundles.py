"""Block list bundle toggles shown on the adblock page."""

from __future__ import annotations

from typing import NamedTuple


class FeedBundle(NamedTuple):
    key: str
    label: str
    extra: str = ""


# Matches the static labels in adblock_feeds_block.html.
FEED_BUNDLE_TOGGLES: tuple[FeedBundle, ...] = (
    FeedBundle("recommended", "Recommended lists"),
    FeedBundle("kids", "Kid safety (porn, gambling)"),
    FeedBundle("privacy", "Privacy", " blocking"),
    FeedBundle("social", "Social network", " blocking"),
    FeedBundle("threat", "Malware and phishing", " blocking"),
)

FEED_BUNDLE_TOGGLE_KEYS: frozenset[str] = frozenset(b.key for b in FEED_BUNDLE_TOGGLES)

# Template: (tag, label, extra)
FEED_BUNDLES_TEMPLATE: list[tuple[str, str, str]] = [
    (b.key, b.label, b.extra) for b in FEED_BUNDLE_TOGGLES
]
