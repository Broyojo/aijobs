# aijobs

Personal tracker for open roles at AI companies. A fetcher pulls every job from each
company's hiring platform into one SQLite database; Claude and the user query it to find
roles that match `profile.md`.

## Commands

- `uv run aijobs fetch [slug ...]` — fetch all boards (or just the named companies). Exits 1 if
  any company errored or unexpectedly returned nothing.
- `uv run aijobs list [-q FTS] [-c slug] [-t intern] [-l location] [--new-days N]` — open jobs.
- `uv run aijobs show ID` — one job in full.
- `uv run aijobs stats` — open jobs per company.
- For anything else, query `data/jobs.db` directly with `/usr/bin/sqlite3` (the `sqlite3` first
  on PATH is the Android SDK build, which lacks FTS5).

## Layout

- `companies.toml` — the companies to track: `slug = { name, source, board }`.
- `src/aijobs/sources/` — one adapter per hiring platform (greenhouse, ashby, lever, gem,
  workable, workday) or custom careers site (google, meta, microsoft, amazon, apple). Each
  returns the unified `Job` record from `models.py`. A new platform is a new adapter here.
- `src/aijobs/db.py` — schema and upsert. `jobs` is the unified table (plus `raw`, the
  platform's full JSON); `events` logs new / changed / closed / reopened; `runs` logs each
  fetch; `jobs_fts` is the full-text index.
- `data/jobs.db` — the database. Not in git.

## Data notes

- `employment_type` is null when the platform does not say and the title does not either
  (most Greenhouse jobs). `employment_type_source` says whether it came from the platform
  (`ats`) or the title (`title`).
- Jobs are never deleted. One that leaves a board gets `closed_at`; filter on
  `closed_at IS NULL` for open roles.
- Adding a company: find its board id on the platform, check the endpoint returns jobs, add a
  line to `companies.toml`.
- Sites that need one request per job (meta, microsoft, apple, workday) keep fetched job pages
  in `data/cache/`, so only the first run is slow (several minutes each). Deleting a cache file
  forces a full re-download.
- Microsoft's search endpoint is rate limited to roughly 15 requests a minute; the adapter lists
  jobs from the sitemap instead. Do not switch it back to search.
- Not trackable: Netflix (job API rejects outside requests) and Tesla (careers site blocks
  automated requests). No job board found for Skild, Sakana, Decart, Math Inc, Symbolica,
  Deep Cogito, Standard Intelligence, Essential AI. The `essential` (Greenhouse) and `apollo`
  (Ashby) boards belong to unrelated companies.
