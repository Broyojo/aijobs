"""IBM Careers.

ibm.com/careers searches IBM's site-wide search service, which returns every
job's full text (as one plain-text block, without paragraph breaks) along with
its location, category and work arrangement, 100 jobs per request. The job
pages themselves (careers.ibm.com, an Avature site) turn away automated
requests, so nothing is read from them.
"""

from __future__ import annotations

import time

import httpx

from ..models import Job, workplace_from_text

SEARCH = "https://www-api.ibm.com/search/api/v2"
PAGE_SIZE = 100  # the most the service allows
# The service only returns fields it has allow-listed; these are the useful ones.
FIELDS = [
    "_id", "title", "url", "dcdate", "body",
    "field_text_01",  # job id
    "field_keyword_05",  # country
    "field_keyword_08",  # job category
    "field_keyword_17",  # work arrangement: Hybrid | Remote | (blank)
    "field_keyword_18",  # Professional | Entry Level | Internship
    "field_keyword_19",  # "City, CC" or "Multiple Cities"
    "field_keyword_20",  # hiring legal entity
    "field_keyword_21",  # cities
    "field_keyword_23",  # skills
]


def _post(client: httpx.Client, body: dict) -> dict:
    for attempt in range(6):
        try:
            resp = client.post(SEARCH, json=body)
        except httpx.TransportError:
            if attempt == 5:
                raise
            time.sleep(2**attempt)
            continue
        if resp.status_code == 429 and attempt < 5:
            time.sleep(15)
        elif resp.status_code >= 500 and attempt < 5:
            time.sleep(2**attempt)
        else:
            resp.raise_for_status()
            return resp.json()["hits"]
    raise AssertionError("unreachable")


def _description(s: dict) -> str:
    """The body ends with the listing's facets run together ("United States Software Engineering
    Hybrid Professional ..."); cut that tail off where it starts."""
    body = (s.get("body") or "").replace("\xa0", " ").strip()
    tail = " ".join(v for v in (s.get("field_keyword_05"), s.get("field_keyword_08")) if v)
    cut = body.rfind(" " + tail + " ") if tail else -1
    return body[:cut].strip() if cut > len(body) // 3 else body


def _locations(s: dict) -> list[str]:
    where = s.get("field_keyword_19") or ""
    cities = s.get("field_keyword_21") or []
    country = s.get("field_keyword_05")
    if where and where != "Multiple Cities":
        return [where]
    if cities:
        return [f"{city}, {country}" if country else city for city in cities]
    return [country] if country else []


def fetch(client: httpx.Client, board: str) -> list[Job]:
    hits = []
    total = None
    offset = 0
    while total is None or offset < total:
        page = _post(
            client,
            {
                "appId": "careers",
                "scopes": ["careers2"],
                "query": {"bool": {"must": []}},
                "size": PAGE_SIZE,
                "from": offset,
                "lang": "zz",
                "sort": [{"dcdate": "desc"}, {"_id": "asc"}],
                "_source": FIELDS,
            },
        )
        total = page["total"]["value"]
        hits += page["hits"]
        if not page["hits"]:
            break
        offset += PAGE_SIZE
    if not hits:
        raise ValueError("IBM careers search returned no jobs")
    if len({h["_id"] for h in hits}) < total * 0.95:
        raise ValueError(f"IBM careers search returned {len(hits)} of {total} jobs")

    jobs = {}
    for h in hits:
        s = h["_source"]
        job_id = str(s.get("field_text_01") or h["_id"])
        level = s.get("field_keyword_18")
        jobs[job_id] = Job(
            source_id=job_id,
            title=s["title"].strip(),
            url=s.get("url") or f"https://careers.ibm.com/careers/JobDetail?jobId={job_id}",
            department=s.get("field_keyword_08"),
            locations=_locations(s),
            workplace_type=workplace_from_text(s.get("field_keyword_17")),
            employment_type="intern" if level == "Internship" else None,
            employment_type_source="ats" if level == "Internship" else None,
            description=_description(s),
            posted_at=f"{s['dcdate']}T00:00:00Z" if s.get("dcdate") else None,
            raw=s,
        )
    return list(jobs.values())
