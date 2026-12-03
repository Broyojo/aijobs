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
- `uv run aijobs site` — export the AI roles to `docs/data/jobs.json` for the public site.
- For anything else, query `data/jobs.db` directly with `/usr/bin/sqlite3` (the `sqlite3` first
  on PATH is the Android SDK build, which lacks FTS5).

## Public site

`docs/` is served by GitHub Pages at https://broyojo.com/aijobs/ (source: main branch, /docs).
It is one static page, `docs/index.html`, that searches `docs/data/jobs.json` in the browser.
The breakdown's world map draws `docs/data/land.json` (a fixed land outline) and places roles using the
city patterns and coordinates in the page's `METROS` list; a city not in that list is not on the map.
To update it: `uv run aijobs fetch`, `aijobs classify --batch` then `--collect`,
`uv run aijobs site`, commit `docs/`, push. Everything in
`docs/` is public; the database, `profile.md` and the rest of the repo are not.

Which roles are listed is decided by Claude Haiku. `src/aijobs/llm.py` has it read every open
posting once and return a structured record: AI job or not, kind, topics, keywords, seniority,
degree, internship term, eligibility, visa, work arrangement, pay from the text and a one-line
summary. Records live in the `ai_verdicts` table, keyed to a hash of the posting's title and
description (`text_hash`) and the prompt version, so a role is only re-read when that text or the
instructions change. Until 2026-12-03 keyword rules in `src/aijobs/classify.py` chose which
postings were read; a sample showed they dropped real AI roles with unusual titles, and the user
chose recall over cost, so the gate was removed (reading all ~72k cost about $8; a daily sync is
about $0.45). `classify.py` is now only the fallback label for a role with no reading yet.

- `uv run aijobs classify --batch` submits unread postings to the batch API (half price);
  `uv run aijobs classify --collect` stores finished results. Without `--batch` it runs now.
- API calls must bypass the local Claude Code proxy: prefix with `NO_PROXY=api.anthropic.com`.
- `site.py` lists a role when the model says yes or gives it an AI kind, or when an earlier
  reading said yes and the current one typed it `software_engineering` or `ai_hardware`
  (the "wider" rule the user chose on 2026-11-23; dropping that last clause gives the stricter list).
- The agreed definition: an AI job is one where the work itself is ML. A regular software,
  hardware, sales or operations role at an AI company is not.

## Layout

- `companies.toml` — the companies to track: `slug = { name, source, board }`.
- `src/aijobs/sources/` — one adapter per hiring platform (greenhouse, ashby, lever, gem,
  workable, workday) or custom careers site (google, meta, microsoft, amazon, apple, bytedance). Each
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
- ByteDance and TikTok share one adapter (`bytedance`, board `bytedance` or `tiktok`); it reads their international
  sites only. Chinese companies are tracked only where they post roles outside China (decided 2026-12-03).
- xAI's own board was deleted on 2026-12-02; its roles are now on the SpaceX board. Cursor's and Chroma's boards
  were deleted the same day.
- Not trackable: Netflix (job API rejects outside requests) and Tesla (careers site blocks
  automated requests). No job board found for Skild, Sakana, Decart, Math Inc, Symbolica,
  Deep Cogito, Standard Intelligence, Essential AI. The `essential` (Greenhouse) and `apollo`
  (Ashby) boards belong to unrelated companies.
