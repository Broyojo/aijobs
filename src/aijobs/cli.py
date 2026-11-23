from __future__ import annotations

import argparse
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from . import db, site
from .models import Job, finalize_employment_type
from .sources import SOURCES

ROOT = Path(__file__).resolve().parents[2]
COMPANIES = ROOT / "companies.toml"
DB_PATH = ROOT / "data" / "jobs.db"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_companies(only: list[str]) -> dict[str, dict]:
    companies = tomllib.loads(COMPANIES.read_text())
    unknown = [slug for slug in only if slug not in companies]
    if unknown:
        sys.exit(f"Not in companies.toml: {', '.join(unknown)}")
    return {s: c for s, c in companies.items() if not only or s in only}


def _fetch_one(client: httpx.Client, cfg: dict) -> list[Job] | Exception:
    try:
        jobs = SOURCES[cfg["source"]](client, cfg["board"])
    except Exception as exc:  # reported per company; one bad board must not stop the rest
        return exc
    for job in jobs:
        finalize_employment_type(job)
    return jobs


def cmd_fetch(args: argparse.Namespace) -> int:
    companies = _load_companies(args.companies)
    conn = db.connect(DB_PATH)
    now = _now()
    headers = {"User-Agent": "aijobs/0.1 (personal job tracker)"}
    with httpx.Client(timeout=60, headers=headers, follow_redirects=True) as client:
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda cfg: _fetch_one(client, cfg), companies.values()))

    problems = 0
    totals = db.Counts()
    print(f"{'company':<24}{'open':>6}{'new':>6}{'changed':>9}{'closed':>8}")
    for (slug, cfg), result in zip(companies.items(), results):
        if isinstance(result, Exception):
            db.record_run(conn, now, slug, "error", None, repr(result))
            print(f"{slug:<24}  ERROR  {result!r}"[:140])
            problems += 1
            continue
        if not result and db.open_count(conn, slug):
            # A board that suddenly lists nothing is more likely a broken fetch
            # than a company closing every role, so keep the existing jobs open.
            db.record_run(conn, now, slug, "empty", None, "board returned no jobs")
            print(f"{slug:<24}  EMPTY  returned no jobs; kept existing jobs open")
            problems += 1
            continue
        counts = db.upsert_company(conn, slug, cfg["name"], cfg["source"], result, now)
        db.record_run(conn, now, slug, "ok", counts, None)
        print(f"{slug:<24}{counts.fetched:>6}{counts.new:>6}{counts.changed:>9}{counts.closed:>8}")
        for k in ("fetched", "new", "changed", "closed"):
            setattr(totals, k, getattr(totals, k) + getattr(counts, k))
    db.rebuild_search_index(conn)
    conn.commit()
    print(f"{'total':<24}{totals.fetched:>6}{totals.new:>6}{totals.changed:>9}{totals.closed:>8}")
    if problems:
        print(f"\n{problems} of {len(companies)} companies had problems (see above).")
    return 1 if problems else 0


def cmd_list(args: argparse.Namespace) -> int:
    conn = db.connect(DB_PATH)
    where, params = ["j.closed_at IS NULL"], []
    join = ""
    if args.query:
        join = "JOIN jobs_fts f ON f.rowid = j.id"
        where.append("jobs_fts MATCH ?")
        params.append(args.query)
    if args.company:
        where.append(f"j.company IN ({', '.join('?' * len(args.company))})")
        params += args.company
    if args.type:
        where.append("j.employment_type = ?")
        params.append(args.type)
    if args.location:
        where.append("j.location LIKE ?")
        params.append(f"%{args.location}%")
    if args.new_days is not None:
        cutoff = datetime.now(timezone.utc) - timedelta(days=args.new_days)
        where.append("j.first_seen >= ?")
        params.append(cutoff.strftime("%Y-%m-%dT%H:%M:%SZ"))
    rows = conn.execute(
        f"SELECT j.* FROM jobs j {join} WHERE {' AND '.join(where)} "
        "ORDER BY coalesce(j.posted_at, j.first_seen) DESC LIMIT ?",
        params + [args.limit],
    ).fetchall()
    for r in rows:
        posted = (r["posted_at"] or r["first_seen"])[:10]
        kind = r["employment_type"] or "?"
        print(f"{r['id']:>6}  {posted}  {r['company_name']:<22.22} {kind:<10} {r['title']:<70.70} {r['location'] or ''}"[:200])
    print(f"\n{len(rows)} jobs" + (" (limit reached)" if len(rows) == args.limit else ""))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    conn = db.connect(DB_PATH)
    r = conn.execute("SELECT * FROM jobs WHERE id = ?", (args.id,)).fetchone()
    if not r:
        sys.exit(f"No job with id {args.id}")
    for key in ("company_name", "title", "department", "team", "location", "workplace_type",
                "employment_type", "comp_summary", "comp_min", "comp_max", "comp_currency",
                "posted_at", "first_seen", "closed_at", "url"):
        if r[key] is not None:
            print(f"{key + ':':<18}{r[key]}")
    print("\n" + r["description"])
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    conn = db.connect(DB_PATH)
    rows = conn.execute(
        "SELECT company_name, count(*) AS open, "
        "sum(employment_type = 'intern') AS interns, "
        "sum(employment_type = 'fellowship') AS fellowships, "
        "sum(employment_type IS NULL) AS untyped, max(last_seen) AS last_seen "
        "FROM jobs WHERE closed_at IS NULL GROUP BY company ORDER BY open DESC"
    ).fetchall()
    print(f"{'company':<24}{'open':>6}{'intern':>8}{'fellow':>8}{'untyped':>9}  last fetched")
    for r in rows:
        print(f"{r['company_name']:<24.24}{r['open']:>6}{r['interns']:>8}{r['fellowships']:>8}{r['untyped']:>9}  {r['last_seen']}")
    print(f"{'total':<24}{sum(r['open'] for r in rows):>6}")
    return 0


def cmd_site(args: argparse.Namespace) -> int:
    conn = db.connect(DB_PATH)
    summary = site.export(conn, tomllib.loads(COMPANIES.read_text()), ROOT / "docs")
    print(f"Wrote {summary['jobs']:,} AI roles (of {summary['scanned']:,} open roles at {summary['companies']} companies) "
          f"to {summary['path'].relative_to(ROOT)}, {summary['bytes'] / 1e6:.1f} MB")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="aijobs", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("fetch", help="fetch every company's board into the database")
    p.add_argument("companies", nargs="*", help="company slugs (default: all)")
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("list", help="list open jobs")
    p.add_argument("-q", "--query", help="full-text search (SQLite FTS5 syntax)")
    p.add_argument("-c", "--company", action="append", help="company slug; repeatable")
    p.add_argument("-t", "--type", help="employment type, e.g. intern, full_time, fellowship")
    p.add_argument("-l", "--location", help="substring of the location")
    p.add_argument("--new-days", type=float, help="only jobs first seen in the last N days")
    p.add_argument("-n", "--limit", type=int, default=50)
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("show", help="show one job in full")
    p.add_argument("id", type=int)
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("stats", help="open jobs per company")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("site", help="export the AI roles to the static site in docs/")
    p.set_defaults(func=cmd_site)

    args = parser.parse_args()
    sys.exit(args.func(args))
