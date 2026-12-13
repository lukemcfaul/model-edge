"""A small caching, throttled HTTP client for the two live feeds.

`hoops.scrape.base.Client` does this job in the model stack, but it caches into
**cbb-rapm's** `data/raw/<source>/` and that repo is read-only from here, so this
is the same shape of client pointed at `$MODEL_EDGE_DATA/cache/<source>/`:

* a descriptive User-Agent;
* >= `min_interval` seconds between requests to the same host;
* every response body cached under `cache/<source>/<key>.json`, so a re-run the
  same day spends no API credits (`refresh=True` forces a live call);
* The Odds API's `x-requests-*` credit headers captured off the last live
  response (`last_quota()`), exactly as `hoops.scrape.theodds` does.

Neither feed needs robots gating: the ESPN `site.api` endpoints are the public
JSON the model stack already crawls, and The Odds API is a keyed API that serves
no `/robots.txt`.

**API keys never reach the cache key, the log, or a printed URL.**
"""
from __future__ import annotations

import json
import time
import urllib.parse
from pathlib import Path

import requests

from . import config

_QUOTA: dict[str, str] = {}


def last_quota() -> dict[str, str]:
    """Credit headers from the most recent *live* keyed call (`{}` if cached).

    Keys: `requests_remaining`, `requests_used`, `requests_last`.
    """
    return dict(_QUOTA)


def _capture(resp, *_a, **_kw):
    got = {k.lower()[len("x-requests-"):].replace("-", "_"): v
           for k, v in resp.headers.items() if k.lower().startswith("x-requests-")}
    if got:
        _QUOTA.clear()
        _QUOTA.update(got)
    return resp


def _redact(url: str) -> str:
    """Strip any apiKey from a URL before it is printed or logged."""
    return url.split("apiKey=")[0].rstrip("?&") + ("apiKey=***" if "apiKey=" in url else "")


class Client:
    """One source's cache namespace plus a per-host throttle."""

    _last_hit: dict[str, float] = {}

    def __init__(self, source: str, min_interval: float = 1.0, timeout: float = 60.0):
        self.source = source
        self.dir: Path = config.cache_dir() / source
        self.min_interval = min_interval
        self.timeout = timeout
        self.requests_made = 0
        self.session = requests.Session()
        self.session.headers["User-Agent"] = config.USER_AGENT
        self.session.hooks["response"].append(_capture)

    def _throttle(self, host: str) -> None:
        wait = self._last_hit.get(host, -1e9) + self.min_interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last_hit[host] = time.monotonic()

    def get_json(self, url: str, params: dict | None = None, *, cache_key: str,
                 refresh: bool = False):
        """GET `url` and parse JSON, serving `cache/<source>/<cache_key>.json` when present."""
        path = self.dir / f"{cache_key}.json"
        if path.exists() and not refresh:
            return json.loads(path.read_text())
        host = urllib.parse.urlsplit(url).netloc
        self._throttle(host)
        resp = self.session.get(url, params=params, timeout=self.timeout)
        self.requests_made += 1
        resp.raise_for_status()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        tmp.write_bytes(resp.content)
        tmp.replace(path)
        return json.loads(resp.content)
