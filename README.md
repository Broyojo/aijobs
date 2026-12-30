# aijobs

Every open role at about 375 AI companies, in one searchable database.

**See it live: [broyojo.com/aijobs](https://broyojo.com/aijobs/)**

aijobs reads each company's own careers site or hiring platform and stores every posting in a
local SQLite database. It tracks what is new, changed and closed over time. Optionally, Claude
Haiku reads each posting and decides whether the work itself is AI, then records its topics,
seniority, degree, internship term, pay and a one-line summary. The result can be exported to a
static site you host yourself.

## Quick start

You need [uv](https://docs.astral.sh/uv/getting-started/installation/), which installs Python and
everything else on first use. No API key is needed to fetch and search.

```sh
git clone https://github.com/Broyojo/aijobs.git
cd aijobs
uv run aijobs fetch anthropic openai mistral   # a few companies, a few seconds
uv run aijobs list -q "reinforcement learning"
```

`uv run aijobs fetch` with no names fetches every company. The first full run is slow, because
some sites need one request per job; later runs reuse the cached pages. A few boards failing on
any given day is normal, and their existing jobs are kept.

## Commands

| Command | What it does |
|---|---|
| `uv run aijobs fetch [slug ...]` | Fetch all companies, or just the named ones |
| `uv run aijobs list` | Open jobs. Filters: `-q` full-text search, `-c` company, `-t` type (such as `intern`), `-l` location, `--new-days N` |
| `uv run aijobs show ID` | One job in full |
| `uv run aijobs stats` | Open jobs per company |
| `uv run aijobs classify` | Have Claude Haiku read new postings (needs an API key) |
| `uv run aijobs site` | Export the AI roles to `docs/data/jobs.json` |

Everything is in `data/jobs.db`, so you can also query it with any SQLite tool.

## Reading postings with Claude (optional)

Create a key at [platform.claude.com](https://platform.claude.com), then:

```sh
export ANTHROPIC_API_KEY=...
uv run aijobs classify --limit 50   # try it on a few
uv run aijobs classify --batch      # everything, at half price
uv run aijobs classify --collect    # store the results once the batch finishes
```

Reading all of about 72,000 postings cost about $8 with `--batch`; keeping up daily costs about
$0.45. Each posting is read once, and again only if its text changes. Without this step, the site
export falls back to keyword rules on job titles.

## Your own site

`docs/` is a static page with no build step. To preview it:

```sh
uv run aijobs site
uv run python -m http.server -d docs
```

Then open <http://localhost:8000>. To publish it, fork the repo and turn on GitHub Pages for the
`main` branch and `/docs` folder. Change the two `broyojo.com` links at the top of
`docs/index.html` to your own address.

## Daily sync

`scripts/daily_sync.sh` fetches everything, reads new postings, exports the site and writes a
report to `data/sync/`. It needs `zsh` and `sqlite3`, and runs on macOS and Linux. Settings go in
`~/.config/aijobs/env`:

```sh
export ANTHROPIC_API_KEY=...   # optional
export AIJOBS_PUSH=1           # optional: commit and push the site data
```

To run it at 7am with cron: `0 7 * * * /path/to/aijobs/scripts/daily_sync.sh`

## Adding a company

Add a line to `companies.toml`:

```toml
example = { name = "Example AI", source = "ashby", board = "example", group = "Applied AI" }
```

`board` is the company's id on its hiring platform, usually visible in its job links
(`jobs.ashbyhq.com/example`). Then run `uv run aijobs fetch example`. For a platform that isn't
supported yet, add an adapter in `src/aijobs/sources/` that returns `Job` records.

## Using it with Claude Code

`CLAUDE.md` describes the project, so you can open the folder in Claude Code and ask for roles in
plain language. Put your background and preferences in `profile.md` to have roles matched to you;
git ignores it.

## License

The code is [MIT](LICENSE). Job postings belong to the companies that published them.
