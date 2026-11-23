"""Export the AI roles to the static site in docs/ (served by GitHub Pages)."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from .classify import FAMILIES, classify

TYPES = {
    "full_time": "Full-time",
    "intern": "Internship",
    "fellowship": "Fellowship",
    "contract": "Contract",
    "temporary": "Temporary",
    "part_time": "Part-time",
}


def _clean(value: str | None, limit: int) -> str:
    text = re.sub(r"\s+", " ", value or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _annual_usd(row: sqlite3.Row) -> tuple[int | None, int | None]:
    low, high = row["comp_min"], row["comp_max"]
    if not low or not high or row["employment_type"] in ("intern", "fellowship"):
        return None, None
    if (row["comp_currency"] or "USD") != "USD" or row["comp_interval"] not in (None, "year"):
        return None, None
    if not 40_000 <= low <= high <= 3_000_000:
        return None, None
    return round(low), round(high)


def _posting_url(row: sqlite3.Row, companies: dict[str, dict]) -> str:
    """Link to the specific posting.

    Some companies point their Greenhouse links at their own careers page, and several of
    those pages only show the full list of jobs. Greenhouse's own page for the job always
    shows that job, so use it for those companies.
    """
    if row["source"] == "greenhouse" and "greenhouse.io" not in row["url"]:
        board = companies[row["company"]]["board"]
        return f"https://job-boards.greenhouse.io/embed/job_app?for={board}&token={row['source_id']}"
    return row["url"]


def export(conn: sqlite3.Connection, companies: dict[str, dict], out_dir: Path) -> dict:
    """Write docs/data/jobs.json and return a summary of what was written."""
    rows = conn.execute(
        "SELECT company, source, source_id, title, description, location, employment_type, workplace_type, posted_at, first_seen,"
        " url, comp_min, comp_max, comp_currency, comp_interval, last_seen FROM jobs WHERE closed_at IS NULL"
    ).fetchall()
    slugs = sorted({r["company"] for r in rows if r["company"] in companies}, key=lambda s: companies[s]["name"].lower())
    index = {slug: i for i, slug in enumerate(slugs)}
    scanned_per_company = dict.fromkeys(slugs, 0)

    jobs = []
    for r in rows:
        if r["company"] not in index or not r["url"].startswith("https://"):
            continue
        scanned_per_company[r["company"]] += 1
        family = classify(r["title"], r["description"], companies[r["company"]].get("group"))
        if not family:
            continue
        low, high = _annual_usd(r)
        jobs.append([
            index[r["company"]],
            _clean(r["title"], 140),
            _clean(r["location"], 90),
            TYPES.get(r["employment_type"], ""),
            FAMILIES.index(family),
            (r["posted_at"] or r["first_seen"])[:10],
            _posting_url(r, companies),
            low,
            high,
            r["workplace_type"] or "",
        ])
    jobs.sort(key=lambda j: j[5], reverse=True)

    data = {
        "updated": max(r["last_seen"] for r in rows)[:10],
        "scanned": {"jobs": len(rows), "companies": len(slugs)},
        "families": FAMILIES,
        "companies": [[companies[s]["name"], companies[s].get("group", ""), scanned_per_company[s]] for s in slugs],
        "jobs": jobs,
    }
    target = out_dir / "data" / "jobs.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    return {"jobs": len(jobs), "scanned": len(rows), "companies": len(slugs), "bytes": target.stat().st_size, "path": target}
