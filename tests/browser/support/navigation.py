"""Navigation helpers with optional cache busting."""

from __future__ import annotations

import itertools
import time
from urllib.parse import urljoin, urlsplit, urlunsplit

from playwright.sync_api import Page
from tests.browser.support.config import BrowserConfig


def goto(page: Page, cfg: BrowserConfig, path: str) -> None:
    url = urljoin(cfg.base_url + "/", path.lstrip("/"))
    if cfg.cache_bust:
        url = _cache_bust(url)
    page.goto(url, wait_until="load")


_STAMP = itertools.count(1)


def _cache_bust(url: str) -> str:
    parts = urlsplit(url)
    query = parts.query
    stamp = f"{int(time.time())}-{next(_STAMP)}"
    extra = f"v={stamp}"
    query = f"{query}&{extra}" if query else extra
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))
