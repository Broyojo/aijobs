"""Eightfold PCSX careers sites, e.g. careers.qualcomm.com.

The board is the careers host and the Eightfold domain joined by a slash:
"careers.qualcomm.com/qualcomm.com". The search endpoint lists open jobs ten
at a time without descriptions; each job's details come from the position
endpoint, cached by job id and posted time so later runs only request new or
reposted jobs. (Microsoft's Eightfold site rate limits search, so it has its
own adapter that lists jobs from the sitemap.)
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..models import Job, html_to_text, to_utc_iso, workplace_from_text
from ._util import DetailCache, get

PAGE_SIZE = 10  # fixed by the site
# Qualcomm's site sits behind an AWS WAF rate rule that answers 405 with a
# captcha after roughly 1000 requests in a few minutes, so requests are paced
# and a blocked request waits for the block to lift.
REQUESTS_PER_SECOND = 2.5
BLOCK_WAIT = 60
BLOCK_RETRIES = 10


class _Pacer:
    def __init__(self, per_second: float) -> None:
        self.interval = 1 / per_second
        self.next = 0.0
        self.lock = threading.Lock()

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            slot = max(now, self.next)
            self.next = slot + self.interval
        time.sleep(max(0.0, slot - now))


def _get(client: httpx.Client, pacer: _Pacer, url: str, **kwargs) -> httpx.Response:
    for attempt in range(BLOCK_RETRIES + 1):
        pacer.wait()
        resp = get(client, url, **kwargs)
        blocked = resp.status_code == 405 or resp.headers.get("x-amzn-waf-action")
        if not blocked or attempt == BLOCK_RETRIES:
            return resp
        time.sleep(BLOCK_WAIT)
    raise AssertionError("unreachable")


def fetch(client: httpx.Client, board: str) -> list[Job]:
    host, domain = board.split("/", 1)
    site = f"https://{host}"
    pacer = _Pacer(REQUESTS_PER_SECOND)

    def search(start: int) -> dict:
        resp = _get(
            client,
            pacer,
            f"{site}/api/pcsx/search",
            params={"domain": domain, "query": "", "location": "", "start": start, "sort_by": "timestamp"},
        )
        resp.raise_for_status()
        return resp.json()["data"]

    first = search(0)
    total = first["count"]
    rows = list(first["positions"])
    with ThreadPoolExecutor(max_workers=4) as pool:
        for data in pool.map(search, range(PAGE_SIZE, total, PAGE_SIZE)):
            rows += data["positions"]
    listed = {r["id"]: r for r in rows}
    if len(listed) < total * 0.95:
        raise ValueError(f"{host} search returned {len(listed)} of {total} jobs")

    cache = DetailCache(f"eightfold-{domain}")

    def detail(row: dict) -> dict | None:
        key = f"{row['id']}:{row.get('postedTs') or ''}"
        cached = cache.get(key)
        if cached:
            return cached
        resp = _get(
            client,
            pacer,
            f"{site}/api/pcsx/position_details",
            params={"position_id": row["id"], "domain": domain, "hl": "en"},
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        data = resp.json()["data"]
        data.pop("positionExtraDetails", None)  # promotional videos, identical on every job
        data.pop("positionUserActions", None)
        cache.set(key, data)
        return data

    with ThreadPoolExecutor(max_workers=4) as pool:
        details = [d for d in pool.map(detail, listed.values()) if d]
    cache.save()
    if len(details) < len(listed) * 0.95:
        raise ValueError(f"{host}: only {len(details)} of {len(listed)} job pages loaded")

    jobs = []
    for d in details:
        jobs.append(
            Job(
                source_id=str(d["id"]),
                title=d["name"].strip(),
                url=d.get("publicUrl") or f"{site}{d['positionUrl']}",
                department=d.get("department") or None,
                locations=d.get("locations") or [],
                workplace_type=workplace_from_text(d.get("workLocationOption")),
                description=html_to_text(d.get("jobDescription")),
                posted_at=to_utc_iso(d["creationTs"] * 1000) if d.get("creationTs") else None,
                source_updated_at=to_utc_iso(d["postedTs"] * 1000) if d.get("postedTs") else None,
                raw=d,
            )
        )
    return jobs
