from __future__ import annotations

import argparse
import json
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor, as_completed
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
    headers = {"User-Agent": "aijobs/0.1 (job tracker)"}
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


BATCH_SIZE = 8000  # keeps each batch well under the API's 256 MB request limit


def _submit_batches(conn, client, llm, pending) -> int:
    """Send the pending roles to the Message Batches API and record the batch ids."""
    waiting = conn.execute("SELECT count(*) FROM ai_batches WHERE collected_at IS NULL").fetchone()[0]
    if waiting:
        print(f"{waiting} earlier batch(es) not collected yet. Run `aijobs classify --collect` first.")
        return 1
    for start in range(0, len(pending), BATCH_SIZE):
        chunk = pending[start : start + BATCH_SIZE]
        batch = client.messages.batches.create(
            requests=[
                # custom_id carries the job and the text it was judged on, so stale results can be skipped.
                {"custom_id": f"{job_id}-{db.text_hash(title, description)[:16]}", "params": llm.request_params(company, group, title, description)}
                for job_id, company, group, title, description, content_hash in chunk
            ]
        )
        conn.execute(
            "INSERT INTO ai_batches (id, prompt_version, requests, submitted_at) VALUES (?, ?, ?, ?)",
            (batch.id, llm.PROMPT_VERSION, len(chunk), _now()),
        )
        conn.commit()
        print(f"  submitted {batch.id}: {len(chunk):,} roles")
    print("Submitted. Run `aijobs classify --collect` later to store the results.")
    return 0


def _collect_batches(conn, client, llm) -> int:
    """Store the results of finished batches; report the ones still running."""
    batches = conn.execute("SELECT id, prompt_version, requests FROM ai_batches WHERE collected_at IS NULL").fetchall()
    if not batches:
        print("No batches waiting.")
        return 0
    hashes = {
        r["id"]: (r["content_hash"], db.text_hash(r["title"], r["description"]))
        for r in conn.execute("SELECT id, content_hash, title, description FROM jobs")
    }
    unfinished = 0
    for b in batches:
        status = client.messages.batches.retrieve(b["id"])
        counts = status.request_counts
        if status.processing_status != "ended":
            unfinished += 1
            print(f"  {b['id']}: still running ({counts.succeeded:,} done, {counts.processing:,} to go)")
            continue
        stored = failed = stale = tokens_in = cached = tokens_out = 0
        for result in client.messages.batches.results(b["id"]):
            job_id, _, hash_prefix = result.custom_id.partition("-")
            job_id = int(job_id)
            if result.result.type != "succeeded":
                failed += 1
                continue
            if not hashes.get(job_id, ("", ""))[1].startswith(hash_prefix):
                stale += 1  # the posting's text changed after it was submitted
                continue
            try:
                verdict = llm.parse(result.result.message)
            except (ValueError, json.JSONDecodeError, StopIteration):
                failed += 1
                continue
            db.store_verdict(conn, job_id, hashes[job_id][0], b["prompt_version"], llm.MODEL, verdict, _now(), hashes[job_id][1])
            stored += 1
            tokens_in += verdict["input_tokens"]
            cached += verdict["cached_tokens"]
            tokens_out += verdict["output_tokens"]
        conn.execute("UPDATE ai_batches SET collected_at = ? WHERE id = ?", (_now(), b["id"]))
        conn.commit()
        # Batch rates are half of standard: $0.05 input, $0.005 cached input, $0.25 output per million tokens.
        cost = tokens_in * 0.05 / 1e6 + cached * 0.005 / 1e6 + tokens_out * 0.25 / 1e6
        print(f"  {b['id']}: stored {stored:,}, failed {failed}, stale {stale}; approximate cost ${cost:.2f}")
    return 1 if unfinished else 0


def _anthropic_client():
    import anthropic

    try:
        client = anthropic.Anthropic(max_retries=6)
        client.models.list(limit=1)  # free; fails here rather than once per posting
    except (anthropic.AuthenticationError, anthropic.AnthropicError, TypeError) as exc:
        if isinstance(exc, anthropic.APIError) and not isinstance(exc, anthropic.AuthenticationError):
            raise
        sys.exit("No working Anthropic API key. Set ANTHROPIC_API_KEY (create one at https://platform.claude.com).")
    return client


def cmd_classify(args: argparse.Namespace) -> int:
    import anthropic

    from . import llm

    companies = tomllib.loads(COMPANIES.read_text())
    conn = db.connect(DB_PATH)
    client = _anthropic_client()
    if args.collect:
        return _collect_batches(conn, client, llm)
    done = {
        r["job_id"]: r["text_hash"]
        for r in conn.execute("SELECT job_id, text_hash FROM ai_verdicts WHERE prompt_version = ?", (llm.PROMPT_VERSION,))
    }
    # Every candidate is re-read when the instructions change. An earlier yes is not lost:
    # store_verdict remembers it, and the site export decides how to use it.
    pending = []
    for r in conn.execute("SELECT id, company, company_name, title, description, content_hash FROM jobs WHERE closed_at IS NULL"):
        # Every open posting is read (decided 2026-12-03: recall matters more than the cost of reading
        # roles the keyword rules would have skipped). A reading stays valid until the text changes.
        if r["company"] not in companies or done.get(r["id"]) == db.text_hash(r["title"], r["description"]):
            continue
        group = companies[r["company"]].get("group", "")
        pending.append((r["id"], r["company_name"], group, r["title"], r["description"], r["content_hash"]))
    if args.limit:
        pending = pending[: args.limit]
    print(f"{len(pending):,} roles to classify with {llm.MODEL} ({len(done):,} already read with the current instructions)")
    if not pending:
        return 0
    if args.batch:
        return _submit_batches(conn, client, llm, pending)

    # One call first, so the cached instructions exist before the parallel calls start.
    first, rest = pending[0], pending[1:]
    counts = {"ai": 0, "not": 0, "failed": 0, "in": 0, "cached": 0, "out": 0}

    def work(item):
        job_id, company, group, title, description, content_hash = item
        try:
            return item, llm.classify(client, company, group, title, description), None
        except (anthropic.APIError, ValueError, json.JSONDecodeError) as exc:
            return item, None, exc

    def record(item, verdict, exc):
        if exc is not None:
            counts["failed"] += 1
            if counts["failed"] <= 5:
                print(f"  failed: {item[3][:60]!r}: {exc!r}"[:200])
            return
        db.store_verdict(conn, item[0], item[5], llm.PROMPT_VERSION, llm.MODEL, verdict, _now(), db.text_hash(item[3], item[4]))
        counts["ai" if verdict["ai_job"] else "not"] += 1
        counts["in"] += verdict["input_tokens"]
        counts["cached"] += verdict["cached_tokens"]
        counts["out"] += verdict["output_tokens"]

    record(*work(first))
    conn.commit()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = [pool.submit(work, item) for item in rest]
        for n, future in enumerate(as_completed(futures), start=2):
            record(*future.result())
            if n % 200 == 0:
                conn.commit()
            if n % 2000 == 0:
                print(f"  {n:,} done: {counts['ai']:,} AI, {counts['not']:,} not, {counts['failed']} failed", flush=True)
    conn.commit()
    # Haiku 5.5 rates per million tokens: $0.10 input, $0.01 cached input, $0.50 output.
    cost = counts["in"] * 0.10 / 1e6 + counts["cached"] * 0.01 / 1e6 + counts["out"] * 0.50 / 1e6
    print(f"Done: {counts['ai']:,} AI jobs, {counts['not']:,} not, {counts['failed']} failed. Approximate cost ${cost:.2f}")
    return 1 if counts["failed"] else 0


def cmd_pay(args: argparse.Namespace) -> int:
    """For postings that state several pay ranges, have the model pick the one for the role's location."""
    import anthropic

    from . import llm

    conn = db.connect(DB_PATH)
    rows = [
        r for r in conn.execute(
            "SELECT j.id, j.title, j.location, j.description FROM ai_verdicts v JOIN jobs j ON j.id = v.job_id"
            " WHERE j.closed_at IS NULL AND v.pay_fix IS NULL AND v.record IS NOT NULL AND (v.ai_job = 1 OR v.prior_yes = 1)"
        )
        if llm.has_several_pay_ranges(r["description"])
    ]
    print(f"{len(rows):,} postings with several pay ranges to check")
    client = _anthropic_client()

    def work(r):
        try:
            return r["id"], llm.pay_for_location(client, r["title"], r["location"] or "", r["description"])
        except (anthropic.APIError, json.JSONDecodeError, StopIteration) as exc:
            return r["id"], exc

    failed = 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for n, (job_id, result) in enumerate(pool.map(work, rows), start=1):
            if isinstance(result, Exception):
                failed += 1
                continue
            conn.execute("UPDATE ai_verdicts SET pay_fix = ? WHERE job_id = ?", (json.dumps(result), job_id))
            if n % 200 == 0:
                conn.commit()
    conn.commit()
    print(f"Done, {failed} failed.")
    return 1 if failed else 0


def cmd_site(args: argparse.Namespace) -> int:
    conn = db.connect(DB_PATH)
    summary = site.export(conn, tomllib.loads(COMPANIES.read_text()), ROOT / "docs")
    print(f"Wrote {summary['jobs']:,} AI roles (of {summary['scanned']:,} open roles at {summary['companies']} companies) "
          f"to {summary['path'].relative_to(ROOT)}, {summary['bytes'] / 1e6:.1f} MB")
    print(f"The model has judged {summary['judged']:,} roles; {summary['unjudged']:,} included on title alone, awaiting a verdict.")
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

    p = sub.add_parser("classify", help="have the model judge which candidate roles are AI jobs")
    p.add_argument("--workers", type=int, default=12, help="parallel requests")
    p.add_argument("--limit", type=int, help="classify at most this many roles")
    p.add_argument("--batch", action="store_true", help="submit through the batch service (half price, results later)")
    p.add_argument("--collect", action="store_true", help="store the results of submitted batches")
    p.set_defaults(func=cmd_classify)

    p = sub.add_parser("pay", help="pick the right pay range for postings that state several")
    p.add_argument("--workers", type=int, default=10)
    p.set_defaults(func=cmd_pay)

    p = sub.add_parser("site", help="export the AI roles to the static site in docs/")
    p.set_defaults(func=cmd_site)

    args = parser.parse_args()
    sys.exit(args.func(args))
