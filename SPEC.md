# Side Project Tracker: build spec

One private site where you track every side project you own, see the health and numbers of each, plan them, and
where a growth agent records what it did and what it wants to do.

Decisions: reachable only from your own machine or private network (a loopback bind permits local use without credentials; other binds require
`SP_ACCESS_TOKEN`, and automation uses a separate `SP_AGENT_TOKEN`); tracks live products and sites, games and small pages, open-source repos, and unlaunched
ideas; work that is not a side project (a day job, client work, home infrastructure) is left out; the growth agent
runs "full auto" (it may merge, deploy and submit to search engines and directories; only posts or emails in your
name and spending money wait for approval); the agent reports on the site and to Discord.

The operator’s stored actor ID is `owner`. The console gets the display label from `GET /api/config`
(`SP_OWNER_NAME`, default `You`). The operator approves spending with `SP_OWNER_KEY` in the
`X-Owner-Key` header. Portfolio revenue is measured in GBP. The monthly target starts unset unless
`SP_TARGET_MONTHLY` is supplied. A target set or cleared on the Revenue page overrides that initial value.

## Stack (fixed)

- Python 3.12, FastAPI, uvicorn, stdlib `sqlite3`, `httpx`. No ORM, no other dependencies without a strong reason
  (add to `requirements.txt` if you do).
- Frontend: static files in `static/`, vanilla ES modules, no build step, no CDN (the page must work with no
  internet beyond the app itself). Charts are hand-drawn inline SVG.
- Tests: `pytest`, Arrange / Act / Assert, no network (fake transports / fixtures), a fresh temp DB per test.
- Run locally: `.venv/bin/uvicorn app.main:app --port 8765` from the repo root. The venv already exists.
- Already written, do NOT change without saying so in your report: `app/config.py`, `app/db.py`, `app/schema.sql`,
  `requirements.txt`. If the schema truly needs a column, add it to `schema.sql` AND say so.

## Files and who owns them

| Path | Owner |
|---|---|
| `app/main.py`, `app/api/*.py`, `app/logic/*.py`, `app/seed.py`, `tests/test_api*.py`, `tests/test_logic*.py`, `docs/API.md` | backend |
| `app/collectors/**`, `tests/test_collectors*.py`, `tests/fixtures/**` | collectors |
| `seed/projects.json`, `demo/`, `sync/mac_sync.py` | inventory |
| `static/**` | frontend |
| `seed/playbooks.json`, `seed/growth.json`, `docs/GROWTH.md` | growth content |

Stay inside your own files. Read anyone else's freely.

## Data model

`app/schema.sql` is the source of truth; read it. Notes:

- A project has many hosts (`project_hosts`). Host strings are lowercase with no scheme and no leading `www.`.
- `host_metrics` (per host per day): `visitors`, `views`, `errors`, `callers`, `calls`, `uptime_pct`, `response_ms`.
- `project_metrics` (per project per day): `stars`, `forks`, `open_issues`, `commits`, `revenue_gbp`, and any
  hand-typed metric with `source='manual'`.
- A project's traffic = the sum over its hosts.
- `patterns` is the shared-patterns grid (below). Effective state = `manual_state` if set, else `auto_state`.
- `discovered` is the inbox of things found automatically and not yet filed.
- `actions` + `agent_runs` are the growth agent's log and approval queue.

## The shared-patterns grid

Catalogue lives in `seed/playbooks.json` (growth content owns it):

```json
{"patterns": [{"key": "sitemap", "label": "Sitemap", "group": "Search", "auto": true,
               "applies_to": ["product","site","game"], "why": "...", "how": "..."}],
 "playbooks": [{"kind": "product", "title": "...", "steps": [{"title": "...", "detail": "...", "channel": "seo"}]}]}
```

Groups: `Basics`, `Search`, `Money`, `Launch`, `Audience`. `applies_to` uses project kinds; a pattern that does not
apply to a project's kind shows as "n/a".

Keys the audit collector fills in automatically (it must use exactly these keys):
`https`, `analytics` (the shared loader named by `SP_SHARED_LOADER`, PostHog, GA or Plausible), `adsense`
(adsbygoogle / pagead2), `ads_txt`, `stripe` (js.stripe.com, buy.stripe.com, checkout.stripe.com links),
`sitemap` (evidence = URL count), `robots` (robots.txt exists and does not disallow everything), `indexable`
(no `noindex` on the home page), `meta_description`, `og_image`, `canonical`, `structured_data` (ld+json),
`email_capture` (an email input in a form), `favicon`, `cross_links` (links to other tracked hosts).

Keys that are manual (the owner or the agent sets them): `google_search_console`, `bing_webmaster`, `indexnow`,
`product_hunt`, `launch_post` (Show HN / Reddit / LinkedIn), `directories`, `backlinks`, `affiliate`, `pricing_page`,
`readme_quality` (oss), `github_topics` (oss), `demo_link` (oss). The growth content author may add more manual keys.

## Collectors (`app/collectors/`)

`app/collectors/__init__.py` is a placeholder today; the real one keeps the same three names:
`COLLECTORS` (name -> `fn(conn) -> str`), `run_collector(name) -> dict` (records a `collector_runs` row, never
raises), `start_scheduler()` (one daemon thread, started by the app when `SP_COLLECT=1`).

| Name | Every | What it does |
|---|---|---|
| `pulse` | 30 min | Reads `config.PULSE_DIR/days/*.json` (format below) into `host_metrics` (`source` from the file), per-repo stars into `project_metrics` for projects whose `repo` matches, revenue into `project_metrics.revenue_gbp` where it can be attributed, and `db.discover(...)`s every host that has no project. Records which sources the file lists under `missing` in `settings['pulse_missing']` (JSON). |
| `loom` | 30 min | Reads `config.LOOM_REGISTRY` (a loom app registry, a JSON object name -> app with `access`, `status`, `public_url`, `runtime`, `contract.metadata.description`) and `db.discover`s apps with access `public` or `gated` as kind `loom_app`. Keeps the latest status in `settings['loom_apps']`. |
| `probe` | 5 min | GETs `https://<host>/` for every host with `probe=1` on a non-retired project (10 s timeout, follows redirects, UA `config.USER_AGENT`), writes `probes` and `host_status` (incl. `cert_days`, `down_since`), and once a day rolls up `uptime_pct` and median `response_ms` into `host_metrics`. Deletes probes older than 14 days. |
| `audit` | daily | For each project with a primary host and `probe=1`: fetch `/`, `/robots.txt`, `/sitemap.xml` (follow one sitemap index level, count URLs, cap 50k), `/ads.txt`, and fill the automatic pattern keys above with `auto_state` and a short `evidence`. Never touches `manual_state`. |
| `github` | 6 h | `GET /users/{GITHUB_USER}/repos` (paged, public API, token optional): per project with a matching `repo` write `stars`, `forks`, `open_issues` and, from `pushed_at`, keep `settings['repo_pushed'][repo]`; `db.discover` non-fork repos with no project as kind `repo`. |
| `posthog` | 6 h | Only when `POSTHOG_API_KEY` is set; otherwise returns "not connected". HogQL per host for the last 30 days: daily views and visitors into `host_metrics` (`source='posthog'`), plus top 10 pages and top 10 referrers per host into `settings['posthog_top'][host]`. |

| `till` | daily | (Added 22 Nov 2026.) Walks each earning product's payment path in `app/logic/tills.py` without paying: pricing page and buy control, its Stripe payment links, and requests the checkout refuses before Stripe. State in `settings['till_state']`, Discord once on a break and once on recovery (`settings['till_alerted']`). |
| `demand` | 3 h | (Added 22 Nov 2026.) Once a week (Mondays, UTC) searches Hacker News (Algolia, last 7 days) for threads asking for what a focus product sells; the Ask page's model keeps at most five with a reason and a drafted reply. `settings['demand_lists']`. Never posts. |

Only request hosts that are in `project_hosts` (never a URL from user input); `till` and `demand` request only the
fixed addresses in their own catalogues. All network failures are data
(`ok=0`, an error string), never exceptions that kill the thread.

### Pulse day file (`days/2026-11-19.json`)

```json
{"day": "2026-11-19",
 "sites": {"quillmate.example": {"visitors": 10, "views": 323, "errors": 0, "callers": 0, "calls": 0, "source": "edge"},
           "pailpal.example": {"visitors": 574, "views": 574, "source": "posthog"}},
 "stars": {"total": 394, "repos": {"chat-ledger": 120}},
 "revenue": {"adsense": {"gbp": 8.64, "by_site": {"pailpal.example": 8.64}}, "stripe": {"rls_global": {"gbp": 0}}},
 "missing": ["PostHog", "AdSense", "Stripe"], "failed": [], "unmeasured": {}}
```

`revenue` is `{}` today (nothing connected) and its exact shape may differ: parse defensively (walk it, attribute
any `{host: number}` map to hosts, otherwise keep the total in `settings['pulse_revenue']`). The files are written by
your own job (anything that can count visitors per host and revenue per day); `tests/fixtures/pulse` holds made-up
examples.

Added 21 Nov 2026: a Stripe account that sells for several projects is split by product before it is written.
Its node keeps the account's own `day` (pence per currency, payments less refunds made that day), `mrr` and
`subscriptions`, and adds `projects` and `unattributed`:

```json
{"stripe": {"SHARED": {"day": {"gbp": 7899}, "month": {"gbp": 9799}, "payments": 5, "refunded": {"gbp": 2900},
  "subscriptions": 6, "mrr": {"gbp": 35423},
  "projects": {"pailpal": {"day": {"gbp": 499}, "payments": 2, "refunded": {}, "subscriptions": 3, "mrr": {"gbp": 523},
                             "products": {"PailPal Premium": {"id": "prod_...", "day": {"gbp": 199}, "mrr": {"gbp": 523}}}}},
  "unattributed": {"day": {"gbp": 2500}, "payments": 1, "mrr": {"gbp": 500},
                   "why": {"no invoice and no checkout session": ["ch_..."]}}}}}
```

The collector files each project's `day` under that project (matched on the slug exactly) and keeps the rest of
the account's `day` as the label `stripe:SHARED:unattributed`, worked out as the difference so the parts always
add up. `tests/fixtures/pulse_stripe_split` is such a file.

## MCP access

The tracker serves MCP 2025-06-18 over Streamable HTTP at `/mcp`. MCP tools read portfolio data,
maintain tasks, record completed work and submit proposals. The operator can also decide proposals.
Both transports share credential actors, the authority policy and the spending approval check.
A hosted connector can reach the authenticated MCP endpoint through an HTTPS proxy while the console
stays private. The tool catalogue and wire format are in [the API reference](docs/API.md#mcp).

## API (`/api`, JSON; backend writes the exact shapes into `docs/API.md`)

Authenticate the console, health and all API routes when credentials are configured. Require the operator token off loopback or with `SP_REQUIRE_TOKEN=1`. Only the operator can change authority or settle proposals. Validate every input; unknown project slug -> 404.

- `GET /health` -> `{"ok": true}`
- `GET /api/overview` -> portfolio totals (visitors 7d and previous 7d, revenue 30d, monthly cost, stars, counts by
  status, hosts down), an `attention` list (see Health), and one row per project with everything the overview table
  needs: identity, status, kind, priority, primary host, health (`score`, `grade`, `reasons`), visitors 7d +
  previous 7d + a 30-point daily series, revenue 30d, stars, uptime 7d, last push, open tasks, next task, north star.
- Projects: `GET/POST /api/projects`, `GET/PATCH/DELETE /api/projects/{slug}` (GET returns the full project page
  payload: project, hosts with status, metric series, patterns with catalogue info, goals, tasks, notes,
  experiments, costs, actions), `POST /api/projects/{slug}/hosts`, `DELETE /api/hosts/{id}`,
  `GET /api/projects/{slug}/metrics?days=90`, `POST /api/projects/{slug}/metrics` (a hand-typed point).
- Planning CRUD, same shape for each of `goals`, `tasks`, `notes`, `experiments`, `costs`:
  `GET /api/{res}?project={slug}` (omit for all), `POST /api/{res}`, `PATCH /api/{res}/{id}`, `DELETE /api/{res}/{id}`.
  Moving a task to lane `done` stamps `done_at`.
- Patterns: `GET /api/patterns` (the whole grid: catalogue + every project's effective state),
  `PATCH /api/projects/{slug}/patterns/{key}` (`manual_state`, `note`, `evidence`).
- Inbox: `GET /api/inbox?state=new`, `POST /api/inbox/{id}/assign` (`{"project": slug}` or `{"create": {...}}`; a
  `host` item is added to `project_hosts`, a `repo` item sets `projects.repo`), `POST /api/inbox/{id}/ignore`.
- Growth: `GET /api/growth` -> ranked ideas across projects (score = impact x confidence x ease), running
  experiments, momentum (7d vs previous 7d per project), blind spots (live projects with no analytics, with traffic
  and no revenue model, with no goal, with no north star), pattern gaps ranked by how many projects miss them.
- Review: `GET /api/review/weekly` -> this week's numbers per project plus what was done (tasks done, experiments
  ended, agent actions done); `POST /api/review/weekly` saves it with the owner's text as a `notes` row, kind `review`.
- Agent: `GET /api/agent/brief` (ONE JSON with everything the agent needs to decide what to do: every non-retired
  project with its numbers, trends, health, pattern gaps, open goals, tasks, experiments, recent actions, the
  playbooks, and the rules below), `POST /api/agent/runs`, `PATCH /api/agent/runs/{id}`, `GET /api/actions?status=&project=`,
  `POST /api/actions`, `PATCH /api/actions/{id}`, `POST /api/actions/{id}/approve`, `POST /api/actions/{id}/reject`.
  Rule enforced server-side: an action with `risk='approval'` cannot go to `running` or `done` unless it was
  approved (409 otherwise). Projects with `agent_mode='propose'` force every agent action to `risk='approval'`;
  `agent_mode='off'` rejects agent actions (403).
- Sources: `GET /api/sources` -> each collector's last run and next due time, plus the list of things not connected
  (from `settings['pulse_missing']`, missing `POSTHOG_API_KEY`, missing `GITHUB_TOKEN`) each with the exact command
  you run to connect it; `POST /api/collect/{name}` runs one now.
- Ingest: `POST /api/ingest/mac` (from `sync/mac_sync.py`): `{"repos": [{"path", "name", "remote", "last_commit",
  "commits_7d", "commits_30d", "dirty"}], "hlsites": [{"url", "title", "kind", "listed", "updated"}],
  "railway": [{"project", "services": [...]}]}` -> `commits` into `project_metrics` for projects whose `local_path`
  or `repo` matches, everything unmatched into `discovered`.
- Static: `/` serves `static/index.html`; unknown non-API paths also serve it (the frontend routes with the hash).

### Health (`app/logic/health.py`, pure functions, fully tested)

Each project gets a score 0-100, a grade (`good` >= 75, `watch` >= 50, `poor` < 50, `unknown` when there is
nothing to judge, e.g. an idea) and a list of plain-English reasons. Inputs: is any host down, uptime 7d, response
time, certificate days left, traffic trend (7d vs previous 7d), is it measured at all, days since last commit,
overdue tasks, has a goal, effective pattern coverage for the patterns that apply to its kind. Weights are in one
dict at the top of the file.

`attention` on the overview is the cross-project list of what needs a human or the agent today: hosts down,
certificates under 14 days, traffic down over 40% week on week (ignore tiny numbers), live projects that are not
measured, domain or cost renewals within 30 days, tasks overdue, actions waiting for approval.

### Seeding (`app/seed.py`)

On startup: `db.init`, then load `seed/projects.json`, `seed/playbooks.json`, `seed/growth.json` if they exist.
Seeding is idempotent and never overwrites something the owner or the agent changed: projects are inserted by slug only
when missing; hosts added when missing; growth ideas inserted only when the project has no experiments yet;
pattern rows are created (auto `unknown`) for every project x applicable pattern.

`seed/projects.json`: `{"projects": [{"slug", "name", "kind", "status", "tagline", "description", "url", "repo",
"local_path", "hosting", "revenue_model", "north_star", "north_star_target", "priority", "tags", "launched_on",
"hosts": ["pailpal.example"], "costs": [{"item", "amount_gbp", "period", "renews_on"}]}], "ignore": [{"kind", "key", "why"}]}`.
`ignore` entries are written to `discovered` with state `ignored` so they never show in the inbox.

`seed/growth.json`: `{"projects": {"<slug>": {"north_star": "...", "north_star_target": 0, "goals": [{"title",
"metric", "target", "due"}], "ideas": [{"title", "hypothesis", "change", "channel", "metric", "impact",
"confidence", "ease"}], "tasks": [{"title", "kind", "lane"}]}}}`.

## Frontend (`static/`)

A single-page console with hash routes. It is a working tool you open daily on a laptop and sometimes a phone:
dense, fast, legible, light and dark themes (follow the system, with a toggle), no decoration for its own sake.

- `#/` Overview: totals strip, the attention list, then every project as a sortable, filterable table (status,
  kind, health grade), each row with a 30-day visitors sparkline, week-on-week change, revenue, stars, uptime, last
  push, next task. Click through to the project.
- `#/p/{slug}` Project: header (name, links, status, priority, north star and progress, agent mode), tabs:
  **Health** (hosts with up/down, response time, certificate, charts for visitors/views 90 days, stars, revenue,
  the reasons behind the health score), **Patterns** (its row of the grid with why/how and a way to set the manual
  state), **Plan** (goals with progress, tasks by lane, notes and decisions), **Growth** (experiments and ideas with
  scores, playbook steps for its kind), **Agent** (what the agent did and wants to do here), **Settings** (edit
  every field, hosts, costs, manual metric entry, delete).
- `#/patterns` The grid: projects down the side, patterns across the top grouped by Basics / Search / Money /
  Launch / Audience, each cell yes / no / doing / n/a / unknown, click to see evidence and change it. Column totals
  ("7 of 12 have a sitemap").
- `#/plan` Board across all projects: Now / Next / Later / Done, filter by project and kind, add and move tasks
  (buttons, not only drag and drop), plus open goals with progress.
- `#/growth` Ranked ideas, running experiments, momentum, blind spots, pattern gaps, and the weekly review form.
- `#/agent` The agent's runs, an approval queue (Approve / Reject with the full draft visible), and the activity log.
- `#/inbox` Discovered things to file: assign to a project, create a project from it, or ignore. Bulk ignore.
- `#/sources` Collectors (last run, result, "run now") and what is not connected, with the command to connect it.

Rules: never put fetched text into `innerHTML` unescaped (notes and agent text are Markdown: render with a small
safe renderer that escapes first); every write shows success or the server's error; empty states say what to do
next; keyboard reachable; numbers are right-aligned and use `Intl.NumberFormat('en-GB')`, money in GBP.

## Deploy

Docker (`Dockerfile`): one worker, the database on a mounted volume at `/data`, settings from the environment
(`.env.example`), the port published on loopback by Compose. Collection defaults to off. Optional read-only sources (daily stats files, a loom
registry copy) are mounted wherever `SP_PULSE_DIR` and `SP_LOOM_REGISTRY` point.
