"""Google Careers, which also hosts DeepMind, YouTube and other Google companies.

There is no public JSON API. Each results page embeds its 20 jobs, with full
descriptions, as a positional array inside an AF_initDataCallback script.

`board` selects which Google company to return: "DeepMind" for just that one,
"!DeepMind" for everything except it, "" for everything.
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..models import Job, html_to_text, to_utc_iso

URL = "https://www.google.com/about/careers/applications/jobs/results/"
PAGE_SIZE = 20
_DATA = re.compile(r"AF_initDataCallback\(\{key: '[^']+'.*?data:(.*?), sideChannel", re.S)
# Positions in each job array.
ID, TITLE, APPLY_URL, RESPONSIBILITIES, QUALIFICATIONS, COMPANY = 0, 1, 2, 3, 4, 7
LOCATIONS, ABOUT, CREATED, UPDATED, NOTES, REMOTE, LOCATION_NOTE, LEVEL = 9, 10, 12, 13, 15, 16, 18, 20
LEVEL_INTERN = 5  # "Intern & Apprentice" in the site's experience filter


def _page(client: httpx.Client, params: dict, page: int) -> tuple[list[list], int]:
    resp = client.get(URL, params=params | {"page": page})
    resp.raise_for_status()
    for match in _DATA.finditer(resp.text):
        data = json.loads(match.group(1))
        if isinstance(data, list) and len(data) == 4 and isinstance(data[2], int):
            return data[0] or [], data[2]
    raise ValueError(f"no job data found on Google careers page {page}")


def _get(row: list, index: int):
    return row[index] if len(row) > index else None


def _html(row: list, index: int) -> str:
    value = _get(row, index)
    return html_to_text(value[1]) if isinstance(value, list) and len(value) > 1 else ""


def _ts(row: list, index: int) -> str | None:
    value = _get(row, index)
    return to_utc_iso(value[0] * 1000) if isinstance(value, list) and value else None


def fetch(client: httpx.Client, board: str) -> list[Job]:
    exclude = board[1:] if board.startswith("!") else None
    params = {"company": board} if board and not exclude else {}
    rows, total = _page(client, params, 1)
    pages = range(2, -(-total // PAGE_SIZE) + 1)
    with ThreadPoolExecutor(max_workers=6) as pool:
        for more, _ in pool.map(lambda p: _page(client, params, p), pages):
            rows += more
    # A short count means pages were silently truncated; fail instead of
    # letting the missing jobs be marked closed.
    if len({r[ID] for r in rows}) < total * 0.95:
        raise ValueError(f"Google careers returned {len(rows)} of {total} jobs")

    jobs = []
    for row in rows:
        company = _get(row, COMPANY)
        if exclude and company == exclude:
            continue
        sections = [
            _html(row, ABOUT),
            "Responsibilities:\n" + _html(row, RESPONSIBILITIES) if _html(row, RESPONSIBILITIES) else "",
            _html(row, QUALIFICATIONS),
            _html(row, NOTES),
            _html(row, LOCATION_NOTE),
        ]
        is_intern = _get(row, LEVEL) == LEVEL_INTERN
        jobs.append(
            Job(
                source_id=str(row[ID]),
                title=row[TITLE].strip(),
                url=f"{URL}{row[ID]}",
                apply_url=_get(row, APPLY_URL),
                team=company,
                locations=[loc[0] for loc in _get(row, LOCATIONS) or [] if loc and loc[0]],
                workplace_type="remote" if _get(row, REMOTE) == 1 else None,
                employment_type="intern" if is_intern else None,
                employment_type_source="ats" if is_intern else None,
                description="\n\n".join(s for s in sections if s),
                posted_at=_ts(row, CREATED),
                source_updated_at=_ts(row, UPDATED),
                raw={"row": row},
            )
        )
    return jobs
