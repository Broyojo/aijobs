"""Write the daily sync report: data/sync/YYYY-MM-DD.md.

Usage: sync_report.py START_ISO REPORT_PATH [problem ...]

START_ISO is when the sync began (UTC, as stored in the database). The report lists what
changed since then: boards that failed, ranked internships that closed, and new AI
internships, fellowships and student-researcher roles worth a look for the next round.
"""

import json
import re
import sqlite3
import sys
from pathlib import Path

from aijobs.site import KINDS  # the AI kinds the site lists

REPO = Path(__file__).resolve().parent.parent
INTERN = re.compile(r"\bintern(ship)?s?\b|fellow(ship)?|student researcher|\bresiden(t|cy)\b|co-?op\b|phd research", re.I)


def ranked_urls() -> dict[str, str]:
    """URL -> section, for every role listed in the ranking above the closed list."""
    path = REPO / "data" / "internship_ranking.md"
    if not path.exists():
        return {}
    urls, section = {}, ""
    for line in path.read_text().splitlines():
        if line.startswith("## Closed"):
            break
        if line.startswith("#"):
            section = line.lstrip("# ").strip()
        for url in re.findall(r"\]\((https?://[^)\s]+)\)", line):
            urls[url] = section
    return urls


def main() -> None:
    start, report_path, problems = sys.argv[1], Path(sys.argv[2]), sys.argv[3:]
    log_path = report_path.with_suffix(".log")
    conn = sqlite3.connect(REPO / "data" / "jobs.db")
    conn.row_factory = sqlite3.Row
    out = [f"# Sync {report_path.stem}", ""]

    # Boards
    runs = conn.execute(
        "SELECT company, status, new, changed, closed, error FROM runs r WHERE at >= ? "
        "AND id = (SELECT max(id) FROM runs WHERE company = r.company AND at >= ?)",
        (start, start),
    ).fetchall()
    tot = {k: sum(r[k] or 0 for r in runs) for k in ("new", "changed", "closed")}
    bad = [r for r in runs if r["status"] != "ok"]
    open_total = conn.execute("SELECT count(*) FROM jobs WHERE closed_at IS NULL").fetchone()[0]
    site = json.loads((REPO / "docs" / "data" / "jobs.json").read_text())
    cost = sum(float(c) for c in re.findall(r"approximate cost \$([0-9.]+)", log_path.read_text())) if log_path.exists() else 0.0

    out += [
        "Status: done" + (" with problems" if problems else ""),
        "",
        f"- Boards fetched: {len(runs)}; new {tot['new']:,}, changed {tot['changed']:,}, closed {tot['closed']:,}.",
        f"- Open jobs: {open_total:,}. Listed on the site: {len(site['jobs']):,} AI roles.",
        f"- Haiku batch cost: about ${cost:.2f}.",
    ]
    for p in problems:
        out.append(f"- **Problem:** {p}")
    for r in bad:
        out.append(f"- Board `{r['company']}`: {r['status']}" + (f" ({(r['error'] or '')[:120]})" if r["error"] else ""))

    # Ranked roles that closed
    ranked = ranked_urls()
    closed = conn.execute(
        "SELECT company_name, title, url FROM jobs WHERE closed_at >= ?", (start,)
    ).fetchall()
    hits = [c for c in closed if c["url"] in ranked]
    out += ["", "## Ranked roles that closed", ""]
    out += [f"- {c['company_name']} — [{c['title']}]({c['url']}) ({ranked[c['url']]})" for c in hits] or ["None."]

    # New AI internships
    rows = conn.execute(
        f"""SELECT j.id, j.company_name, j.title, j.location, j.url, j.employment_type, v.kind
           FROM events e JOIN jobs j ON j.id = e.job_id
           LEFT JOIN ai_verdicts v ON v.job_id = j.id
           WHERE e.at >= ? AND e.kind IN ('new', 'reopened') AND j.closed_at IS NULL
             AND (v.ai_job = 1 OR v.kind IN ({",".join("?" * len(KINDS))}))
           GROUP BY j.id ORDER BY j.company_name, j.title""",
        (start, *KINDS),
    ).fetchall()
    interns = [r for r in rows if r["employment_type"] in ("intern", "fellowship") or INTERN.search(r["title"])]
    out += ["", f"## New AI internships and fellowships ({len(interns)})", ""]
    out += [
        f"- {r['company_name']} — [{r['title']}]({r['url']}) · {r['location'] or '?'} · {r['kind']} · id {r['id']}"
        + (" · already ranked" if r["url"] in ranked else "")
        for r in interns
    ] or ["None."]

    report_path.write_text("\n".join(out) + "\n")


if __name__ == "__main__":
    main()
