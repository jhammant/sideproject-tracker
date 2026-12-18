# Side Project Tracker

A private console built by an indie maker to track a portfolio of small products. See what each project earns,
who uses it, what needs work, and what Gaffer, the growth agent, proposes. You can set a monthly revenue target.

It is one FastAPI process with SQLite and a plain-JavaScript console (no build step, no CDN). Collectors for the
services you use (GitHub, PostHog, Stripe and AdSense through daily stats files, Discord, loom) are optional and off
until you enable scheduling with `SP_COLLECT=1`. Gaffer runs separately and uses the tracker API.

![The Overview page](docs/screenshot-overview.png)

> **Local and remote access.** `make run` listens on `127.0.0.1:8765` and works without a token. Any
> non-loopback bind requires `SP_ACCESS_TOKEN` at startup. Requests must use a loopback `Host` or the host in
> `SP_SITE_URL`. Authenticated installs also accept the worker addresses in `SP_INTERNAL_HOSTS`. Set `SP_REQUIRE_TOKEN=1` behind a reverse
> proxy or tunnel, even on loopback. On a network, use HTTPS or a private encrypted connection.

The operator signs in with any browser username and the access token as the password, or uses it as a Bearer
token. Every route, including `/health`, requires authentication when configured. Give Gaffer, the `sp` CLI
and the Mac sync a distinct `SP_AGENT_TOKEN`. It can read, log work, submit proposals and update tasks.
Use the operator console for paid chat, forced demand searches, settings, budgets, scope, stage changes and decisions on proposals. Keep both
the operator token and the separate spending approval key out of the worker environment.

## Quickstart with the demo data

Python 3.12.

```bash
make demo
```

That creates `.venv`, installs `requirements.txt`, builds `data/demo.db` from the eight made-up projects in `demo/`
(with 35 days of made-up visitors, revenue and uptime), and starts the app at <http://127.0.0.1:8765>. Stop it with
Ctrl-C; `make clean-demo` deletes the demo database. Nothing in the demo talks to the network.

Without `make`:

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python demo/load.py
SP_DB=data/demo.db SP_SEED_DIR=data/demo-seed SP_COLLECT=0 .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8765
```

Tests use no network and a fresh database each:

```bash
make test            # or: .venv/bin/pytest -q tests agent/tests
```

## Connect an agent (MCP)

Point your MCP client at `http://127.0.0.1:8765/mcp` to ask which project earned the most this month,
see what needs attention, or add a task to a project. Use the agent token for everyday work. It gives
access to ten tools. The operator token also allows approval and rejection of proposed actions.

| MCP client | Setup |
|---|---|
| Claude Code | [Register the HTTP server from the CLI](docs/agents/claude-code.md) |
| Claude Desktop | [Add the tracker in the desktop app](docs/agents/claude-desktop.md) |
| claude.ai | [Connect through a protected public HTTPS endpoint](docs/agents/claude-ai.md) |
| Codex | [Configure the tracker in config.toml](docs/agents/codex.md) |
| Cursor | [Add the server to your project](docs/agents/cursor.md) |

## What is on each page

| Page | What it shows |
|---|---|
| Overview | Portfolio totals, revenue against the target, what needs attention today, and one row per project, grouped by family |
| Revenue | The monthly target, the last 30 days and this month so far, and the money by site, family and source |
| Project | Health, the shared patterns, plan, growth experiments, Gaffer's log and settings; the site owner panel and the spend panel |
| Patterns | Every project against every shared pattern (sitemap, analytics, Stripe, launch post ...) |
| Plan | Tasks across all projects (Now / Next / Later / Done) and open goals |
| Growth | Ranked ideas, running experiments, momentum, blind spots, pattern gaps, the weekly review |
| Tills | Can each earning product still take a payment? Each payment path walked daily without paying |
| Spend | Every paid trial Gaffer has proposed: needs a budget, waiting for approval, live, in review, closed, each with its business case and the model panel's view; Approve and Reject; the limits you delegated |
| Demand | The demand radar in two lanes, changes to a site you run and new products, each with a brief, a score and one button; validation tests; the Hacker News threads asking for what you sell, with a drafted reply to copy (nothing is posted) |
| Gaffer | Gaffer's runs and what each cost, its weekly budget and scope, the approval queue, the activity log, and the Claude Code sessions it needed you for |
| Inbox | Hosts, repos and apps found automatically that are not filed under a project yet |
| Sources | Each collector's last run, and what is not connected with the step that connects it |

The build contract is `SPEC.md`. Every endpoint, with an example response, is in `docs/API.md`.

## Add your own projects

The app reads three files from `seed/` at every start (`SP_SEED_DIR` points elsewhere):

- `projects.json`: your projects, hosts and costs, and an `ignore` list of things that must never show in the inbox.
  Copy `demo/projects.json` and edit it. `seed/projects.json` is in `.gitignore`.
- `growth.json` (optional): starting goals, ideas and tasks per project. `demo/growth.json` shows the shape.
- `playbooks.json`: the catalogue of shared patterns and one playbook per kind of project. It is generic; keep it or
  edit it.

```bash
cp demo/projects.json seed/projects.json      # then edit
cp .env.example .env                           # then fill in what you use
make run
```

A seed only adds what is missing and never overwrites a change made on the site: after the first start the database
is the truth. You can also add everything by hand in the console (a project's Settings tab), or from any folder with
the `/sideproject` skill for Claude Code (`skills/sideproject`; link it into `~/.claude/skills`), whose `sp` CLI does
`sp here`, `sp add`, `sp launch`, `sp task`, `sp archive` and `sp revenue`.

Every project has a **family** (`category`); the Overview groups by it and the Revenue page adds up by it.
**Archive** a project with the button on its page (or `sp archive SLUG` in tokenless local mode) to keep its history but take it out of the
everyday views: its hosts are no longer probed and the agent leaves it alone.

## Publish your progress

Give readers a public link to your monthly revenue goal while the tracker stays private, and send them on to
the projects themselves. Open the [example page](tools/public-progress/demo/index.html) locally to see a ledger
made with fictional figures, or see a real one: [the author's side projects and their revenue toward £6k a
month](https://progress.hammantlabs.com/), with a "Try it" link to every live project.
The exporter runs anywhere that can reach your tracker. It makes one read-only request to
`GET /api/revenue` and works with existing instances that return that snapshot.

```bash
cp public-progress.example.json public-progress.json
# Edit the copy to choose your public names, links, target and output directory.
python3 tools/public-progress/export.py --config public-progress.json
```

With the sideproject CLI installed, `sp progress-export --config public-progress.json` does the same job.
Use `--url`, the config's `tracker_url`, or `SP_URL` to select the tracker, in that order. The default is
`http://127.0.0.1:8765`. A protected instance accepts a Bearer token from `SP_AGENT_TOKEN` or, as a fallback,
`SP_ACCESS_TOKEN`. Keep the token in the exporter's environment. The static host needs no credentials.

**Choose what readers see**

- Set `title`, `subtitle`, `owner`, `currency_symbol` and `measurement_note` in the config. The tracker records
  GBP. The symbol changes formatting only. Omit `target` or set it to `null` to use the tracker's target.
  With no target, the page still shows revenue and the month-end projection.
- List slugs in `projects`, in display order. A slug uses the tracker's project name, falling back to the
  configured slug if the name contains a host or URL. An object with `slug`,
  `name` and/or `link` gives it a public name or an explicitly chosen HTTP(S) link. All projects contribute
  to the portfolio totals. The optional **Other projects** row sums recorded amounts for unlisted projects.
  Set `show_other` to `false` to omit it. Money the tracker hasn't attributed to a project can make the
  project shares add up to less than 100%.
- The snapshot shares the updated date, target, month-to-date revenue and percentage of target, the
  tracker's month-end projection, and the last and previous 30 days. Each row shares this month,
  the last 30 days and its share of the portfolio's month-to-date revenue. Missing figures display as a dash.
  Only an individual named project can opt in to `"show_visitors": true` (30-day visitors) or
  `"show_costs": true` (monthly cost). Hidden names, tracker hosts, sources, accounts, connection and failure
  lists, and the raw response are excluded from all three files.
- **Send readers to your projects.** `showcase` lists projects to try, in display order: each has a `name`
  and a one-sentence `description` (what it does, for whom), and optionally a live `url`, a public source `repo`,
  a `category` (projects are grouped under it) and a schema.org `type` (`WebApplication`, the default with a
  `url`; `WebSite`; `VideoGame`; `SoftwareApplication`, the default without one; `MobileApplication`). A project
  with a `url` gets a prominent "Try *name* at *host*" link; one without says "No public site yet". Every
  showcase field is typed by you, never read from the tracker, and it doesn't touch revenue rows or history.
  `showcase_title` (default "Projects") and `showcase_intro` head the section.
- **Help search engines find the page.** `page_title` sets the browser and search title (default `title`) and
  `description` the meta description (default `subtitle`); both feed the Open Graph and Twitter card tags.
  Set `site_url` to the page's public address and the exporter also adds a canonical link, `og:url`, JSON-LD
  (a `WebPage` plus an `ItemList` of the showcase) and writes `robots.txt` and `sitemap.xml` beside the page.
  Links to projects send the page's address as the referrer (`strict-origin-when-cross-origin`), so each
  project's own analytics can see the visits it sent.
- The page opens offline. It includes its own styles and chart, makes no tracker calls, and sets no cookies.
  If you set `analytics_snippet`, the exporter inserts that trusted HTML verbatim at the end of the page.
  Any requests or cookies it introduces depend on the snippet.

**Keep the history and host the files**

`output_dir` is relative to the config file unless absolute. Keep it between runs. Each run replaces the
current month's observation in `history.json` with the latest month-to-date amount, overall and by public
project name. Earlier months keep their last observed figures, which can be partial. A missed month stays
absent. If a name in an earlier month falls outside your new public list, the exporter stops before publishing.
To withdraw or rename it, edit that public history deliberately or publish a fresh output directory.

Deploy only `index.html`, `progress.json` and `history.json` (plus `robots.txt` and `sitemap.xml` when you set
`site_url`) to any static host. For GitHub Pages, put those files at the root of a dedicated publishing branch and select that branch and `/(root)` under
**Settings → Pages → Deploy from a branch**. Readers can then open the site's URL. [GitHub Pages publishing settings](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site)

For a daily refresh, run cron on a machine with private tracker access. This example runs at 06:15 and
loads the tracker URL and token from a private shell environment file. Point `output_dir` at your static
document root or run your host's deploy command after a successful export.

```cron
15 6 * * * . /srv/tracker/progress.env && /usr/bin/python3 /srv/tracker/tools/public-progress/export.py --config /srv/tracker/public-progress.json
```

Use absolute paths in the cron entry. Put `export SP_URL=...` and, if needed, `export SP_AGENT_TOKEN=...`
in the environment file and grant read access only to the account that runs the export.

## How Gaffer's budget and approvals work

Gaffer is the growth agent. It reads `GET /api/agent/brief`, logs every action with `POST /api/actions`, and works
within the scope and limits you set. A fresh tracker includes all projects. Gaffer skips model work until you choose **Set a budget** on the Gaffer page
and enter a weekly or per-run USD amount. It also skips work when it cannot read the budget.

- **Approval queue.** Anything on the approval list (said in your name, money, prices, deleting data, new accounts,
  legal text, reversing a decision) waits for you. An action with `risk: approval` cannot be marked running or done
  until it is approved, and once approved its title, detail and kind cannot change.
- **Money lock.** Until `SP_OWNER_KEY` is set, no budget above £0 can be asked for and nothing that spends can be
  approved. Once it is set, approving spending needs that key; the console asks for it once and keeps it in your
  browser (header `X-Owner-Key`).
- **Model costs.** Each call needs room for its estimate. Claude's `--max-budget-usd` can overshoot by its last
  turn. DeepSeek cost is inferred from the change in account balance. Unpriced engines require a separate opt-in
  on the Gaffer page and show “cost unknown”. They have time and step limits only (Codex's step limit is a prompt).
  Each site owner (Gaffer · <Site>, an agent run in
  charge of one project) has a budget by growth stage ($3 / $8 / $15 a week). Turning an owner on, a higher level, a
  higher stage or a later kill date waits for your approval.
- **Paid trials.** Before proposing to spend money, Gaffer asks several models for their view (the model panel); the
  tracker records where they agree. A trial proposed while a site's budget is £0 waits on the Spend page as "needs a
  budget". Every spend is a trial with a start, an end and a review.
- **Delegated limits.** Set limits once with your key (a site's budget, all budgets together, one trial, an owner
  for a low-stage site, an expiry date). A request inside them is approved by the tracker itself, recorded with
  approver `limit`, and posted to Discord once; anything outside waits for you, with the limit it exceeds.
- **Pause.** "Pause the agent" on the Gaffer page stops new runs; a `STOP` file in the agent's folder stops them for
  good.

`docs/GROWTH.md` is the agent's rule book and `agent/README.md` explains the runner: one short-lived container per
run, Claude Code first, then Codex, Kimi or DeepSeek when that cannot run. You schedule it (`agent/schedule.sh`
prints cron lines).

## Chat and demand drafting

Manual chat and demand requests require the operator token, even on loopback. Model calls stay off until
you set `SP_ACCESS_TOKEN`, `SP_CHAT_PROVIDERS`, `SP_CHAT_WEEKLY_USD` and `SP_CHAT_MAX_CALL_USD`.
The two amounts are positive USD amounts with up to six decimal places. This budget is separate from Gaffer's.
The Ask page and all demand collectors share it from Monday 00:00 UTC. Without enough budget, demand
uses template drafts. `GET /api/chat/status` reports the budget and how much is reserved.

Set the per-call amount to a verified upper bound for **any** request in the chain, including the full input,
output and provider-side fallbacks. Leave calls disabled if you cannot establish that bound. The tracker
reserves the full amount before each request, including retries and tool rounds, and keeps it charged for
the week even on failure. It records reported token counts when available. Actual invoices depend on
provider pricing, so enforce the billing limit with the provider too.

## Collectors (all optional)

Set `SP_COLLECT=1` to run them on their schedule, or run one from the Sources page (`POST /api/collect/{name}`).
A collector only ever requests hosts filed under a project (the till, demand and radar collectors request only the
fixed addresses in their catalogues, and the radar reads `robots.txt` first), and never a name that resolves to a
private, loopback or link-local address. A missing source is "not connected", never an error.

| Collector | Turn it on with | What it adds |
|---|---|---|
| `probe` | `SP_COLLECT=1` | Up or down, response time, certificate days for every tracked host |
| `audit` | `SP_COLLECT=1` | The automatic columns of the patterns grid (sitemap, robots, analytics tag ...) |
| `github` | `GITHUB_USER` (and optionally `GITHUB_TOKEN`) | Stars, forks, issues, last push; unfiled repos go to the inbox |
| `posthog`, `funnel` | `POSTHOG_API_KEY`, `POSTHOG_PROJECT` | Daily views and visitors per host, top pages and referrers, sign-up and checkout counts |
| `gsc` | `GSC_SERVICE_ACCOUNT_FILE` or `GSC_SERVICE_ACCOUNT_JSON` | Read-only Search Console daily figures, top queries and pages |
| `pulse` | `SP_PULSE_DIR` | Visitors, stars and revenue (AdSense, Stripe) from daily stats files your own job writes (format in `docs/API.md`) |
| `loom` | `SP_LOOM_REGISTRY` | Apps in a loom deploy registry that are not filed yet |
| `till` | `config/tills.json` | Each payment path, walked daily without paying (`config/README.md`) |
| `demand` | `config/demand.json`, optionally a budgeted model | Hacker News threads asking for what you sell, with draft replies |
| `radar_*` | `SP_COLLECT=1` | The demand radar's signals: your Search Console queries, Hacker News, GOV.UK, data.gov.uk, Wikipedia |
| `stage` | `SP_COLLECT=1` | Each project's growth stage (0-4), from what is already stored |

`sync/mac_sync.py` sends what only your Mac knows (local repos and their last commits, Railway projects, Route 53
domain renewals) to `POST /api/ingest/mac`. It is standard library only; run it by hand or on a schedule.

Discord (`SP_DISCORD_WEBHOOK`) gets one message when something waits for approval, when an agent run closes, for each
spend proposal, when a host fails two checks running or a till breaks (and again when fixed), and a Monday summary.

Every setting is in `.env.example`.

## Open in Claude Code (optional, Mac)

A task of yours in Now or Next, and anything waiting for your approval (except money and the limits, which are one
click with your key), has an "Open in Claude Code" button. Its link, `sideprojects-item://open?kind=task&id=313`,
names only the item. On a Mac, the small Side Project Tracker Item app (`tools/item-handler`, built with `osacompile`) hands
it to `skills/sideproject/scripts/item_open.py`, which checks the item with the tracker and starts that item's one
Claude Code session in a herdr session, in the project's folder, with `/sideproject work task 313` typed in but not
sent. Pressing it again brings the same session forward. Without the app, a small "plain link" (Claude Code's own
`claude-cli://` link) opens a one-off session instead.

`sp work end` records what the session really needed from you (hands, secret, judgement, access, agent); `access`
and `agent` file a "Session learning" task so the next one goes to Gaffer. The point is to need these sessions less
each week. Set-up: `tools/item-handler/README.md`.

## Run it in Docker

From a fresh checkout, generate two credentials once in the project's private `.env` and start the web service.

```bash
(umask 077
 printf 'SP_ACCESS_TOKEN=%s\n' "$(openssl rand -hex 32)" >> .env
 printf 'SP_AGENT_TOKEN=%s\n' "$(openssl rand -hex 32)" >> .env)
docker compose up -d --build web
```

Open <http://127.0.0.1:8765> and use the `SP_ACCESS_TOKEN` value from `.env` as the browser password.
Compose publishes only that loopback port. The web process listens on all interfaces inside its container,
so the operator token is required. Its database lives in the named volume `tracker-data` at
`/data/sideprojects.db`. Automatic collection defaults to off in both Docker and Python.
To use your own seeds or collector catalogues, bind-mount individual files read-only at
`/app/seed/projects.json`, `/app/seed/growth.json`, `/app/config/tills.json` or `/app/config/demand.json`.

To check the optional worker's connection to the tracker:

```bash
docker compose --profile gaffer build gaffer
docker compose --profile gaffer run --rm gaffer check
```

The worker reaches `http://web:8080` on the Compose network with `SP_AGENT_TOKEN`. Its state and work
directories use separate volumes. Put engine credentials in `agent/secrets/`, mounted read-only.
The profile defaults to `check`. After configuring an engine and your budget, substitute `tick` for `check`
to run one scheduled pass. The web service starts independently of Gaffer.

## Operator settings

Set `SP_OWNER_NAME` to the name you want on the console and in Gaffer’s messages (default `You`).
The API stores the operator as `owner`, and upgrades existing actor records at startup. Use `SP_OWNER_KEY` for the approval key and `X-Owner-Key` for its header. After upgrading, enter the approval key again when the browser asks.
Set the same display name in the runner environment and when running the standalone CLI.
Revenue is tracked in GBP. The monthly target is optional. Set `SP_TARGET_MONTHLY` for an initial target,
or set or clear it on the Revenue page. A choice saved on that page takes precedence.

## Where things are

| Path | What |
|---|---|
| `app/main.py` | The FastAPI app, access checks, static files, error shapes |
| `app/api/`, `app/logic/` | Endpoints and the rules behind them |
| `app/collectors/` | The collectors, the scheduler, and the one network helper |
| `app/schema.sql`, `app/db.py` | The data model |
| `app/seed.py`, `seed/`, `demo/` | First-start content, and the made-up demo portfolio |
| `config/` | Example catalogues for the till and demand collectors |
| `static/` | The console: plain ES modules |
| `agent/` | Gaffer's runner (its own README) |
| `skills/sideproject/` | The `/sideproject` skill and its CLI, `sp` |
| `sync/mac_sync.py` | The Mac sync |
| `tools/item-handler/` | The optional Mac app behind "Open in Claude Code" |
| `templates/GROWTH.md` | The charter template `sp launch` fills |
| `tests/`, `agent/tests/` | `pytest`; fixtures are made up, or saved responses from public APIs (GOV.UK, Hacker News, Wikipedia) |

## Licence

MIT. Copyright (c) 2026 ROLOZOLO LTD.
