"""Tencent, roles outside mainland China only.

Tencent posts its international roles on Workday (tenant "tencent", site
"Tencent_Careers"); that site also carries a few dozen mainland roles, which are
dropped. Roles in mainland China live on careers.tencent.com, Tencent's own
site, and are not tracked. That site also lists a handful of Hong Kong roles
that are not on Workday, so those are read from it too. `board` is unused
(conventionally "tencent").

Workday's job list has no descriptions, so each job page is fetched once and
cached for REFRESH_DAYS. Department is the Workday job family (read by listing
one job family at a time), team is the business group (CSIG, IEG, ...) that
careers.tencent.com gives for the same posting, and an internship is whatever
Workday files under the "Intern" worker type.
"""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..models import Job, employment_type_from_text, html_to_text, to_utc_iso, workplace_from_text
from ._util import DetailCache, get

WORKDAY = "https://tencent.wd1.myworkdayjobs.com/wday/cxs/tencent/Tencent_Careers"
SITE = "https://careers.tencent.com/tencentcareer/api/post"
PAGE_SIZE = 20
SITE_PAGE_SIZE = 1000
REFRESH_DAYS = 14
# careers.tencent.com files Hong Kong (and Macau, Taiwan) under country "China".
NOT_MAINLAND = {"Hong Kong", "Macau", "Macao", "Taipei", "Taiwan"}

_PAY = re.compile(
    r"\$\s?(?P<low>\d[\d,]*(?:\.\d+)?)(?:\s*(?:/|per)\s*(?:year|hour))?\s*(?:-|–|—|to|and)\s*"
    r"\$\s?(?P<high>\d[\d,]*(?:\.\d+)?)\s*(?:/\s*|per\s+|an?\s+)?(?P<interval>year|hour|month|annum)?",
    re.I,
)


def _pay(job: Job) -> None:
    """US postings state base pay in prose: '... is $80,168.00 to $95,000.00 per year.'"""
    for m in _PAY.finditer(job.description):
        before = job.description[max(0, m.start() - 120) : m.start()].lower()
        if not re.search(r"pay|salary|compensation|wage", before):
            continue
        low, high = float(m["low"].replace(",", "")), float(m["high"].replace(",", ""))
        interval = (m["interval"] or "").lower()
        job.comp_min, job.comp_max, job.comp_currency = low, high, "USD"
        job.comp_interval = interval if interval in ("hour", "month") else "hour" if high < 500 else "year"
        job.comp_summary = m[0].strip()
        return


def _mainland(location: str) -> bool:
    return location.startswith("China")


def _place(location: str) -> str:
    """'US-California-Palo Alto' -> 'Palo Alto, California, US'."""
    return ", ".join(part.strip() for part in reversed(location.split("-")) if part.strip())


def _post(client: httpx.Client, body: dict) -> dict:
    headers = {"Accept": "application/json"}
    for attempt in range(8):
        try:
            resp = client.post(f"{WORKDAY}/jobs", json=body, headers=headers)
        except httpx.TransportError:
            if attempt == 7:
                raise
            time.sleep(2**attempt)
            continue
        if resp.status_code == 429 and attempt < 7:
            time.sleep(10 + 5 * attempt)
        elif resp.status_code >= 500 and attempt < 7:
            time.sleep(min(2**attempt, 30))
        else:
            resp.raise_for_status()
            return resp.json()
    raise AssertionError("unreachable")


def _site_posts(client: httpx.Client) -> list[dict]:
    """Every posting on careers.tencent.com (a few thousand, mostly mainland China)."""
    posts: list[dict] = []
    page = 1
    while True:
        params = {"timestamp": int(time.time() * 1000), "pageIndex": page, "pageSize": SITE_PAGE_SIZE, "language": "en-us", "area": "us"}
        resp = get(client, f"{SITE}/Query", params=params)
        resp.raise_for_status()
        data = resp.json()["Data"]
        posts += data.get("Posts") or []
        if page * SITE_PAGE_SIZE >= data["Count"]:
            break
        page += 1
    if len(posts) < data["Count"] * 0.95:
        raise ValueError(f"careers.tencent.com listed {len(posts)} of {data['Count']} posts")
    return posts


def _workday_listing(client: httpx.Client) -> tuple[dict[str, dict], dict[str, str], set[str]]:
    """All Workday postings by path, the job family of each, and the paths that are internships."""
    first = _post(client, {"appliedFacets": {}, "limit": PAGE_SIZE, "offset": 0, "searchText": ""})
    total = first["total"]
    facets = {f["facetParameter"]: f.get("values") or [] for f in first.get("facets") or []}
    queries: list[tuple[str, dict, int]] = [("", {}, total)]
    queries += [(v["descriptor"], {"jobFamilyGroup": [v["id"]]}, v["count"]) for v in facets.get("jobFamilyGroup", [])]
    queries += [("intern", {"workerSubType": [v["id"]]}, v["count"]) for v in facets.get("workerSubType", []) if "intern" in v["descriptor"].lower()]
    requests = [(label, f, offset) for label, f, count in queries for offset in range(0, count, PAGE_SIZE)]

    def page(args: tuple[str, dict, int]) -> tuple[str, list[dict]]:
        label, f, offset = args
        if not f and offset == 0:
            return label, first.get("jobPostings") or []
        data = _post(client, {"appliedFacets": f, "limit": PAGE_SIZE, "offset": offset, "searchText": ""})
        return label, data.get("jobPostings") or []

    postings: dict[str, dict] = {}
    family: dict[str, str] = {}
    interns: set[str] = set()
    with ThreadPoolExecutor(max_workers=4) as pool:
        for label, rows in pool.map(page, requests):
            for r in rows:
                path = r.get("externalPath")
                if not path:
                    continue
                if label == "":
                    postings[path] = r
                elif label == "intern":
                    interns.add(path)
                else:
                    family[path] = label
    if len(postings) < total * 0.95:
        raise ValueError(f"Tencent Workday listed {len(postings)} of {total} jobs")
    return postings, family, interns


def fetch(client: httpx.Client, board: str) -> list[Job]:
    postings, family, interns = _workday_listing(client)
    site_posts = _site_posts(client)
    business_group = {
        p["PostURL"].split("/job/", 1)[-1]: p["BGName"] for p in site_posts if p.get("BGName") and "myworkdayjobs" in (p.get("PostURL") or "")
    }
    # The list gives one location, or "N Locations"; skip the page of a job that is plainly mainland-only.
    wanted = [path for path, r in postings.items() if not _mainland(r.get("locationsText") or "")]

    cache = DetailCache("tencent")

    def detail(path: str) -> tuple[str, dict | None]:
        data = cache.get_fresh(path, REFRESH_DAYS)
        if not data:
            resp = get(client, WORKDAY + path, headers={"Accept": "application/json"})
            if resp.status_code == 404:
                return path, None
            resp.raise_for_status()
            data = resp.json()["jobPostingInfo"]
            cache.set_dated(path, data)
        return path, data

    def site_detail(post_id: str) -> dict | None:
        data = cache.get_fresh(f"site:{post_id}", REFRESH_DAYS)
        if not data:
            resp = get(client, f"{SITE}/ByPostId", params={"timestamp": int(time.time() * 1000), "postId": post_id, "language": "en-us"})
            resp.raise_for_status()
            data = resp.json().get("Data")
            if data:
                cache.set_dated(f"site:{post_id}", data)
        return data

    # Postings that exist only on careers.tencent.com but are outside the mainland (Hong Kong).
    site_only = [
        p["PostId"]
        for p in site_posts
        if "myworkdayjobs" not in (p.get("PostURL") or "") and (p.get("CountryName") != "China" or p.get("LocationName") in NOT_MAINLAND)
    ]

    post_country = {str(p["PostId"]): p.get("CountryName") for p in site_posts}
    with ThreadPoolExecutor(max_workers=4) as pool:
        details = list(pool.map(detail, wanted))
        site_details = [d for d in pool.map(site_detail, site_only) if d]
    cache.save()
    loaded = [(p, d) for p, d in details if d]
    if len(loaded) < len(wanted) * 0.95:
        raise ValueError(f"Tencent Workday: only {len(loaded)} of {len(wanted)} job pages loaded")

    jobs = []
    for path, d in loaded:
        raw_locations = [d["location"]] if d.get("location") else []
        raw_locations += [loc for loc in d.get("additionalLocations") or [] if loc not in raw_locations]
        if raw_locations and all(_mainland(loc) for loc in raw_locations):
            continue
        if path in interns:
            employment, source = "intern", "ats"
        else:
            employment = employment_type_from_text(d.get("timeType"))
            source = "ats" if employment else None
        job = Job(
            source_id=d.get("jobReqId") or d["id"],
            title=d["title"].strip(),
            url=d["externalUrl"],
            department=family.get(path),
            team=business_group.get(path.split("/job/", 1)[-1]),
            locations=[_place(loc) for loc in raw_locations],
            workplace_type=workplace_from_text(d.get("remoteType")),
            employment_type=employment,
            employment_type_source=source,
            description=html_to_text(d.get("jobDescription")),
            posted_at=to_utc_iso(d.get("startDate")),
            raw=d,
        )
        _pay(job)
        jobs.append(job)

    for d in site_details:
        sections = [
            "Responsibilities:\n" + d["Responsibility"].strip() if (d.get("Responsibility") or "").strip() else "",
            "Requirements:\n" + d["Requirement"].strip() if (d.get("Requirement") or "").strip() else "",
            "Experience: " + d["RequireWorkYearsName"] if d.get("RequireWorkYearsName") else "",
        ]
        country = post_country.get(str(d["PostId"]))
        location = ", ".join(x for x in (d.get("LocationName"), country if country != "China" else None) if x)
        url = f"https://careers.tencent.com/en-us/jobdesc.html?postId={d['PostId']}"
        job = Job(
            source_id=str(d["PostId"]),
            title=d["RecruitPostName"].strip(),
            url=url,
            department=d.get("CategoryName") or None,
            team=d.get("BGName") or None,
            locations=[location] if location else [],
            description="\n\n".join(s for s in sections if s),
            source_updated_at=_site_date(d.get("LastUpdateTime")),
            raw=d,
        )
        _pay(job)
        jobs.append(job)
    return jobs


def _site_date(value: str | None) -> str | None:
    """careers.tencent.com dates look like 'October 29,2026'."""
    if not value:
        return None
    try:
        return time.strftime("%Y-%m-%dT00:00:00Z", time.strptime(value.replace(" ", ""), "%B%d,%Y"))
    except ValueError:
        return None
