"""Alibaba Group, roles outside mainland China only.

talent.alibaba.com is one job-search service for the whole group (Alibaba Cloud,
Qwen, Taobao, AliExpress, Amap, ...); the subsidiaries' career sites redirect
to it. It has two social-hire channels: the overseas one (English, mostly
roles abroad, a few in mainland China) and the Chinese one (thousands of
mainland roles, and the odd role abroad, e.g. Qwen research in Seattle, that
is not in the overseas channel). Both are read; a role is kept when any of its
locations is outside mainland China (Hong Kong, Macau and Taiwan count as
outside). Its campus channels list nothing outside campus season, and are read
too. `board` is unused (conventionally "alibaba").

Search results carry the full description and requirements, so no job page is
fetched. Which locations are mainland comes from the site's own region lookup:
a mainland city has a numeric Chinese administrative code, a foreign city a
letter code (HKG, USAWAWASEA, ...). Lookups are cached. Department is the
business group, read by listing one group at a time.
"""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..models import Job, to_utc_iso
from ._util import DetailCache

SITE = "https://talent.alibaba.com"
PAGE_SIZE = 100
# (channel, language, campus?)
CHANNELS = [
    ("group_overseas_official_site", "en", False),
    ("group_official_site", "zh", False),
    ("en_official_site", "en", True),
    ("campus_group_official_site", "zh", True),
]
# Numeric administrative codes for Taiwan, Hong Kong and Macau.
_NOT_MAINLAND_CODES = ("71", "81", "82")
_CJK = re.compile(r"[一-鿿]")
_PAY = re.compile(
    r"\$\s?(?P<low>\d[\d,]*(?:\.\d+)?)(?:\s*(?:/|per)\s*(?:year|hour))?\s*(?:-|–|—|to|and)\s*"
    r"\$\s?(?P<high>\d[\d,]*(?:\.\d+)?)\s*(?:/\s*|per\s+|an?\s+)?(?P<interval>year|hour|month|annum)?",
    re.I,
)


def _pay(job: Job) -> None:
    """US postings state base pay in prose: '... between $145,000 and $234,000/year.'"""
    for m in _PAY.finditer(job.description):
        before = job.description[max(0, m.start() - 160) : m.start()].lower()
        if not re.search(r"pay|salary|compensation|wage", before):
            continue
        low, high = float(m["low"].replace(",", "")), float(m["high"].replace(",", ""))
        interval = (m["interval"] or "").lower()
        job.comp_min, job.comp_max, job.comp_currency = low, high, "USD"
        job.comp_interval = interval if interval in ("hour", "month") else "hour" if high < 500 else "year"
        job.comp_summary = m[0].strip()
        return


class _Session:
    """The search service wants the session's XSRF token on every call."""

    def __init__(self, client: httpx.Client) -> None:
        # Own cookie jar: the shared client is used by other adapters at the same time.
        self.http = httpx.Client(timeout=client.timeout, headers=client.headers, follow_redirects=True)
        resp = self.http.get(f"{SITE}/en/off-campus/position-list")
        resp.raise_for_status()
        self.token = resp.cookies.get("XSRF-TOKEN") or self.http.cookies.get("XSRF-TOKEN")
        if not self.token:
            raise ValueError("talent.alibaba.com set no XSRF token")

    def post(self, path: str, body: dict):
        for attempt in range(6):
            try:
                resp = self.http.post(SITE + path, params={"_csrf": self.token}, json=body)
            except httpx.TransportError:
                if attempt == 5:
                    raise
                time.sleep(2**attempt)
                continue
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < 5:
                time.sleep(15 if resp.status_code == 429 else min(2 ** (attempt + 1), 30))
                continue
            resp.raise_for_status()
            data = resp.json()
            if not data.get("success"):
                raise ValueError(f"talent.alibaba.com {path}: {data.get('errorMsg') or data.get('errorCode')}")
            return data["content"]
        raise AssertionError("unreachable")

    def search(self, channel: str, language: str, page: int, **filters) -> dict:
        body = {
            "channel": channel,
            "language": language,
            "batchId": "",
            "categories": "",
            "deptCodes": [],
            "circleCodes": [],
            "key": "",
            "pageIndex": page,
            "pageSize": PAGE_SIZE,
            "regions": "",
            "subCategories": "",
            "shareType": "",
            "shareId": "",
            "myReferralShareCode": "",
            **filters,
        }
        return self.post("/position/search", body) or {}

    def search_all(self, channel: str, language: str, **filters) -> list[dict]:
        first = self.search(channel, language, 1, **filters)
        total = first.get("totalCount") or 0
        rows = list(first.get("datas") or [])
        pages = range(2, -(-total // PAGE_SIZE) + 1)
        with ThreadPoolExecutor(max_workers=4) as pool:
            for data in pool.map(lambda p: self.search(channel, language, p, **filters), pages):
                rows += data.get("datas") or []
        if len({r["id"] for r in rows}) < total * 0.95:
            raise ValueError(f"talent.alibaba.com {channel}: listed {len(rows)} of {total} jobs")
        return rows

    def region(self, name: str, language: str) -> dict | None:
        """The site's region record for a location name: {'name', 'code'}, or None."""
        hits = self.post("/region/search", {"key": name, "language": language}) or []
        exact = [h for h in hits if h.get("name") == name]
        return (exact or hits[:1] or [None])[0]


def fetch(client: httpx.Client, board: str) -> list[Job]:
    session = _Session(client)
    try:
        return _fetch(session)
    finally:
        session.http.close()


def _fetch(session: _Session) -> list[Job]:
    rows: dict[int, tuple[dict, str, str, bool]] = {}
    for channel, language, campus in CHANNELS:
        for r in session.search_all(channel, language):
            rows.setdefault(r["id"], (r, channel, language, campus))
    if not rows:
        raise ValueError("talent.alibaba.com listed no jobs")

    # Mainland or not, per location name, from the site's region lookup.
    cache = DetailCache("alibaba-regions")
    names = {(loc, lang) for r, _, lang, _ in rows.values() for loc in r.get("workLocations") or []}

    def lookup(key: tuple[str, str]) -> tuple[tuple[str, str], dict | None]:
        name, language = key
        cache_key = f"{language}:{name}"
        hit = cache.get(cache_key)
        if hit is None:
            hit = session.region(name, language) or {}
            if hit:
                cache.set(cache_key, hit)
        return key, hit or None

    with ThreadPoolExecutor(max_workers=4) as pool:
        regions = dict(pool.map(lookup, names))

    def mainland(name: str, language: str) -> bool:
        hit = regions.get((name, language))
        if not hit:
            # Unknown to the lookup: a Chinese-language name is most likely a mainland city.
            return bool(_CJK.search(name)) and not re.search("香港|澳门|台湾|台北", name)
        code = str(hit.get("code") or "")
        return code.isdigit() and not code.startswith(_NOT_MAINLAND_CODES)

    kept = {
        pid: v
        for pid, v in rows.items()
        if any(not mainland(loc, v[2]) for loc in v[0].get("workLocations") or [])
    }

    # English names for the few roles abroad that only the Chinese channel lists.
    english: dict[str, str] = {}
    chinese_names = {loc for r, _, lang, _ in kept.values() if lang == "zh" for loc in r.get("workLocations") or []}
    for name in chinese_names:
        hit = cache.get(f"en:{name}")
        if hit is None:
            hit = session.region(name, "en") or {}
            if hit:
                cache.set(f"en:{name}", hit)
        if hit.get("name"):
            english[name] = hit["name"]
    cache.save()

    # Business group of each role, by listing the overseas channel one group at a time.
    group: dict[int, str] = {}
    circles = session.post("/category/unified/circles", {"channel": CHANNELS[0][0], "language": "en"}) or []
    for parent in circles:
        for circle in parent.get("children") or []:
            for r in session.search_all(CHANNELS[0][0], "en", circleCodes=[circle["circleCode"]]):
                group.setdefault(r["id"], circle["name"])
    # Job category (Engineering, BD, Sales, ...) the same way; some roles have none.
    category: dict[int, str] = {}
    for cat in session.post("/category/list", {"channel": CHANNELS[0][0], "language": "en"}) or []:
        for r in session.search_all(CHANNELS[0][0], "en", categories=cat["code"]):
            category.setdefault(r["id"], cat["name"])

    jobs = []
    for pid, (r, channel, language, campus) in kept.items():
        locations = [english.get(loc, loc).replace("\xa0", " ").strip() for loc in r.get("workLocations") or []]
        requirements = []
        if (r.get("experience") or {}).get("from"):
            exp = r["experience"]
            requirements.append(f"Experience: {exp['from']}" + (f"-{exp['to']}" if exp.get("to") else "+") + " years")
        if r.get("degree"):
            requirements.append(f"Degree: {r['degree']}")
        sections = [
            (r.get("description") or "").strip(),
            "Requirements:\n" + r["requirement"].strip() if (r.get("requirement") or "").strip() else "",
            "\n".join(requirements),
        ]
        title = r["name"].strip()
        prefix = "/en" if language == "en" else ""
        intern = campus and bool(re.search("intern|实习", r.get("batchName") or "", re.I))
        kind = "campus" if campus else "off-campus"
        job = Job(
            source_id=str(pid),
            title=title,
            url=f"{SITE}{prefix}/{kind}/position-detail?positionId={pid}",
            department=group.get(pid) or (title.split("-", 1)[0].strip() if "-" in title else None),
            team=category.get(pid) or r.get("categoryName") or None,
            locations=locations,
            employment_type="intern" if intern else None,
            employment_type_source="ats" if intern else None,
            description="\n\n".join(s for s in sections if s),
            posted_at=to_utc_iso(r.get("publishTime")),
            source_updated_at=to_utc_iso(r.get("modifyTime")),
            raw=r,
        )
        _pay(job)
        jobs.append(job)
    return jobs
