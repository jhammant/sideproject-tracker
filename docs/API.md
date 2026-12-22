# Side Project Tracker API

The human operator is recorded as `owner`. A site owner is a Gaffer agent responsible for one project
and writes as `agent`. Display names are independent of these actor IDs.

Everything the console and the growth agent talk to. Written from the code in `app/api/` and checked against a
running instance: every response below was copied from one (a small demo database: four projects, a four-pattern
`playbooks.json`, numbers typed in as the collectors would write them).

## Conventions

- The local base URL is `http://127.0.0.1:8765`. API paths start with `/api`.
- Loopback can run without credentials. Any other bind, an unknown bind, or `SP_REQUIRE_TOKEN=1`
  requires an operator `SP_ACCESS_TOKEN` before the database or collectors start. Set the flag when a
  reverse proxy or tunnel exposes a loopback listener.
- Requests accept a loopback `Host` or the host in `SP_SITE_URL`. With `SP_ACCESS_TOKEN` set, exact
  addresses in `SP_INTERNAL_HOSTS` (default `web:8080,sideprojects:8080`) also work. Other hosts receive `403`.
  Once configured, every read and write, including the console, static files, OpenAPI and `/health`,
  requires authentication. The browser accepts any Basic username with the operator token as password.
  Scripts send `Authorization: Bearer $SP_ACCESS_TOKEN` for operator access. Automation uses
  `Authorization: Bearer $SP_AGENT_TOKEN`. Missing or invalid credentials receive `401`.
- The agent credential can read, record actions, propose work, update tasks and report runs. Operator
  settings, project authority, budgets, pause/resume, scope, delegated limits and approval decisions are
  operator-only (`403` for Gaffer). Spending approvals still require `X-Owner-Key`. The operator-only routes and protected fields are listed in `app/access.py`.
  Ordinary project writes, including MCP tasks, sessions, panels, Mac sync and demand test
  edits, require an in-scope project in `auto` mode. In `propose` mode, submit a proposed action for approval.
  A panel that supports a spend proposal (`decision:` or `spend:`) is also accepted in `propose` mode.
  Approving a spend trial covers running it, so in `propose` mode the agent may record its actuals and readings, log
  changes within the approval, stop it, review it and score its panel. It may also stop (withdraw) a proposal that
  still waits. Projects that are `off` or out of scope refuse all of these, but a project with a trial the operator
  approved stays in scope until that trial is reviewed (or stopped before it ran), and the panel of an approved trial
  can still be scored after that.
  Reassignment checks both projects. Mac sync skips individual protected matches. Planning deletes,
  chat and manual demand collection are operator-only. Chat and both manual demand routes require
  authentication even on loopback. Scheduled demand drafting uses the same provider budget. Gaffer may add to a recorded run cost. Only the operator can correct it downward. Actions record the creating credential as `actor` (`owner` or `gaffer`).
  Historical and tokenless actions have a null actor. The SQLite `api_audit` table records the credential,
  time, method and path for successful database writes. Authors used by domain rules remain `owner` and `agent`.
- Send bodies with `Content-Type: application/json` (`415` otherwise). Browser writes from another origin
  receive `403`. When present, `Sec-Fetch-Site` must be `same-origin` or `none`. Otherwise the host in
  `Origin` must match `Host` or `X-Forwarded-Host`. Scripts normally omit both origin headers.
- Responses over 2 kB are gzip-compressed when the request says `Accept-Encoding: gzip` (the grid is about
  0.5 MB uncompressed; the agent brief is about 65 kB, or 0.75 MB with `full=true`).
- Days are `YYYY-MM-DD`; timestamps are UTC `YYYY-MM-DDTHH:MM:SSZ`.
- Unknown fields in a body are rejected (422), so a typo never passes silently. The one exception is
  `POST /api/ingest/mac`, which ignores what it does not know.
- `PATCH` changes only the fields you send. Sending `null` clears a field that may be empty and is a 422 for one
  that may not (each section says which).
- Booleans are real booleans in responses (`is_primary`, `probe`, `ok`, `measured`).
- A project is always addressed by its `slug`. Other rows by numeric `id`.

## MCP

`POST /mcp` accepts one UTF-8 JSON-RPC 2.0 message per request. Send `Content-Type: application/json`
and `Accept: application/json, text/event-stream`. This stateless server returns JSON for requests.
It issues no session ID. `GET /mcp` returns 405. [Streamable HTTP specification](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports)

1. Send `initialize` with the client's protocol version, capabilities, name and version.
2. Read the negotiated `protocolVersion` (`2025-06-18`) and send it in `MCP-Protocol-Version` on
   subsequent requests. Send `notifications/initialized` without an ID. The server returns 202 with an empty body.
3. Call `tools/list` to discover tools and their input schemas. Use `tools/call` to run one. `ping` returns an empty object.

```json
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"my-client","version":"1"}}}
```

```json
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"list_tasks","arguments":{"project":"kettlewatch","lane":"next"}}}
```

Send `Authorization: Bearer <SP_AGENT_TOKEN value>` on every request. An absent or invalid credential
returns HTTP 401 on a protected tracker. `SP_ACCESS_TOKEN` also enables the two decision tools. Tokenless
loopback serves the full catalogue and retains the API's local approval checks. A successful authenticated
write records the credential and equivalent API method and resource path in `api_audit`. Reads and
handshake messages create no audit entries. On actions the actor is `gaffer` or `owner`.

| Tool | Credential | Inputs and result |
|---|---|---|
| `list_projects` | Agent or operator | Optional `status` and `family` (exact category, case-insensitive). Returns projects with slugs. |
| `get_project` | Agent or operator | `slug`. Returns health, latest metrics, traffic, GBP revenue and open tasks. |
| `portfolio_summary` | Agent or operator | Revenue this month, last 30 days, monthly target, last 30 days as a percentage of target and attention items. |
| `revenue_by_project` | Agent or operator | Per-project GBP figures including `month_to_date` and `last_30d`, with the window end date. Missing observations appear as null. |
| `list_tasks` | Agent or operator | Optional `lane` and `project` slug. |
| `add_task` | Agent or operator | `title` and the optional task fields from the API, including `project`, `lane` and `owner` (assignee). Returns the task ID. |
| `update_task` | Agent or operator | `task_id` and a new `lane`, `detail` or both. |
| `log_action` | Agent or operator | `title`, `evidence`, optional `project`, `detail`, `kind` and `evidence_url`. Records completed work, with evidence in the result. |
| `propose_action` | Agent or operator | `title` and optional `detail`, `project` and `kind`. Creates a proposed action requiring approval. |
| `search` | Agent or operator | `query`. Returns projects and tasks containing the text, ignoring case. |
| `approve_action`, `reject_action` | Operator | `action_id` and optional `note`. Spending approvals still require the existing `X-Owner-Key` header. |

Tool results contain a text content block holding serialized JSON. A domain refusal, such as a missing
project or a blocked approval, returns a tool result with `isError: true` and a readable message.
Malformed JSON, invalid requests, unknown methods and invalid parameters use JSON-RPC errors.
The agent catalogue excludes operator tools and calling a hidden name directly returns an error.

### Endpoints

| Method | Path | What |
|---|---|---|
| GET | `/health` | Liveness |
| GET | `/api/overview` | Totals, attention list, one row per project |
| GET | `/api/projects` | List projects |
| POST | `/api/projects` | Create a project |
| GET | `/api/projects/{slug}` | The whole project page |
| PATCH | `/api/projects/{slug}` | Change a project |
| DELETE | `/api/projects/{slug}` | Delete a project |
| POST | `/api/projects/{slug}/hosts` | Add a host |
| PATCH | `/api/hosts/{id}` | Make a host primary, switch its probe |
| DELETE | `/api/hosts/{id}` | Remove a host |
| GET | `/api/projects/{slug}/metrics` | Daily series |
| POST | `/api/projects/{slug}/metrics` | A hand-typed point |
| GET | `/api/{res}` | List goals / tasks / notes / experiments / costs |
| POST | `/api/{res}` | Create one |
| POST | `/api/goals/{id}/value` | Type in a goal's current value |
| PATCH | `/api/{res}/{id}` | Change one |
| DELETE | `/api/{res}/{id}` | Delete one |
| GET | `/api/patterns` | The shared-patterns grid |
| PATCH | `/api/projects/{slug}/patterns/{key}` | Set one cell |
| GET | `/api/inbox` | Discovered things |
| POST | `/api/inbox/{id}/assign` | File under a project, or make a project from it |
| POST | `/api/inbox/{id}/ignore` | Ignore |
| GET | `/api/growth` | Ideas, experiments, momentum, blind spots, pattern gaps |
| GET | `/api/review/weekly` | This week's numbers and what was done |
| POST | `/api/review/weekly` | Save the review as a note |
| POST | `/api/review/weekly/send` | Post the short weekly summary to Discord; returns `sent`, `text`, `waiting` |
| GET | `/api/agent/brief` | What the agent needs, compact; `?project=slug` for one project in full |
| GET | `/api/agent/rules` | The rules the agent works to, with the whole rule book |
| GET | `/api/config` | Operator display name (`owner_name`, default `You`) |
| GET | `/api/revenue` | The monthly target, last 30 days, this month so far, and revenue by site, family and source |
| POST | `/api/revenue/target` | Set the monthly GBP target (e.g. `{"monthly_gbp": 1000}`) or clear it (`{"monthly_gbp": null}`). Without a target, `target_gbp`, `pct_of_target`, `gap_gbp` and `per_day_needed` are null on Revenue and Overview. |
| GET | `/api/spend` | Real money across the portfolio: each project's envelope, committed, actual, revenue since its budget was set, drawdown, headroom and freeze; the portfolio's totals and caps; what waits for the owner; the last 10 trial reviews and the calibration |
| GET | `/api/spend/reviews` | The newest trial reviews across every site, one line each (`limit`, default 10) |
| GET | `/api/spend/calibration` | How far past plans were from what happened, line by line |
| GET | `/api/spend/items` | The Spend page: every site's items, newest first, in `groups` (`needs_budget`, `waiting`, `live`, `review`, `closed`), each with its business case (`plan_md`), its model `panel` and its `site` (envelope, headroom, why not); the portfolio's totals and caps; `key_configured`. `?project=slug` narrows it |
| GET | `/api/spend/{id}` | One item as the Spend page shows it, with its `group` (the link every Discord post about a proposal carries: `#/spend/<id>`) |
| PUT | `/api/spend/settings` | the owner only: ask for the portfolio caps (`{"portfolio_max_drawdown_gbp", "portfolio_monthly_cap_gbp"}`). `202` with an approval action; nothing changes until the owner approves it |
| GET | `/api/spend/limits` | the owner's delegated approval limits: the figures, whether they are in force (`active`, else `why_inactive`), the form's `defaults`, what was `approved` under them, and the requests waiting `outside` them with the limit each exceeds. See Spend, "Delegated limits" |
| PUT | `/api/spend/limits` | Set the delegated limits (`{"site_budget_max_gbp", "site_budgets_total_max_gbp", "trial_max_gbp", "owner_enable_max_stage", "expires_on"}`). Raising any: the owner only, `202` with an approval action like the caps (`409` while `SP_OWNER_KEY` is not configured). Lowering: `200`, at once, no key |
| DELETE | `/api/spend/limits` | Operator only. Clear the delegated limits so everything waits for the owner again. |
| GET | `/api/projects/{slug}/spend` | One project's envelope, figures, headroom (and which limit decides it), open trial, items with their plan, log and review, and what waits for the owner |
| PUT | `/api/projects/{slug}/spend/envelope` | the owner only: ask for a launch budget and a maximum drawdown (`{"launch_budget_gbp", "max_drawdown_gbp"}`). `202` with an approval action; nothing changes until the owner approves it. Inside the limits the owner delegated: `200`, approved at once (`approved_under_limit`); outside, `limit_why` says which limit it exceeds |
| POST | `/api/projects/{slug}/spend` | Propose a week-long trial with its business case (fields under Spend), optionally with the `panel_id` of its model panel: the item and an approval action for the exact amount. One that does not fit (spending off, or more than the headroom) is kept as `needs_budget` with `budget_short` and no action, and goes to the owner when a budget they raise makes room. Inside the limits the owner delegated, the proposal is approved at once (`approved_under_limit`; outside, `limit_why`). `422` names every missing field; `409` when spending is frozen or the site has an open trial |
| POST | `/api/spend/{id}/actual` | Record the total spent on an item so far (`{"actual_gbp", "evidence"}`); it can only rise. Over the approved amount freezes the project |
| POST | `/api/spend/{id}/log` | A management change within what the owner approved (`409` beyond it), or a daily reading |
| POST | `/api/spend/{id}/pause` | Operator only. Pause an item. |
| POST | `/api/spend/{id}/stop` | Stop an item for good. Gaffer may in `auto` and `propose` projects, not in `off` or out-of-scope ones |
| POST | `/api/spend/{id}/resume` | the owner only: ask to resume a paused item. `202` with an approval action; headroom is checked now and again when they approve |
| POST | `/api/spend/{id}/live` | the owner only: the approved trial is set up and live on the platform. `202` with an approval action |
| POST | `/api/spend/{id}/review` | Close a trial that ran (on its last day, or once stopped): plan against actual on every line, kept on the item and as an experiment (channel `paid`), posted to Discord |
| POST | `/api/panels` | Store a model panel (several engines' blind views on one forecast); the combined median, low, high, spread and "models disagree" per line are worked out here. See Model panel |
| GET | `/api/panels` | Panels, newest first (`subject`, `project`, `limit`); `subject=spend:<id>` also finds the panel attached to that spend item |
| GET | `/api/panels/eligibility?subject=&project=` | May Gaffer store a panel on this subject: `{"allowed", "why"}`. Gaffer checks before paying for one. In `propose` mode the evidence for a spend proposal (`decision:`, `spend:`) is allowed and a forecast is not. `off` and out-of-scope projects refuse both. An unknown project returns `404` |
| GET | `/api/panels/{id}` | One panel with its data pack |
| POST | `/api/panels/{id}/score` | What happened per line (`{"actuals": {"visits": 140}}`): each view's error, the absolute log ratio |
| GET | `/api/panels/track-record` | Per engine: mean error and count over every scored line |
| GET | `/api/scorecard` | Eight weeks of revenue, agent cost, changes shipped, experiments read and what is stuck waiting. If historical costs overflow, the affected weekly or overall cost is `null`. |
| GET | `/api/rollouts` | Each shared pattern across every live project: who has it, who is missing it, who was never checked |
| GET | `/api/agent/details` | Projects with empty details, most important first (`project`, `limit`) |
| POST | `/api/agent/projects/{slug}/fill` | The agent fills in empty details (`{"fields": {...}, "evidence": "...", "run_id": 1}`); a detail the owner set is skipped |
| POST | `/api/agent/unpriced-engines` | Operator only. Send `{"enabled": true}` to allow engines whose cost is unknown. Defaults to off. |
| GET | `/api/agent/budget` | The weekly and per-run caps, what runs since Monday cost, and whether a run may start |
| POST | `/api/agent/budget` | Set a weekly or per-run USD budget. Clearing both disables model work. |
| POST | `/api/agent/runs/skipped` | Record a skipped run with its reason. |
| POST | `/api/agent/runs/{run_id}/calls` | Reserve a model call estimate against the remaining weekly, per-run and owner budgets. |
| GET | `/api/agent/runs/{run_id}/calls` | Inspect calls, their estimates and settlements. |
| PATCH | `/api/agent/calls/{call_id}` | Reconcile once with `cost_usd` (0 to 100,000, matching the run cost range, or null for unknown cost). |
| POST | `/api/agent/scope` | `{"focus": "earning"}`: the agent sees and changes only projects that earn (and finishes trials already approved elsewhere); `"all"`: every project |
| GET | `/api/agent/state` | Is the agent paused, and what its runner last reported; `name` is the agent's name, Gaffer |
| POST | `/api/agent/state` | Pause or resume the agent (`{"paused": true}`); while paused, starting a run is a 409 |
| POST | `/api/agent/runner` | The runner reports its `schedule`, `model` and `limits`; it cannot change the switch |
| GET | `/api/agent/runs` | The agent's runs; each has `agent_name` ("Gaffer", or "Gaffer · <Site>" for an owner run) and its `project` |
| POST | `/api/agent/runs` | Start a run. With `"project": slug` it is that project's owner run: the project's weekly owner budget must have room too (`409` with the reason; a run of its still going holds the per-run cap), and its cost counts against it |
| PATCH | `/api/agent/runs/{id}` | Update or finish a run |
| GET | `/api/actions` | The action log |
| POST | `/api/actions` | Log or propose an action |
| PATCH | `/api/actions/{id}` | Change an action |
| POST | `/api/actions/{id}/approve` | Operator only. Spending requires a configured `SP_OWNER_KEY` and the matching `X-Owner-Key`. An owner-setting request also needs the key when configured. |
| POST | `/api/actions/{id}/reject` | Operator only. Reject a proposal. |
| GET | `/api/agent/owners` | The projects that have an owner, most important first: `slug`, `name`, `agent_name` ("Gaffer · <Site>"), `stage`, `stage_source` (`auto` or `pinned`), `level`, `cadence`, `live_trial`, `due` (a run is owed by the cadence, or daily while a spend trial is live, budget remains and the project is in the agent's scope; `why_not_due` says why not), `last_run_at`, `weekly_budget_usd`, `spent_week_usd`, `remaining_usd`, `kill_on`, `charter_present` |
| GET | `/api/projects/{slug}/owner` | The owner brief: `assigned` (its open agent-owned tasks, worked first), settings, charter, stage with its playbook and why, level with what it may do now, budget, running experiment, funnel (`visit`, `signup`, `checkout`, `paid`, `promo_click`, `cta_click` over the last 7 and 28 days, `null` where not measured), spend, `live_trial`, the last 10 `trial_reviews` from every site and the `calibration` of past trials (each `null` until the spend module exists), the model panel's `panel_track_record`, `radar_outcomes`, `agent_name` and what is waiting for the owner |
| PATCH | `/api/projects/{slug}/owner` | `owner_enabled`, `stage` (pins it; `null` unpins), `level`, `cadence` (`daily`/`weekly`), `kill_on`, `channel`, `goal_metric`, `charter_md`, `charter_path`, `author`. What gives the owner more room (turning it on, level 2, a stage higher than the one in force, a later or removed kill date) answers `202` and proposes the change to the owner instead (`{field}_request`, posted to Discord); approving that action makes it. The rest is made at once and logged as an action |
| POST | `/api/projects/{slug}/owner/outcome` | `{"kind": "merged"|"harm", "ref", "detail"}`. A merge's `ref` is a pull request on the project's GitHub repository (`422` otherwise) and counts once (`409` the second time); the third in a row with no harm asks the owner to confirm level 2 (`level_request`). Any harm withdraws that request and sends a level-2 owner back to level 1. `201` |
| POST | `/api/experiments/{id}/start` | Start an idea (optional body: `metric`, `min_count`, `read_on`, `pages`, `baseline`). `422` until it has a metric, a minimum count and a `read_on` after today; `409` when the project already has one running |
| POST | `/api/experiments/{id}/read` | `{"verdict": "win"|"loss"|"inconclusive", "result", "learnings", "stopped_for_harm"}`: closes a running experiment. `409` before `read_on` unless `stopped_for_harm` is true |
| POST | `/api/sessions` | Log a Claude Code session event: `opened` (`item_open.py` on the Mac when it starts an item's session, or the console's plain link), `started` and `ended` (the sideproject skill's `sp work start|end`). An ending needs `needed` and `outcome`; `access` and `agent` need a `fix`, and file a "Session learning: <fix>" task. See Claude Code sessions |
| GET | `/api/sessions` | The session events, newest first (`project`, `limit`) |
| GET | `/api/sessions/summary` | The Gaffer page's card: this week (from Monday 00:00 UTC) against last week, what each session needed from the owner, minutes, recent fixes, the session-learning tasks still open (`project` narrows it) |
| GET | `/api/sessions/brief` | What `sp work start` prints for one item (`kind=task|action`, `ref`) |
| GET | `/api/tills` | Every earning product's payment path and what the till monitor found when it last walked it (daily, without paying) |
| GET | `/api/tills/{slug}` | One product's till; `404` for a project with no till in the catalogue |
| GET | `/api/demand` | This week's Hacker News demand list (at most five threads, each with a reason and a drafted reply), the weeks before, and what is searched for |
| POST | `/api/demand/refresh` | Search Hacker News again now and replace this week's list. Nothing is posted anywhere. `503` when Hacker News's search does not answer |
| GET | `/api/demand/radar` | The Demand page: this week's eight (`top`: the top 3 changes then the top 5 new ideas, each with its `lane`; `top_by_lane`: `{"modify": [..3], "new": [..5]}`), every opportunity, the validation tests, the radar's sources with their status, the last Keyword Planner imports, `seed_keywords`, the score parts and the test defaults. See Demand radar |
| GET | `/api/demand/keywords.csv` | Every open (or watched) opportunity's keywords, best opportunity first, one a line, each once whatever its case, at most 200 (`text/csv`): paste them into Keyword Planner's Discover new keywords |
| GET | `/api/demand/signals?since=&source=&limit=500` | Raw signals found or found again since a day or a time (8 days ago by default): titles, links, counts, short excerpts, never who wrote anything. At most `limit` from each source, biggest counts first; `by_source` counts them all and `cut` names each source that had more (read it again with `source=`). What the radar pass reads |
| PUT | `/api/demand/opportunities` | The radar pass's weekly set, matched on each one's `key` (idempotent); each item may carry `lane` (`modify` or `new`) and `target_project` (a live project's slug), checked, or defaulted when left out. One already tested, handed or dismissed is skipped and named. Returns the week's eight (`top`, `top_by_lane`) |
| GET | `/api/demand/opportunities?state=&week=` | Every opportunity, ranked by `expected` (then `measured`), each with its score parts and their evidence, `lane`, `target_project` (and `target`: the project, its owner and who Hand to gives the task), `expected`, `measured` (0-4), `confidence`, the panel, its newest test, its newest `brief` (or `null`), `brief_due` with `brief_due_why` (why a new brief is owed, `""` when none is) and `handoff` |
| GET | `/api/demand/opportunities/{id}` | One opportunity |
| POST | `/api/demand/opportunities/{id}/panel` | `{"panel_id"}`: attach the model panel made for it (`POST /api/panels`, subject `demand:<key>`). `409` for a panel about anything else |
| GET | `/api/demand/opportunities/{id}/brief-pack` | What the runner gives the model for its brief: the opportunity, `measured` (the figures the tracker measured for its lane; for a change also `existing_pages`, the target site's live pages from its own sitemap, and each query's `position` and `no_page`), `evidence` (each signal and evidence link with the `cite` to use: `s<id>`, `e<n>`), `required`, `tracker_fills`, `shape`, `rules`, the newest brief, `brief_due` and `brief_due_why` |
| POST | `/api/demand/opportunities/{id}/brief` | Gaffer's brief: `{"body", "markdown", "engine", "cost_usd", "run_id"}`. Checked: `422` with `detail` a list of every reason when a required field is missing, a claim cites nothing behind the opportunity, a number is in none of its sources nor the tracker's figures, a link is not one of the opportunity's sources, or (a change) a page item proposes a page the site already has (see "What the site already has" below). The figures the tracker measures replace whatever was sent; the stored markdown is the tracker's rendering. `201` `{"brief", "id", "version"}`; `409` unless open or watched |
| GET | `/api/demand/opportunities/{id}/brief` | The newest brief (`404` when there is none) |
| POST | `/api/demand/opportunities/{id}/hand` | Hand to <Site>, operator only (`403` for Gaffer): the change brief becomes a task in Now on the target project, owned by `agent` when its owner is on, else by `owner` (with Open in Claude Code); the opportunity is `handed`. `409` for a new idea, without a brief, with a brief written for another site or older evidence, or one not checked against the site's existing pages (`brief_due`, the reason in `brief_due_why`), or when the target is not live |
| POST | `/api/demand/opportunities/{id}/outcome` | Four weeks after a handed task is done (`409` before), once (`409` after): `{"clicks_after"}` (the tracker's Search Console figure when left out), `note`, `run_id`, `author` (`owner` counts only from the console; the note is the agent's otherwise). Written into the opportunity's `outcome` and a review note on the project. `201` |
| POST | `/api/demand/opportunities/{id}/test` | Test this, operator only (`403` for Gaffer): a validation test, an idea project (agent mode `propose`) and a task for the owner in Now ("Build the validation page for <need>", with Open in Claude Code, and the brief's validation spec when there is a brief). `201`; `409` unless it is open or watched |
| POST | `/api/demand/opportunities/{id}/dismiss` | `{"reason"}` (required): for good; a later pass never puts it back |
| POST | `/api/demand/opportunities/{id}/watch` | `{"watch": true|false}` |
| POST | `/api/demand/opportunities/{id}/reopen` | operator only (`403` for Gaffer): a dismissed or killed opportunity back on the list |
| GET | `/api/demand/tests` and `/api/demand/tests/{id}` | The validation tests, each with its bar, dates, task, £25 trial (through the spend path), reviews, and `measured`: what the tracker counted for the page over the test's days (`null` when a figure was not measured, never 0) |
| PATCH | `/api/demand/tests/{id}` | Send `page_url` and `started_on` together to start counting. Gaffer receives `202` pending approval in `propose` mode. Only the operator can backdate or change `bar_signup_pct`, `bar_preorders`, `price_gbp` or `days`. |
| POST | `/api/demand/tests/{id}/plan` | Plan the build, operator only (`403` for Gaffer), once the test passed (`409` before, or when already planned, or with no brief MVP): one build task per MVP feature on the idea project, the owner's (the first in Now), and the idea project set to `building`. `201` with the test (`build_tasks`, `planned_at`) |
| POST | `/api/demand/tests/{id}/review` | Day 7 review with `visits`, `signups`, `preorders` (measured when omitted), `cost_gbp`, `verdict` (`build`, `kill`, `extend`) and `why`. Returns `201` when filed or `202` pending operator approval. See the review rules below for `409` and `422` responses. |
| POST | `/api/demand/import` | A Keyword Planner export as JSON `{"csv": "<the file's text>", "filename"}`. `201` with what it matched |
| GET | `/api/demand/sources` | The radar's sources: status (`connected`, `not_connected`, `failing`, `not_run`), what each last found, and the exact setup step for those not connected |
| POST | `/api/demand/sources/{collector}/collect` | Collect one radar source now (`radar_hn`, `radar_govuk` ...), even if this week's collection is done; recorded like any collector run. `429` (with `Retry-After`) within 15 minutes of its last collection |
| GET | `/api/sources` | Collectors and what is not connected; `demand_sources` is the radar's sources (as `GET /api/demand/sources`) |
| POST | `/api/collect/{name}` | Run one collector now. The demand collector requires operator authentication. |
| POST | `/api/sources/revenue-map` | Map or unmap a revenue label. Worker writes check both the existing project and its replacement. |
| POST | `/api/ingest/mac` | What the Mac knows |
| GET | `/api/chat/status` | Is the chat set up: the providers in `SP_CHAT_PROVIDERS` by name, model and host (never a key), which setting is missing when it is not, and which provider answered last |
| POST | `/api/chat` | Ask a question: `{"message", "conversation_id"?}` is kept as a conversation, `{"messages": [...]}` is answered once and not kept. Returns the reply (`content`), `provider`, `model`, the look-ups it made (`tools`, `looked_at`) and the providers tried (`attempts`). Tools are read-only. The server records conversations and provider usage. `503` when the provider or spending budget is unavailable, `502` when none answered |
| GET | `/api/chat/conversations` | The kept conversations, newest first |
| GET | `/api/chat/conversations/{id}` | One conversation with its messages |
| DELETE | `/api/chat/conversations/{id}` | Delete a conversation and its messages |
| GET | `/api/analytics` | The portfolio's analytics over the last 30 complete days: `totals`, `channels` (search, social, ai, referral, direct, internal; shares are of arrivals, a page view that did not come from one of the owner's own sites), `sites` (one row per project), `referrers`, `countries`, `devices`, `landing_pages`, `search` (Search Console: per site, top queries, `opportunities`, daily clicks and impressions), `no_search`, `revenue` (pounds per 1,000 visitors over the days that have both numbers), `conversions` (custom events) and `findings`. `window` is the days covered; `sources` says what each collector last read and the step that connects one that has read nothing. A number that was not measured is `null`, never `0` |
| GET | `/api/analytics/findings` | Only the findings: `{"kind", "project", "name", "text", "detail"}` each, most important first (a few kB, for the growth agent) |
| GET | `/api/projects/{slug}/analytics` | One project's analytics: its row from `/api/analytics` plus the full `referrers`, `utm`, `campaigns` (visits by `utm_campaign`: `campaign`, `views`, `week`, `first_day`, `last_day`, `sources`, `mediums` and `days`, the count per day; a paid trial is `trial-<id>`; `null` until the collector has broken campaigns down), `landing_pages`, `countries`, `devices`, `events`, `engagement` (time on page), `weekdays`, `search` (with `queries`, `query_opportunities`, `pages`, `page_opportunities`, `days`, `weekdays`) and its own `findings`. `why_not_measured` and `why_no_search` say why a part is `null`. `404` for an unknown slug |
| GET | `/ and anything else` | The console (static files) |

### Errors

Every error is `{"detail": "<one readable line>"}`. Validation errors (422) add `errors`, a list of
`{"field", "message"}`. Show `detail` to the user as it is.

| Status | When |
|---|---|
| `404` | Unknown project slug, row id, pattern key, collector name, or API path |
| `409` | The change collides with what exists: slug or host already taken, an action that needs approval, a move that is not allowed, a change to the text of an action after it was approved |
| `403` | The agent tried to act on a project whose `agent_mode` is `off`; or a write came from another site |
| `415` | A body that is not declared as `application/json` |
| `422` | The body or query is not valid |

```text
POST /api/tasks
```

```json
{
  "title": "",
  "lane": "someday"
}
```

Response `422`:

```json
{
  "detail": "title: String should have at least 1 character; lane: Input should be 'now', 'next', 'later' or 'done'",
  "errors": [
    {
      "field": "title",
      "message": "String should have at least 1 character"
    },
    {
      "field": "lane",
      "message": "Input should be 'now', 'next', 'later' or 'done'"
    }
  ]
}
```

```text
GET /api/projects/nope
```

Response `404`:

```json
{
  "detail": "no project with the slug 'nope'"
}
```

### What the numbers mean

- A project's traffic is the sum over its hosts.
- `as_of` is the last complete day that has traffic numbers: yesterday, or up to three days back while the daily
  update has not landed. `visitors_7d` is the 7 days ending on `as_of`; `visitors_prev_7d` the 7 before;
  `visitors_30d` and `visitors_series` the 30 ending on `as_of`. Today is never counted (it is not finished).
- A traffic number is `null` when no day in the window has data (not measured), and `0` only when it was measured as 0.
- **Two weeks are only compared when they can be.** `traffic_days` is `{"week", "previous_week", "comparable"}`
  (or `null` for a project with no visitor numbers): how many of each week's 7 days were reported, and whether
  the weeks may be set against each other. A day counts as reported when the project has a number for it, or when
  a source that counts this project reported other sites that day (so the project had no visitors). The weeks are
  `comparable` when all 14 days are reported, the project already had numbers when the earlier week began, and
  none of its hosts changed from the edge log to PostHog in between. Otherwise `visitors_change_pct` is `null`,
  no "traffic drop" is raised and health does not judge the trend. In `totals` (overview, weekly review) the
  change is worked out over the comparable projects only: `visitors_compared` gives how many and their two sums.
- **One source per host.** From the first day PostHog reports a host, only PostHog's rows are read for it; a day
  PostHog has no row for is a day with no page views, and the edge log's (differently counted) figure for that
  day is ignored. `visitors_source` on a project is `"posthog"`, `"edge"` (or another source name), `"mixed"`
  or `null`. PostHog's "visitors" are page views: the shared cookieless loader gives every page view a new id.
- `revenue_30d` / `revenue_7d` sum `revenue_gbp` over the 30 / 7 complete days ending yesterday (revenue only
  arrives for finished days). They are `null`, not `0`, for a project that has never had a revenue figure;
  `totals.revenue_30d` is `null` when no project has one, and `totals.revenue_not_connected` names the money
  sources the daily stats files have no key for (`["AdSense", "Stripe"]`).
- `monthly_cost` is `null` when no cost with an amount has been entered (a row with amount 0 is a reminder, not a
  cost); `totals.costs_without_amount` counts such rows.
- `uptime_7d` is the percentage of probes that passed in the last 7 days. `response_ms` is the mean of passing probes since yesterday.
- `cert_days` is whole days left, rounded down: `0` means it expires today (still valid), negative means expired.
- `last_push` is the newer of GitHub's `pushed_at` and the Mac's last local commit. `days_since_push` is `null`
  when the only source is a Mac sync more than 2 days old: the last commit is still shown, but its age is not judged.
- `measured` is `null` (nothing to measure) for a project with no host, and for one with no numbers whose
  Analytics pattern is `na`: set that by hand for a gated tool and the "not measured" reminder stops.
- A live project that is not measured scores 74 at most (`watch`), however well it answers.
- The Money patterns follow `revenue_model`: `adsense` and `ads_txt` apply to `ads`; `stripe` and
  `pricing_page` to `subscriptions` and `one-off`. With another model they read `na` (unless the audit found
  them in place, or a manual state says otherwise); with no model chosen yet everything applies.
- `health`: `score` 0-100 or `null`, `grade` `good` (>= 75) / `watch` (>= 50) / `poor` / `unknown`, and `reasons`, worst first.

## Health check

```text
GET /health
```

Response `200`:

```json
{
  "ok": true
}
```

## Overview

### `GET /api/overview`

The whole front page in one call: portfolio totals, the attention list, one row per project (every status,
ordered by priority then name).

```text
GET /api/overview
```

Response `200`:

```json
{
  "today": "2026-11-20",
  "as_of": "2026-11-19",
  "series_days": ["2026-11-17", "2026-11-18", "2026-11-19"],
  "totals": {
    "projects": 4,
    "by_status": {
      "idea": 1,
      "building": 0,
      "live": 3,
      "paused": 0,
      "retired": 0
    },
    "visitors_7d": 4501,
    "visitors_prev_7d": 4351,
    "visitors_change_pct": 3.4,
    "visitors_compared": {
      "projects": 2,
      "week": 4501,
      "previous_week": 4351
    },
    "views_7d": 11270,
    "revenue_30d": 25.66,
    "revenue_not_connected": ["Stripe"],
    "monthly_cost": 1.0,
    "costs_without_amount": 0,
    "stars": 120,
    "hosts": 2,
    "hosts_down": 1,
    "hosts_down_list": ["minigame.example.com"],
    "open_tasks": 1,
    "overdue_tasks": 0,
    "awaiting_approval": 0,
    "inbox_new": 3
  },
  "attention": [
    {
      "kind": "host_down",
      "severity": "high",
      "project": "minigame",
      "project_name": "Mini Game",
      "title": "minigame.example.com is down",
      "detail": "timed out after 10 s; down since 2026-11-20T06:25:00Z",
      "ref": {
        "type": "host",
        "id": "minigame.example.com"
      }
    },
    {
      "kind": "cert_expiring",
      "severity": "medium",
      "project": "minigame",
      "project_name": "Mini Game",
      "title": "The certificate for minigame.example.com expires in 9 days",
      "detail": "Renew it before browsers start refusing the site",
      "ref": {
        "type": "host",
        "id": "minigame.example.com"
      }
    },
    {
      "kind": "traffic_drop",
      "severity": "medium",
      "project": "minigame",
      "project_name": "Mini Game",
      "title": "Visitors down 61% week on week",
      "detail": "217 visitors the week before, 84 in the last 7 days",
      "ref": {
        "type": "project",
        "id": "minigame"
      }
    }
  ],
  "projects": [
    {
      "slug": "pailpal",
      "name": "PailPal",
      "kind": "product",
      "status": "live",
      "priority": 1,
      "tagline": "Bin day reminders",
      "url": "https://pailpal.example",
      "repo": "example-user/pailpal",
      "hosting": "railway",
      "revenue_model": "ads",
      "agent_mode": "auto",
      "tags": ["uk"],
      "primary_host": "pailpal.example",
      "hosts_down": [],
      "visitors_7d": 4417,
      "visitors_prev_7d": 4134,
      "visitors_change_pct": 6.8,
      "visitors_30d": 8551,
      "views_7d": 11270,
      "visitors_series": [null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, 582, 577, 572, 600, 595, 590, 618, 613, 608, 636, 631, 626, 654, 649],
      "measured": true,
      "revenue_30d": 25.66,
      "stars": null,
      "uptime_7d": 99.31,
      "response_ms": 190,
      "cert_days": 61,
      "last_push": "2026-11-19T21:04:10Z",
      "days_since_push": 1,
      "open_tasks": 1,
      "overdue_tasks": 0,
      "next_task": {
        "id": 1,
        "title": "Submit the sitemap",
        "lane": "now",
        "due": null,
        "owner": "owner",
        "priority": 3
      },
      "open_goals": 1,
      "monthly_cost": 1.0,
      "north_star": "visitors_30d",
      "north_star_target": 20000.0,
      "north_star_current": 8551,
      "north_star_progress": 0.428,
      "hosts": ["pailpal.example", "pailpal.app"],
      "health": {
        "score": 85,
        "grade": "good",
        "reasons": ["2 of 24 shared patterns are in place", "Uptime was 99.3% over the last 7 days"]
      },
      "patterns": {
        "yes": 2,
        "applicable": 24,
        "known": 2
      }
    }
  ]
}
```

Shortened here: `series_days` shows the last 3 of 30; `attention` shows the first 3 of 4; `projects` shows the first 1 of 4.

Notes:

- `series_days` are the 30 dates that every `visitors_series` lines up with (oldest first).
- Each project row also has `visitors_source` and `traffic_days` (see "What the numbers mean"); `revenue_30d` and
  `monthly_cost` may be `null`. `totals.visitors_change_pct` covers only the projects counted in
  `totals.visitors_compared`.
- `totals.hosts` counts probed hosts that have been checked at least once; `totals.stars` sums each project's latest count.
- `totals.monthly_cost` includes shared costs (no project). Yearly costs count as a twelfth; one-off costs as 0.
- Project row: `visitors_change_pct` is `null` when there is no previous week to compare with. `measured` is `null` for a
  project with no hosts. `next_task` is the first open task (lane `now`, then `next`, then `later`) or `null`.
  `north_star_current` is filled when `north_star` names a number we hold (see Goals); `north_star_progress` is 0..1.
  `patterns` is `{yes, applicable, known}` for a compact "7 of 12" cell.

`attention` items, most serious first. `severity` is `high`, `medium` or `low`. `ref` says what to open.

| `kind` | Meaning | `ref.type` / `ref.id` |
|---|---|---|
| `host_down` | A probed host failed its latest check | `host` / host name |
| `cert_expiring` | Certificate has under 14 days left (high under 7) | `host` / host name |
| `approval_waiting` | An action with risk `approval` is still `proposed` | `action` / action id |
| `traffic_drop` | Visitors down more than 40% week on week (previous week at least 50) | `project` / slug |
| `task_overdue` | An open task is past its `due` (medium after 7 days) | `task` / task id |
| `renewal` | A cost renews within 30 days (medium within 7) | `cost` / cost id |
| `not_measured` | A live project with hosts and no visitor numbers in 30 days | `project` / slug |

## Projects

Project fields (all optional on create except `name`):

| Field | Type | Notes |
|---|---|---|
| `slug` | string | Lowercase letters, digits, dashes. Made from `name` when left out. Cannot be changed later. |
| `name` | string | Required, 1-300 characters |
| `kind` | string | `product` `site` `game` `api` `oss` `tool` `idea` (default `site`) |
| `status` | string | `idea` `building` `live` `paused` `retired` (default `live`) |
| `tagline`, `repo`, `local_path`, `hosting`, `north_star` | string | Up to 300 characters |
| `description` | string | Markdown |
| `url` | string | Must start with `http://` or `https://` (or be empty) |
| `revenue_model` | string | `""` `ads` `subscriptions` `one-off` `affiliate` `none` |
| `north_star_target` | number or null |  |
| `priority` | integer | 1 (top) to 5, default 3 |
| `agent_mode` | string | `auto` `propose` `off` (default `auto`) |
| `tags` | list of strings | Up to 20 |
| `launched_on` | day or null |  |
| `hosts` | list of strings | Create only. Each is cleaned like `POST .../hosts`; the first becomes the primary host. |

### `GET /api/projects`

Every project, ordered by priority then name. Optional filters: `?status=live`, `?kind=oss`.

```text
GET /api/projects?kind=product
```

Response `200`:

```json
{
  "projects": [
    {
      "id": 1,
      "slug": "pailpal",
      "name": "PailPal",
      "kind": "product",
      "status": "live",
      "tagline": "Bin day reminders",
      "description": "",
      "url": "https://pailpal.example",
      "repo": "example-user/pailpal",
      "local_path": "~/dev/pailpal",
      "hosting": "railway",
      "revenue_model": "ads",
      "north_star": "visitors_30d",
      "north_star_target": 20000.0,
      "priority": 1,
      "agent_mode": "auto",
      "tags": ["uk"],
      "launched_on": "2025-03-01",
      "created_at": "2026-11-20T09:51:35Z",
      "updated_at": "2026-11-20T09:51:35Z",
      "hosts": ["pailpal.example", "pailpal.app"],
      "primary_host": "pailpal.example"
    }
  ]
}
```

### `POST /api/projects`

Creates the project, its hosts and its pattern rows. `201` with the project. `409` when the slug or a host is taken.

```text
POST /api/projects
```

```json
{
  "name": "Hey Quillmate",
  "kind": "site",
  "tagline": "Chess openings trainer",
  "url": "https://quillmate.example",
  "priority": 2,
  "tags": ["chess"],
  "hosts": ["https://www.quillmate.example/"]
}
```

Response `201`:

```json
{
  "id": 5,
  "slug": "hey-quillmate",
  "name": "Hey Quillmate",
  "kind": "site",
  "status": "live",
  "tagline": "Chess openings trainer",
  "description": "",
  "url": "https://quillmate.example",
  "repo": "",
  "local_path": "",
  "hosting": "",
  "revenue_model": "",
  "north_star": "",
  "north_star_target": null,
  "priority": 2,
  "agent_mode": "auto",
  "tags": ["chess"],
  "launched_on": null,
  "created_at": "2026-11-20T09:51:39Z",
  "updated_at": "2026-11-20T09:51:39Z",
  "hosts": ["quillmate.example"],
  "primary_host": "quillmate.example"
}
```

```text
POST /api/projects
```

```json
{
  "name": "Copy",
  "hosts": ["quillmate.example"]
}
```

Response `409`:

```json
{
  "detail": "quillmate.example already belongs to the project 'hey-quillmate'"
}
```

### `GET /api/projects/{slug}`

The whole project page in one response.

```text
GET /api/projects/pailpal
```

Response `200`:

```json
{
  "project": {
    "id": 1,
    "slug": "pailpal",
    "name": "PailPal",
    "kind": "product",
    "status": "live",
    "tagline": "Bin day reminders",
    "description": "",
    "url": "https://pailpal.example",
    "repo": "example-user/pailpal",
    "local_path": "~/dev/pailpal",
    "hosting": "railway",
    "revenue_model": "ads",
    "north_star": "visitors_30d",
    "north_star_target": 20000.0,
    "priority": 1,
    "agent_mode": "auto",
    "tags": ["uk"],
    "launched_on": "2025-03-01",
    "created_at": "2026-11-20T09:51:35Z",
    "updated_at": "2026-11-20T09:51:35Z"
  },
  "summary": {
    "primary_host": "pailpal.example",
    "hosts_down": [],
    "visitors_7d": 4417,
    "visitors_prev_7d": 4134,
    "visitors_change_pct": 6.8,
    "visitors_30d": 8551,
    "views_7d": 11270,
    "visitors_series": [null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, null, 582, 577, 572, 600, 595, 590, 618, 613, 608, 636, 631, 626, 654, 649],
    "measured": true,
    "revenue_30d": 25.66,
    "stars": null,
    "uptime_7d": 99.31,
    "response_ms": 190,
    "cert_days": 61,
    "last_push": "2026-11-19T21:04:10Z",
    "days_since_push": 1,
    "open_tasks": 1,
    "overdue_tasks": 0,
    "next_task": {
      "id": 1,
      "title": "Submit the sitemap",
      "lane": "now",
      "due": null,
      "owner": "owner",
      "priority": 3
    },
    "open_goals": 1,
    "monthly_cost": 1.0,
    "north_star_current": 8551,
    "north_star_progress": 0.428,
    "views_30d": 21511,
    "revenue_7d": 25.66
  },
  "health": {
    "score": 85,
    "grade": "good",
    "reasons": ["2 of 24 shared patterns are in place", "Uptime was 99.3% over the last 7 days"],
    "components": [
      {
        "key": "availability",
        "label": "Up right now",
        "weight": 25,
        "score": 1.0,
        "points": 25.0,
        "reason": null
      },
      {
        "key": "uptime",
        "label": "Uptime, 7 days",
        "weight": 15,
        "score": 0.6,
        "points": 9.0,
        "reason": "Uptime was 99.3% over the last 7 days"
      }
    ]
  },
  "hosts": [
    {
      "id": 1,
      "host": "pailpal.example",
      "is_primary": true,
      "probe": true,
      "status": {
        "checked_at": "2026-11-20T09:51:39Z",
        "ok": true,
        "status_code": 200,
        "ms": 187,
        "error": "",
        "cert_days": 61,
        "down_since": null
      }
    },
    {
      "id": 2,
      "host": "pailpal.app",
      "is_primary": false,
      "probe": true,
      "status": null
    }
  ],
  "metrics": {
    "days": 90,
    "dates": ["2026-11-18", "2026-11-19", "2026-11-20"],
    "series": {
      "visitors": [654, 649, null],
      "views": [1652, 1673, null],
      "response_ms": [182, 181, null],
      "uptime_pct": [100, 100, null],
      "revenue_gbp": [7.9, 8.64, null]
    },
    "sources": {
      "response_ms": "probe",
      "uptime_pct": "probe",
      "views": "posthog",
      "visitors": "posthog",
      "revenue_gbp": "pulse"
    },
    "hosts": {
      "pailpal.example": {
        "response_ms": [182, 181, null],
        "uptime_pct": [100, 100, null],
        "views": [1652, 1673, null],
        "visitors": [654, 649, null]
      }
    }
  },
  "patterns": [
    {
      "key": "analytics",
      "label": "Analytics",
      "group": "Basics",
      "auto": true,
      "applies_to": ["product", "site", "game"],
      "why": "Know who visits",
      "how": "Add the shared loader",
      "state": "yes",
      "auto_state": "yes",
      "manual_state": "",
      "evidence": "labs.example/a.js",
      "note": "",
      "checked_at": "2026-11-20T09:51:39Z",
      "updated_at": null
    },
    {
      "key": "readme_quality",
      "label": "README",
      "group": "Basics",
      "auto": false,
      "applies_to": ["oss"],
      "why": "First impression",
      "how": "Screenshot, install, usage",
      "state": "na",
      "auto_state": "unknown",
      "manual_state": "",
      "evidence": "",
      "note": "",
      "checked_at": null,
      "updated_at": null
    }
  ],
  "playbook": {
    "kind": "product",
    "title": "Grow a product",
    "steps": [
      {
        "title": "Fix search basics",
        "detail": "Sitemap first",
        "channel": "seo"
      }
    ]
  },
  "goals": [
    {
      "id": 1,
      "project_id": 1,
      "title": "20k visitors a month",
      "metric": "visitors_30d",
      "baseline": null,
      "target": 20000.0,
      "due": "2027-01-31",
      "status": "open",
      "created_at": "2026-11-20T09:51:35Z",
      "closed_at": null,
      "project": "pailpal",
      "project_name": "PailPal",
      "current": 8551,
      "progress": 0.428
    }
  ],
  "tasks": [
    {
      "id": 1,
      "project_id": 1,
      "title": "Submit the sitemap",
      "detail": "",
      "lane": "now",
      "kind": "growth",
      "owner": "owner",
      "priority": 3,
      "position": 0.0,
      "due": null,
      "created_at": "2026-11-20T09:51:35Z",
      "done_at": null,
      "project": "pailpal",
      "project_name": "PailPal"
    }
  ],
  "notes": [],
  "experiments": [
    {
      "id": 2,
      "project_id": 1,
      "title": "Email digest",
      "hypothesis": "",
      "change": "",
      "channel": "email",
      "metric": "",
      "baseline": null,
      "target": null,
      "result": null,
      "status": "idea",
      "verdict": "",
      "impact": 4,
      "confidence": 5,
      "ease": 9,
      "learnings": "",
      "author": "owner",
      "started": null,
      "ended": null,
      "created_at": "2026-11-20T09:51:35Z",
      "project": "pailpal",
      "project_name": "PailPal",
      "score": 180
    }
  ],
  "costs": [
    {
      "id": 1,
      "project_id": 1,
      "item": "pailpal.example domain",
      "amount_gbp": 12.0,
      "period": "year",
      "renews_on": "2026-12-01",
      "note": "",
      "project": "pailpal",
      "project_name": "PailPal",
      "monthly_gbp": 1.0
    }
  ],
  "actions": [],
  "top": {
    "pailpal.example": {
      "pages": [
        {
          "path": "/",
          "views": 4210
        },
        {
          "path": "/councils/leeds",
          "views": 388
        }
      ],
      "referrers": [
        {
          "referrer": "google.com",
          "visitors": 2904
        }
      ]
    }
  }
}
```

Shortened here: `health.components` shows the first 2 of 10; `metrics.dates` shows the last 3 of 90; `metrics.series.*` shows the last 3 of 90; `metrics.hosts.*.*` shows the last 3 of 90; `patterns` shows the first 2 of 27; `experiments` shows the first 1 of 2.

Sections:

| Key | What |
|---|---|
| `project` | The stored fields |
| `summary` | The same computed numbers as its overview row, plus `views_30d` and `revenue_7d` |
| `health` | `score`, `grade`, `reasons`, and `components`: one per part judged, with `weight`, `score` (0..1, `null` = could not be judged), `points` and `reason` |
| `hosts` | Each with `id`, `host`, `is_primary`, `probe` and `status` (`null` until first probed): `checked_at`, `ok`, `status_code`, `ms`, `error`, `cert_days`, `down_since` |
| `metrics` | Exactly `GET /api/projects/{slug}/metrics?days=90` without the `project` key |
| `patterns` | Every catalogue pattern (catalogue fields + the cell fields of `GET /api/patterns`); `state` is `na` when it does not apply |
| `playbook` | The playbook for its kind from `seed/playbooks.json`, or `null` |
| `goals`, `tasks`, `notes`, `experiments`, `costs` | The rows of `GET /api/{res}?project={slug}` |
| `actions` | Its latest 100 agent actions, newest first |
| `top` | `{host: {...}}` from the PostHog collector (top pages and referrers) for its hosts; `{}` when not connected |

### `PATCH /api/projects/{slug}`

Any project field except `slug` and `hosts`. `null` is accepted only for `north_star_target` and `launched_on`.
Changing `kind` adds the pattern rows that now apply. Returns the project as `POST` does.

```text
PATCH /api/projects/hey-quillmate
```

```json
{
  "status": "building",
  "north_star": "weekly_visitors",
  "north_star_target": 500
}
```

Response `200`:

```json
{
  "id": 5,
  "slug": "hey-quillmate",
  "name": "Hey Quillmate",
  "kind": "site",
  "status": "building",
  "tagline": "Chess openings trainer",
  "description": "",
  "url": "https://quillmate.example",
  "repo": "",
  "local_path": "",
  "hosting": "",
  "revenue_model": "",
  "north_star": "weekly_visitors",
  "north_star_target": 500.0,
  "priority": 2,
  "agent_mode": "auto",
  "tags": ["chess"],
  "launched_on": null,
  "created_at": "2026-11-20T09:51:39Z",
  "updated_at": "2026-11-20T09:51:39Z",
  "hosts": ["quillmate.example"],
  "primary_host": "quillmate.example"
}
```

### `DELETE /api/projects/{slug}`

Deletes the project and everything under it (hosts, goals, tasks, notes, experiments, costs, patterns, actions,
its own metrics). Inbox items that were filed under it go back to `new`. The seed will not re-create it.

```text
DELETE /api/projects/throwaway
```

Response `200`:

```json
{
  "deleted": "throwaway"
}
```

### `POST /api/projects/{slug}/hosts`

| Field | Type | Notes |
|---|---|---|
| `host` | string | Required. A URL or host name; stored lowercase with no scheme, path, port or leading `www.`. IP addresses and single-label names are rejected (422). |
| `is_primary` | boolean | Default `false`; the project's first host is primary regardless |
| `probe` | boolean | Default `true`: include it in uptime checks and the pattern audit |

`201` with the host. `409` when another project (or this one) already has it.

```text
POST /api/projects/hey-quillmate/hosts
```

```json
{
  "host": "https://API.quillmate.example/v1",
  "probe": false
}
```

Response `201`:

```json
{
  "id": 5,
  "host": "api.quillmate.example",
  "is_primary": false,
  "probe": false
}
```

### `PATCH /api/hosts/{id}`

Body: `is_primary` and/or `probe`. `is_primary: true` moves the primary flag to this host; `false` on the primary
host is a `409` (make another one primary instead). Not in the original spec: added so Settings can edit hosts.

```text
PATCH /api/hosts/5
```

```json
{
  "probe": true
}
```

Response `200`:

```json
{
  "id": 5,
  "host": "api.quillmate.example",
  "is_primary": false,
  "probe": true
}
```

### `DELETE /api/hosts/{id}`

Removes the host (its stored daily numbers stay). If it was primary, another host is promoted.

```text
DELETE /api/hosts/5
```

Response `200`:

```json
{
  "deleted": "api.quillmate.example"
}
```

### `GET /api/projects/{slug}/metrics?days=90`

Daily series for the last `days` days ending today (1-730, default 90). Every list lines up with `dates`; `null`
means no number that day. Counts that build up during a day (`visitors`, `views`, `errors`, `callers`, `calls`)
stop at `as_of`, the last complete day: a later day is `null` even when a collector has already written part of
it. A host's visitors and views come from one source at a time (see "What the numbers mean").

- `series` always has `visitors` and `views`. Any other metric appears only when it has a point in the window:
  host metrics `errors`, `callers`, `calls` (summed over hosts), `uptime_pct`, `response_ms` (averaged over hosts),
  and project metrics such as `stars`, `forks`, `open_issues`, `commits`, `revenue_gbp` or anything typed in.
- `sources` says where each metric's latest point came from (`edge`, `posthog`, `probe`, `github`, `pulse`, `mac`, `manual`).
- `hosts` has the same series per host.

```text
GET /api/projects/pailpal/metrics?days=5
```

Response `200`:

```json
{
  "project": "pailpal",
  "days": 5,
  "dates": ["2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20"],
  "as_of": "2026-11-19",
  "series": {
    "visitors": [631, 626, 654, 649, null],
    "views": [1610, 1631, 1652, 1673, null],
    "response_ms": [184, 183, 182, 181, null],
    "uptime_pct": [98.6, 100, 100, 100, null],
    "revenue_gbp": [null, 9.12, 7.9, 8.64, null]
  },
  "sources": {
    "response_ms": "probe",
    "uptime_pct": "probe",
    "views": "posthog",
    "visitors": "posthog",
    "revenue_gbp": "pulse"
  },
  "hosts": {
    "pailpal.example": {
      "response_ms": [184, 183, 182, 181, null],
      "uptime_pct": [98.6, 100, 100, 100, null],
      "views": [1610, 1631, 1652, 1673, null],
      "visitors": [631, 626, 654, 649, null]
    }
  }
}
```

### `POST /api/projects/{slug}/metrics`

A hand-typed point (stored with source `manual`). Posting the same metric and day again replaces the value.

| Field | Type | Notes |
|---|---|---|
| `metric` | string | Required. Lowercase letters, digits, underscores (e.g. `subscribers`, `mrr_gbp`, `revenue_gbp`). The per-host names (`visitors`, `views`, `errors`, `callers`, `calls`, `uptime_pct`, `response_ms`) are refused. |
| `value` | number | Each measurement must be finite and between -1,000,000,000,000 and 1,000,000,000,000. Totals can exceed this range. |
| `day` | day | Default: today |

```text
POST /api/projects/pailpal/metrics
```

```json
{
  "metric": "subscribers",
  "value": 1840,
  "day": "2026-11-20"
}
```

Response `201`:

```json
{
  "project": "pailpal",
  "day": "2026-11-20",
  "metric": "subscribers",
  "value": 1840,
  "source": "manual"
}
```

## Planning: goals, tasks, notes, experiments, costs

Five resources with the same four routes. `{res}` is one of `goals`, `tasks`, `notes`, `experiments`, `costs`.

| Route | Does | Answers |
|---|---|---|
| `GET /api/{res}` | Every row; `?project={slug}` for one project | `200 {"items": [...]}` |
| `POST /api/{res}` | Create | `201` the row |
| `PATCH /api/{res}/{id}` | Change the fields sent | `200` the row |
| `DELETE /api/{res}/{id}` | Delete, operator only | `200 {"deleted": id}`; `403` for Gaffer |

In a body, `project` is a slug, or `null` / left out for a portfolio-wide row (experiments must have a project).
Every row comes back with `project_id`, `project` (slug or `null`) and `project_name`. `PATCH` may move a row to
another project by sending `project`.

### Goals

| Field | Type | Notes |
|---|---|---|
| `title` | string | Required |
| `metric` | string | Free text. Progress is worked out when it names a number we hold (below). |
| `baseline`, `target` | number or null |  |
| `due` | day or null |  |
| `status` | string | `open` (default) `hit` `missed` `dropped`. Leaving `open` stamps `closed_at`; going back clears it. |

Read-only: `current` (the metric's value now, or `null`) and `progress` (0..1 from `baseline` (default 0) to
`target`, or `null`). `metric` resolves when it is one of `visitors_7d` / `weekly_visitors`, `visitors_30d` /
`monthly_visitors` / `visitors`, `views_7d` / `weekly_views`, `views_30d` / `monthly_views` / `views`,
`revenue_30d` / `monthly_revenue` / `revenue`, `uptime` / `uptime_7d`, or the name of any project metric
(`stars`, `subscribers`, ...): the latest value. Case and punctuation are ignored (`Monthly visitors` works).
`north_star` on a project resolves the same way.

```text
POST /api/goals
```

```json
{
  "project": "chat-ledger",
  "title": "200 stars",
  "metric": "stars",
  "baseline": 100,
  "target": 200,
  "due": "2027-03-31"
}
```

Response `201`:

```json
{
  "id": 2,
  "project_id": 3,
  "title": "200 stars",
  "metric": "stars",
  "baseline": 100.0,
  "target": 200.0,
  "due": "2027-03-31",
  "status": "open",
  "created_at": "2026-11-20T09:51:39Z",
  "closed_at": null,
  "project": "chat-ledger",
  "project_name": "chat-ledger",
  "current": 120,
  "progress": 0.2
}
```

#### `POST /api/goals/{id}/value`

Type in the current value of a goal whose metric no collector measures (subscribers, paying customers). Body:
`value` (a number) and optionally `day` (today when left out). It is stored as a manual metric of the goal's
project under the goal's metric name in lower case with underscores (`Paying customers` -> `paying_customers`),
so the goal shows progress and the project gets a chart. `201` with the goal. `422` when the goal has no project,
names no metric, or names a number that is worked out (`visitors_30d`, `revenue_30d`, `uptime` ...). Each goal in
a listing has `recordable`: whether this call will be accepted.

```text
POST /api/goals/2/value
```

```json
{
  "value": 3
}
```

Response `201`:

```json
{
  "id": 2,
  "project_id": 1,
  "title": "First ten customers",
  "metric": "Paying customers",
  "baseline": null,
  "target": 10.0,
  "due": null,
  "status": "open",
  "created_at": "2026-11-20T11:45:24Z",
  "closed_at": null,
  "project": "pailpal",
  "project_name": "PailPal",
  "current": 3,
  "progress": 0.3,
  "recordable": true
}
```

### Tasks

| Field | Type | Notes |
|---|---|---|
| `title` | string | Required |
| `detail` | string | Markdown |
| `lane` | string | `now` `next` (default) `later` `done`. Moving to `done` stamps `done_at`; moving out clears it. |
| `kind` | string | `build` (default) `growth` `ops` `fix` |
| `owner` | string | `owner` (default) or `agent` |
| `priority` | integer | 1-5, default 3 |
| `position` | number | Order inside the lane, ascending. Left out: the end of the lane (also when a `PATCH` changes the lane without a position). |
| `due` | day or null |  |

`GET /api/tasks` is ordered by lane (`now`, `next`, `later`, `done`), then `position`.

Every task in a response carries `open_in_claude`: `{"url", "plain_url", "cwd", "prompt", "live"}` for a task the owner owns
in `now` or `next` (the console's "Open in Claude Code" button), `null` for the rest. See Claude Code sessions.

```text
POST /api/tasks
```

```json
{
  "project": "hey-quillmate",
  "title": "Add the opening explorer",
  "kind": "build",
  "lane": "now",
  "due": "2026-11-30"
}
```

Response `201`:

```json
{
  "id": 2,
  "project_id": 5,
  "title": "Add the opening explorer",
  "detail": "",
  "lane": "now",
  "kind": "build",
  "owner": "owner",
  "priority": 3,
  "position": 1.0,
  "due": "2026-11-30",
  "created_at": "2026-11-20T09:51:39Z",
  "done_at": null,
  "project": "hey-quillmate",
  "project_name": "Hey Quillmate"
}
```

```text
PATCH /api/tasks/2
```

```json
{
  "lane": "done"
}
```

Response `200`:

```json
{
  "id": 2,
  "project_id": 5,
  "title": "Add the opening explorer",
  "detail": "",
  "lane": "done",
  "kind": "build",
  "owner": "owner",
  "priority": 3,
  "position": 1.0,
  "due": "2026-11-30",
  "created_at": "2026-11-20T09:51:39Z",
  "done_at": "2026-11-20T09:51:39Z",
  "project": "hey-quillmate",
  "project_name": "Hey Quillmate"
}
```

### Notes

| Field | Type | Notes |
|---|---|---|
| `kind` | string | `note` (default) `decision` `review` |
| `title` | string | A note needs a title or a body |
| `body` | string | Markdown. Escape before rendering. |
| `author` | string | `owner` (default) or `agent` |

Newest first.

```text
POST /api/notes
```

```json
{
  "project": "hey-quillmate",
  "kind": "decision",
  "title": "No accounts",
  "body": "Progress stays in **localStorage**; no sign-up."
}
```

Response `201`:

```json
{
  "id": 1,
  "project_id": 5,
  "kind": "decision",
  "title": "No accounts",
  "body": "Progress stays in **localStorage**; no sign-up.",
  "author": "owner",
  "created_at": "2026-11-20T09:51:39Z",
  "project": "hey-quillmate",
  "project_name": "Hey Quillmate"
}
```

### Experiments (and the idea backlog)

| Field | Type | Notes |
|---|---|---|
| `project` | slug | Required |
| `title` | string | Required |
| `hypothesis`, `change`, `learnings` | string | Markdown |
| `channel` | string | `""` `seo` `ads` `launch` `content` `product` `pricing` `partnerships` `email` |
| `metric` | string |  |
| `baseline`, `target`, `result` | number or null |  |
| `status` | string | `idea` (default) `running` `done` `dropped`. `running` stamps `started`; `done` / `dropped` stamp `ended` (when not given). |
| `verdict` | string | `""` `win` `loss` `inconclusive` |
| `impact`, `confidence`, `ease` | integer | 1-10, default 5 |
| `author` | string | `owner` (default) or `agent` |
| `started`, `ended` | day or null |  |
| `min_count` | integer or null | The fewest events worth reading (an owner's test needs it to start) |
| `read_on` | day or null | The day it may be read with `POST /api/experiments/{id}/read`. While it runs it can only move later |
| `pages` | list of strings | The page group the test changes (`["/council/*"]`); default `[]` |

Read-only: `score` = impact x confidence x ease; `stopped_for_harm` (boolean) says it was read early because it
did harm. Newest first.

The start and read rules hold by every route (`/start`, a `PATCH` to `running`, a `POST` with `status:
running`): an experiment starts only from `idea`, with a `metric`, a `min_count` and a `read_on` after today
(`422` otherwise, `409` from any other status); one runs at a time per project (`409` naming the one already
running); once started it never goes back to `idea` (`409`: add it again as a new idea). An experiment with a
`read_on` day cannot be given a verdict or moved to `done` by `PATCH` before that day: read it with
`POST /api/experiments/{id}/read` (see Owners). One that was already running before these rules (no `read_on`)
can still be closed at any time.

```text
POST /api/experiments
```

```json
{
  "project": "hey-quillmate",
  "title": "Daily puzzle email",
  "hypothesis": "A daily nudge brings people back",
  "change": "Email capture on the result screen",
  "channel": "email",
  "metric": "weekly_visitors",
  "impact": 7,
  "confidence": 5,
  "ease": 6
}
```

Response `201`:

```json
{
  "id": 3,
  "project_id": 5,
  "title": "Daily puzzle email",
  "hypothesis": "A daily nudge brings people back",
  "change": "Email capture on the result screen",
  "channel": "email",
  "metric": "weekly_visitors",
  "baseline": null,
  "target": null,
  "result": null,
  "status": "idea",
  "verdict": "",
  "impact": 7,
  "confidence": 5,
  "ease": 6,
  "learnings": "",
  "author": "owner",
  "started": null,
  "ended": null,
  "created_at": "2026-11-20T09:51:39Z",
  "project": "hey-quillmate",
  "project_name": "Hey Quillmate",
  "score": 210
}
```

```text
PATCH /api/experiments/3
```

```json
{
  "status": "running",
  "baseline": 120,
  "target": 200
}
```

Response `200`:

```json
{
  "id": 3,
  "project_id": 5,
  "title": "Daily puzzle email",
  "hypothesis": "A daily nudge brings people back",
  "change": "Email capture on the result screen",
  "channel": "email",
  "metric": "weekly_visitors",
  "baseline": 120.0,
  "target": 200.0,
  "result": null,
  "status": "running",
  "verdict": "",
  "impact": 7,
  "confidence": 5,
  "ease": 6,
  "learnings": "",
  "author": "owner",
  "started": "2026-11-20",
  "ended": null,
  "created_at": "2026-11-20T09:51:39Z",
  "project": "hey-quillmate",
  "project_name": "Hey Quillmate",
  "score": 210
}
```

### Costs

| Field | Type | Notes |
|---|---|---|
| `item` | string | Required |
| `amount_gbp` | number | >= 0, default 0 |
| `period` | string | `month` (default) `year` `once` |
| `renews_on` | day or null | Within 30 days it shows in `attention` |
| `note` | string |  |

Read-only: `monthly_gbp` (yearly / 12, one-off 0). Ordered by `item`.

```text
POST /api/costs
```

```json
{
  "project": "hey-quillmate",
  "item": "quillmate.example domain",
  "amount_gbp": 14.4,
  "period": "year",
  "renews_on": "2026-12-02"
}
```

Response `201`:

```json
{
  "id": 2,
  "project_id": 5,
  "item": "quillmate.example domain",
  "amount_gbp": 14.4,
  "period": "year",
  "renews_on": "2026-12-02",
  "note": "",
  "project": "hey-quillmate",
  "project_name": "Hey Quillmate",
  "monthly_gbp": 1.2
}
```

### List and delete

```text
GET /api/costs?project=hey-quillmate
```

Response `200`:

```json
{
  "items": [
    {
      "id": 2,
      "project_id": 5,
      "item": "quillmate.example domain",
      "amount_gbp": 14.4,
      "period": "year",
      "renews_on": "2026-12-02",
      "note": "",
      "project": "hey-quillmate",
      "project_name": "Hey Quillmate",
      "monthly_gbp": 1.2
    }
  ]
}
```

```text
DELETE /api/notes/2
```

Response `200`:

```json
{
  "deleted": 2
}
```

`null` in a `PATCH` is accepted for: goals `project`, `baseline`, `target`, `due`; tasks `project`, `due`; notes
`project`; experiments `baseline`, `target`, `result`, `started`, `ended`; costs `project`, `renews_on`.

## Patterns (the shared-patterns grid)

### `GET /api/patterns`

The catalogue, one row per non-retired project with a cell for every pattern, and the column totals.

```text
GET /api/patterns
```

Response `200`:

```json
{
  "groups": ["Basics", "Search", "Money", "Launch", "Audience"],
  "patterns": [
    {
      "key": "analytics",
      "label": "Analytics",
      "group": "Basics",
      "auto": true,
      "applies_to": ["product", "site", "game"],
      "why": "Know who visits",
      "how": "Add the shared loader"
    },
    {
      "key": "readme_quality",
      "label": "README",
      "group": "Basics",
      "auto": false,
      "applies_to": ["oss"],
      "why": "First impression",
      "how": "Screenshot, install, usage"
    }
  ],
  "projects": [
    {
      "slug": "pailpal",
      "name": "PailPal",
      "kind": "product",
      "status": "live",
      "priority": 1,
      "cells": {
        "analytics": {
          "state": "yes",
          "auto_state": "yes",
          "manual_state": "",
          "evidence": "labs.example/a.js",
          "note": "",
          "checked_at": "2026-11-20T09:51:39Z",
          "updated_at": null
        },
        "readme_quality": {
          "state": "na",
          "auto_state": "unknown",
          "manual_state": "",
          "evidence": "",
          "note": "",
          "checked_at": null,
          "updated_at": null
        },
        "https": {
          "state": "unknown",
          "auto_state": "unknown",
          "manual_state": "",
          "evidence": "",
          "note": "",
          "checked_at": null,
          "updated_at": null
        }
      }
    }
  ],
  "totals": {
    "analytics": {
      "yes": 1,
      "no": 1,
      "doing": 0,
      "unknown": 1,
      "na": 2,
      "applicable": 3
    },
    "readme_quality": {
      "yes": 0,
      "no": 0,
      "doing": 0,
      "unknown": 1,
      "na": 4,
      "applicable": 1
    },
    "https": {
      "yes": 0,
      "no": 0,
      "doing": 0,
      "unknown": 3,
      "na": 2,
      "applicable": 3
    }
  }
}
```

Shortened here: `patterns` shows the first 2 of 27; `projects` shows the first 1 of 5; `projects.*.cells` shows 3 of 27 keys; `totals` shows 3 of 27 keys.

- `patterns` is ordered by `groups`, then as in `seed/playbooks.json`. The keys the spec names are always present
  (built in), so the grid works without that file. Entries may carry extra fields from the file.
- A cell's `state` is the one to show: `yes`, `no`, `doing`, `na` or `unknown`. It is `manual_state` when set,
  else `na` when the pattern does not apply to the project's kind, else `auto_state` (what the audit saw).
- `totals[key]` counts cells by state; `applicable` is everything but `na` ("`yes` of `applicable` have a sitemap").

### `PATCH /api/projects/{slug}/patterns/{key}`

| Field | Type | Notes |
|---|---|---|
| `manual_state` | string | `yes` `no` `na` `doing`, or `""` to hand the cell back to the audit |
| `note` | string | Markdown |
| `evidence` | string | What was seen, or a URL |

Returns the cell. `404` for a key that is not in the catalogue.

```text
PATCH /api/projects/pailpal/patterns/launch_post
```

```json
{
  "manual_state": "doing",
  "note": "Show HN draft is in the approval queue"
}
```

Response `200`:

```json
{
  "project": "pailpal",
  "key": "launch_post",
  "label": "Launch post",
  "group": "Launch",
  "state": "doing",
  "auto_state": "unknown",
  "manual_state": "doing",
  "evidence": "",
  "note": "Show HN draft is in the approval queue",
  "checked_at": null,
  "updated_at": "2026-11-20T09:51:39Z"
}
```

## Inbox

Things the collectors and the Mac sync found that no project owns yet.

| `kind` | `key` | `detail` (as written by the finder) |
|---|---|---|
| `host` | host name | `source`, `last_day`, `days_seen`, `visitors_7d`, `views_7d`, `calls_7d` |
| `repo` | `owner/name` | `description`, `url`, `homepage`, `language`, `stars`, `forks`, `pushed_at`, `archived`, `topics` |
| `loom_app` | app name | `access`, `status`, `runtime`, `public_url`, `hosts`, `description`, `tags`, `updated_at` |
| `local_repo` | path on the Mac | the repo object sent to `POST /api/ingest/mac` |
| `hlsite` | URL | the site object sent to `POST /api/ingest/mac` |
| `railway` | Railway project name | `project`, `services` |

### `GET /api/inbox?state=new`

`state`: `new` (default), `assigned`, `ignored` or `all`. Optional `kind=`. `counts` is always the whole inbox.

```text
GET /api/inbox
```

Response `200`:

```json
{
  "items": [
    {
      "id": 2,
      "kind": "host",
      "key": "snake.labs.example",
      "label": "snake.labs.example",
      "detail": {
        "source": "edge",
        "last_day": "2026-11-19",
        "days_seen": 6,
        "visitors_7d": 41,
        "views_7d": 97,
        "calls_7d": 0
      },
      "state": "new",
      "project_id": null,
      "first_seen": "2026-11-20T09:51:39Z",
      "last_seen": "2026-11-20T09:51:39Z",
      "project": null,
      "project_name": null
    },
    {
      "id": 4,
      "kind": "loom_app",
      "key": "chess-clock",
      "label": "chess-clock",
      "detail": {
        "access": "public",
        "status": "running",
        "runtime": "docker",
        "public_url": "https://clock.labs.example",
        "hosts": ["clock.labs.example"],
        "description": "A two-player chess clock",
        "tags": [],
        "updated_at": ""
      },
      "state": "new",
      "project_id": null,
      "first_seen": "2026-11-20T09:51:39Z",
      "last_seen": "2026-11-20T09:51:39Z",
      "project": null,
      "project_name": null
    },
    {
      "id": 3,
      "kind": "repo",
      "key": "example-user/tokentally",
      "label": "tokentally",
      "detail": {
        "description": "See how much of each AI subscription is left",
        "url": "https://github.com/example-user/tokentally",
        "homepage": "",
        "language": "JavaScript",
        "stars": 14,
        "forks": 1,
        "pushed_at": "2026-11-17T10:00:00Z",
        "archived": false,
        "topics": ["cli"]
      },
      "state": "new",
      "project_id": null,
      "first_seen": "2026-11-20T09:51:39Z",
      "last_seen": "2026-11-20T09:51:39Z",
      "project": null,
      "project_name": null
    }
  ],
  "counts": {
    "new": 3,
    "assigned": 0,
    "ignored": 1
  }
}
```

### `POST /api/inbox/{id}/assign`

Body: either `{"project": slug}` or `{"create": {...}}` (a `POST /api/projects` body; every field is optional
here because name, URL, kind, repo, hosting and tagline default from the item). What filing does:

| Item kind | Effect on the project |
|---|---|
| `host` | Added to its hosts (`409` if another project has it) |
| `repo` | `repo` is set to the item's key |
| `local_repo` | `local_path` is set; `repo` filled from the remote when empty |
| `loom_app` | `url` and `hosting` (`self-hosted`) filled when empty; its hosts added when free |
| `hlsite` | `url` filled when empty; the host added only for a site at the root of a host |
| `railway` | `hosting` filled with `railway` when empty |

Filing an item that is already filed under another project **moves** it: a host is taken off the old project
and added to the new one, a repo is cleared on the old project (with the stars, forks and issue counts the
collectors stored for it), a local path likewise. A host that another project has for any other reason is still
a `409`.

Returns the item and the project.

```text
POST /api/inbox/2/assign
```

```json
{
  "project": "minigame"
}
```

Response `200`:

```json
{
  "item": {
    "id": 2,
    "kind": "host",
    "key": "snake.labs.example",
    "label": "snake.labs.example",
    "detail": {
      "source": "edge",
      "last_day": "2026-11-19",
      "days_seen": 6,
      "visitors_7d": 41,
      "views_7d": 97,
      "calls_7d": 0
    },
    "state": "assigned",
    "project_id": 2,
    "first_seen": "2026-11-20T09:51:39Z",
    "last_seen": "2026-11-20T09:51:39Z",
    "project": "minigame",
    "project_name": "Mini Game"
  },
  "project": {
    "id": 2,
    "slug": "minigame",
    "name": "Mini Game",
    "kind": "game",
    "status": "live",
    "tagline": "",
    "description": "",
    "url": "",
    "repo": "",
    "local_path": "",
    "hosting": "",
    "revenue_model": "",
    "north_star": "",
    "north_star_target": null,
    "priority": 3,
    "agent_mode": "auto",
    "tags": [],
    "launched_on": null,
    "created_at": "2026-11-20T09:51:35Z",
    "updated_at": "2026-11-20T09:51:39Z",
    "hosts": ["minigame.example.com", "snake.labs.example"],
    "primary_host": "minigame.example.com"
  }
}
```

```text
POST /api/inbox/3/assign
```

```json
{
  "create": {
    "priority": 4
  }
}
```

Response `200`:

```json
{
  "item": {
    "id": 3,
    "kind": "repo",
    "key": "example-user/tokentally",
    "label": "tokentally",
    "detail": {
      "description": "See how much of each AI subscription is left",
      "url": "https://github.com/example-user/tokentally",
      "homepage": "",
      "language": "JavaScript",
      "stars": 14,
      "forks": 1,
      "pushed_at": "2026-11-17T10:00:00Z",
      "archived": false,
      "topics": ["cli"]
    },
    "state": "assigned",
    "project_id": 6,
    "first_seen": "2026-11-20T09:51:39Z",
    "last_seen": "2026-11-20T09:51:39Z",
    "project": "tokentally",
    "project_name": "tokentally"
  },
  "project": {
    "id": 6,
    "slug": "tokentally",
    "name": "tokentally",
    "kind": "oss",
    "status": "live",
    "tagline": "See how much of each AI subscription is left",
    "description": "",
    "url": "https://github.com/example-user/tokentally",
    "repo": "example-user/tokentally",
    "local_path": "",
    "hosting": "github",
    "revenue_model": "",
    "north_star": "",
    "north_star_target": null,
    "priority": 4,
    "agent_mode": "auto",
    "tags": [],
    "launched_on": null,
    "created_at": "2026-11-20T09:51:39Z",
    "updated_at": "2026-11-20T09:51:39Z",
    "hosts": [],
    "primary_host": null
  }
}
```

### `POST /api/inbox/{id}/ignore`

No body. The item stays ignored however often it is found again. (For a bulk ignore, call it once per item.)

```text
POST /api/inbox/4/ignore
```

Response `200`:

```json
{
  "item": {
    "id": 4,
    "kind": "loom_app",
    "key": "chess-clock",
    "label": "chess-clock",
    "detail": {
      "access": "public",
      "status": "running",
      "runtime": "docker",
      "public_url": "https://clock.labs.example",
      "hosts": ["clock.labs.example"],
      "description": "A two-player chess clock",
      "tags": [],
      "updated_at": ""
    },
    "state": "ignored",
    "project_id": null,
    "first_seen": "2026-11-20T09:51:39Z",
    "last_seen": "2026-11-20T09:51:39Z",
    "project": null,
    "project_name": null
  }
}
```

## Growth

### `GET /api/growth`

```text
GET /api/growth
```

Response `200`:

```json
{
  "today": "2026-11-20",
  "as_of": "2026-11-19",
  "ideas": [
    {
      "id": 4,
      "project_id": 2,
      "title": "Share your score",
      "hypothesis": "",
      "change": "",
      "channel": "product",
      "metric": "",
      "baseline": null,
      "target": null,
      "result": null,
      "status": "idea",
      "verdict": "",
      "impact": 8,
      "confidence": 7,
      "ease": 8,
      "learnings": "",
      "author": "owner",
      "started": null,
      "ended": null,
      "created_at": "2026-11-20T09:51:39Z",
      "project": "minigame",
      "project_name": "Mini Game",
      "project_priority": 3,
      "project_status": "live",
      "score": 448
    },
    {
      "id": 1,
      "project_id": 1,
      "title": "Council landing pages",
      "hypothesis": "Long-tail search",
      "change": "One page per council",
      "channel": "seo",
      "metric": "visitors_30d",
      "baseline": null,
      "target": null,
      "result": null,
      "status": "idea",
      "verdict": "",
      "impact": 8,
      "confidence": 6,
      "ease": 5,
      "learnings": "",
      "author": "owner",
      "started": null,
      "ended": null,
      "created_at": "2026-11-20T09:51:35Z",
      "project": "pailpal",
      "project_name": "PailPal",
      "project_priority": 1,
      "project_status": "live",
      "score": 240
    }
  ],
  "running": [
    {
      "id": 3,
      "project_id": 5,
      "title": "Daily puzzle email",
      "hypothesis": "A daily nudge brings people back",
      "change": "Email capture on the result screen",
      "channel": "email",
      "metric": "weekly_visitors",
      "baseline": 120.0,
      "target": 200.0,
      "result": null,
      "status": "running",
      "verdict": "",
      "impact": 7,
      "confidence": 5,
      "ease": 6,
      "learnings": "",
      "author": "owner",
      "started": "2026-11-20",
      "ended": null,
      "created_at": "2026-11-20T09:51:39Z",
      "project": "hey-quillmate",
      "project_name": "Hey Quillmate",
      "project_priority": 2,
      "project_status": "building",
      "score": 210
    }
  ],
  "momentum": [
    {
      "project": "pailpal",
      "name": "PailPal",
      "visitors_7d": 4417,
      "visitors_prev_7d": 4134,
      "change": 283,
      "change_pct": 6.8,
      "direction": "flat"
    },
    {
      "project": "minigame",
      "name": "Mini Game",
      "visitors_7d": 84,
      "visitors_prev_7d": 217,
      "change": -133,
      "change_pct": -61.3,
      "direction": "down"
    }
  ],
  "blind_spots": {
    "no_analytics": [
      {
        "project": "minigame",
        "name": "Mini Game",
        "why": "Counted from server logs only: no analytics on the page"
      }
    ],
    "traffic_no_revenue_model": [
      {
        "project": "minigame",
        "name": "Mini Game",
        "why": "301 visitors in 30 days and no revenue model"
      }
    ],
    "no_goal": [
      {
        "project": "minigame",
        "name": "Mini Game",
        "why": "No open goal"
      },
      {
        "project": "tokentally",
        "name": "tokentally",
        "why": "No open goal"
      }
    ],
    "no_north_star": [
      {
        "project": "chat-ledger",
        "name": "chat-ledger",
        "why": "No north star metric"
      },
      {
        "project": "minigame",
        "name": "Mini Game",
        "why": "No north star metric"
      }
    ]
  },
  "pattern_gaps": [
    {
      "key": "adsense",
      "label": "AdSense",
      "group": "Money",
      "auto": true,
      "why": "",
      "how": "",
      "applicable": 3,
      "have": 0,
      "doing": 0,
      "no": 0,
      "unknown": 3,
      "missing": 3,
      "projects": ["pailpal", "hey-quillmate", "minigame"]
    },
    {
      "key": "affiliate",
      "label": "Affiliate links",
      "group": "Money",
      "auto": false,
      "why": "",
      "how": "",
      "applicable": 3,
      "have": 0,
      "doing": 0,
      "no": 0,
      "unknown": 3,
      "missing": 3,
      "projects": ["pailpal", "hey-quillmate", "minigame"]
    }
  ]
}
```

Shortened here: `ideas` shows the first 2 of 3; `blind_spots.*` shows the first 2 of 3; `pattern_gaps` shows the first 2 of 27.

- `ideas`: experiments with status `idea` on non-retired projects, best `score` first. Full experiment rows plus
  `project`, `project_name`, `project_priority`, `project_status`.
- `running`: experiments with status `running`, same shape.
- `momentum`: one entry per project with any traffic in the two weeks, biggest absolute change first. `direction`
  is `up` (>= +10%), `down` (<= -10%), `flat`, `new` (no previous week), or `partial` (there are numbers for both
  weeks but they cannot be compared: `days` gives how many of each week's 7 days were reported).
- `blind_spots`: live projects only. `no_analytics` (no numbers in 30 days, or the audit found no analytics tag and
  the numbers do not come from PostHog; a project whose Analytics pattern is `na` is left out),
  `traffic_no_revenue_model` (100+ visitors in 30 days and `revenue_model` is `""` or `none`), `no_goal`, `no_north_star`.
- `pattern_gaps`: per pattern, the live and building projects that lack it (`no` or `unknown`). Patterns checked
  and found missing (`no`) come first, most-missed first; a pattern nobody has checked yet only breaks ties.
  Patterns nobody misses are left out.

## Weekly review

### `GET /api/review/weekly`

The last 7 days (ending today) per non-retired project, and what was done in them.

```text
GET /api/review/weekly
```

Response `200`:

```json
{
  "week": {
    "from": "2026-11-14",
    "to": "2026-11-20",
    "traffic_as_of": "2026-11-19",
    "revenue_to": "2026-11-19"
  },
  "totals": {
    "visitors_7d": 4501,
    "visitors_prev_7d": 4351,
    "visitors_change_pct": 3.4,
    "visitors_compared": {
      "projects": 2,
      "week": 4501,
      "previous_week": 4351
    },
    "revenue_7d": 25.66,
    "tasks_done": 1,
    "experiments_ended": 0,
    "actions_done": 1
  },
  "projects": [
    {
      "project": "pailpal",
      "name": "PailPal",
      "status": "live",
      "kind": "product",
      "visitors_7d": 4417,
      "visitors_prev_7d": 4134,
      "visitors_change_pct": 6.8,
      "views_7d": 11270,
      "revenue_7d": 25.66,
      "stars": null,
      "stars_change": null,
      "commits_7d": null,
      "uptime_7d": 99.31,
      "health": {
        "score": 85,
        "grade": "good"
      },
      "tasks_done": 0,
      "experiments_ended": 0,
      "actions_done": 1
    }
  ],
  "done": {
    "tasks": [
      {
        "id": 2,
        "title": "Add the opening explorer",
        "kind": "build",
        "owner": "owner",
        "done_at": "2026-11-20T09:51:39Z",
        "project": "hey-quillmate",
        "project_name": "Hey Quillmate"
      }
    ],
    "experiments": [],
    "actions": [
      {
        "id": 1,
        "title": "Submitted the sitemap to Bing",
        "kind": "submit",
        "result": "Accepted: 212 URLs",
        "evidence_url": "https://www.bing.com/webmasters",
        "author": "agent",
        "done_at": "2026-11-20T09:51:39Z",
        "project": "pailpal",
        "project_name": "PailPal"
      }
    ]
  },
  "previous_reviews": []
}
```

Shortened here: `projects` shows the first 1 of 6.

`commits_7d` is the Mac's trailing 7-day commit count (or `null`). `stars_change` compares with the count 7 days ago.

### `POST /api/review/weekly`

Body: `text` (the owner's words, Markdown, may be empty) and optionally `title`. Saves a portfolio-wide note of kind
`review` whose body is the text followed by that week's numbers. `201` with the note; it then appears in
`previous_reviews` and in `GET /api/notes`.

```text
POST /api/review/weekly
```

```json
{
  "text": "PailPal keeps climbing. **Next week:** the digest email."
}
```

Response `201`:

```json
{
  "id": 2,
  "project_id": null,
  "kind": "review",
  "title": "Weekly review, 2026-11-14 to 2026-11-20",
  "body": "PailPal keeps climbing. **Next week:** the digest email.\n\n---\n\n**Week 2026-11-14 to 2026-11-20**\n\n- Visitors: 4,501 (week before: 4,351, +3.4%)\n- Revenue: £25.66\n- Done: 1 tasks, 0 experiments ended, 1 agent actions\n\n| Project | Visitors | Change | Revenue | Tasks done | Agent actions |\n|---|---:|---:|---:|---:|---:|\n| PailPal | 4,417 | +6.8% | £25.66 | 0 | 1 |\n| Hey Quillmate | 0 |  | £0.00 | 1 | 0 |\n| Mini Game | 84 | -61.3% | £0.00 | 0 | 0 |",
  "author": "owner",
  "created_at": "2026-11-20T09:51:39Z"
}
```

## Agent

### `GET /api/agent/brief`

What the agent needs to decide what to do next, in a size it can read (about 65 kB with 160 projects; the first
version was 790 kB). It comes in three forms with the same top-level keys:

| Request | `projects` | `patterns` | `rules.rule_book` |
|---|---|---|---|
| `GET /api/agent/brief` (compact) | The first `limit` (default 10, at most 50) projects in working order (priority, then lowest health score) among those that are live or building with the agent not off, as **working rows** | Key, label, group and auto only | `"GET /api/agent/rules"` (every run reads that first) |
| `GET /api/agent/brief?project=slug` | That one project **in full**, whatever its status | The why and how of the patterns that apply to it | `"GET /api/agent/rules"` |
| `GET /api/agent/brief?full=true` | Every non-retired project in full (about 0.75 MB) | The whole catalogue | The whole of docs/GROWTH.md |

Query: `project` (a slug; 404 when unknown), `status`, `kind`, `priority` (1-5: at most this number), `limit`
(1-50), `full`. `status`, `kind` and `priority` narrow `projects`, `others` and `skipped` alike.

- `others`: one line (`slug`, `kind`, `status`, `priority`, `health` score, `gaps`, `tasks`, `ideas`, and
  `visitors_7d` when there is one) for every other project the agent may work on.
- `skipped`: `{"paused": [slugs], "agent_off": [slugs]}`, which the rule book says to leave alone.
- `attention`: in the compact form, every high and medium item, and the low ones only for the projects shown
  (`scope.attention_left_out` counts the rest). In the one-project form, that project's items.
- A working row has the project's numbers, `health`, `gaps_missing` (pattern keys checked and found missing),
  `gaps_not_checked`, `goals`, `tasks` (no `detail`), `running` experiments, `top_ideas` (the 3 best by score,
  titles only), `ideas` (how many), `last_action` and `more` (the URL of its one-project brief).
- A project in full is as shown in the second example below.
- `approval_queue` and `approved_to_do` cover every project, or just the one asked for.

```text
GET /api/agent/brief
```

Response `200` (lists cut short):

```json
{
  "generated_at": "2026-11-20T11:44:27Z",
  "today": "2026-11-20",
  "as_of": "2026-11-19",
  "scope": {
    "form": "compact",
    "project": null,
    "status": null,
    "kind": null,
    "priority": null,
    "limit": 10,
    "projects": 3,
    "others": 1,
    "skipped": {
      "paused": 0,
      "agent_off": 0
    },
    "attention_left_out": 0,
    "one_project": "/api/agent/brief?project={slug}",
    "note": "`projects` are the ones to work on, in working order. `others` is one line for each other project you may work on; `skipped` names the paused and switched-off ones. Ask for one project to get its ideas in full, each pattern's why and how, and its playbook."
  },
  "rules": {
    "mode": "full auto",
    "...": "the short lists, as GET /api/agent/rules",
    "rule_book": "# Growth agent: operating rules ... (docs/GROWTH.md, whole)"
  },
  "attention": [
    {
      "kind": "approval_waiting",
      "severity": "medium",
      "project": "pailpal",
      "project_name": "PailPal",
      "title": "Waiting for approval: Post to Show HN",
      "detail": "Proposed 2026-11-20T11:44:27Z",
      "ref": {
        "type": "action",
        "id": 1
      }
    }
  ],
  "projects": [
    {
      "slug": "pailpal",
      "name": "PailPal",
      "kind": "product",
      "status": "live",
      "priority": 1,
      "agent_mode": "auto",
      "tagline": "Bin day reminders",
      "url": "https://pailpal.example",
      "repo": "example-user/pailpal",
      "hosting": "railway",
      "revenue_model": "ads",
      "north_star": "visitors_30d",
      "north_star_target": 20000.0,
      "north_star_current": 1260,
      "primary_host": "pailpal.example",
      "hosts_down": [],
      "measured": true,
      "visitors_source": "posthog",
      "traffic_days": {
        "week": 7,
        "previous_week": 7,
        "comparable": true
      },
      "visitors_7d": 700,
      "visitors_prev_7d": 560,
      "visitors_change_pct": 25.0,
      "visitors_30d": 1260,
      "revenue_30d": null,
      "stars": null,
      "uptime_7d": null,
      "cert_days": null,
      "last_push": null,
      "days_since_push": null,
      "hosts": [
        "pailpal.example",
        "pailpal.app"
      ],
      "health": {
        "score": 100,
        "grade": "good",
        "reasons": [
          "Nothing needs attention"
        ]
      },
      "gaps_missing": [],
      "gaps_not_checked": [
        "analytics",
        "https",
        "favicon",
        "sitemap"
      ],
      "goals": [
        {
          "id": 1,
          "title": "20k visitors a month",
          "metric": "visitors_30d",
          "baseline": null,
          "target": 20000.0,
          "due": "2027-01-31"
        }
      ],
      "tasks": [
        {
          "id": 1,
          "title": "Submit the sitemap",
          "lane": "now",
          "kind": "growth",
          "owner": "owner",
          "priority": 3,
          "due": null
        }
      ],
      "running": [],
      "top_ideas": [
        {
          "id": 1,
          "title": "Council landing pages",
          "channel": "seo",
          "metric": "visitors_30d",
          "score": 240
        },
        {
          "id": 2,
          "title": "Email digest",
          "channel": "email",
          "metric": "",
          "score": 180
        }
      ],
      "ideas": 2,
      "last_action": {
        "id": 1,
        "title": "Post to Show HN",
        "status": "proposed",
        "created_at": "2026-11-20T11:44:27Z"
      },
      "more": "/api/agent/brief?project=pailpal"
    }
  ],
  "others": [
    {
      "slug": "someday",
      "kind": "idea",
      "status": "idea",
      "priority": 3,
      "health": null,
      "gaps": 0,
      "tasks": 0,
      "ideas": 0
    }
  ],
  "skipped": {
    "paused": [],
    "agent_off": []
  },
  "portfolio_tasks": [],
  "approval_queue": [
    {
      "id": 1,
      "project": "pailpal",
      "title": "Post to Show HN",
      "kind": "launch",
      "detail": "Draft A",
      "created_at": "2026-11-20T11:44:27Z"
    }
  ],
  "approved_to_do": [],
  "recent_runs": [],
  "patterns": [
    {
      "key": "analytics",
      "label": "Analytics",
      "group": "Basics",
      "auto": true
    },
    {
      "key": "readme_quality",
      "label": "README",
      "group": "Basics",
      "auto": false
    }
  ],
  "playbooks": [
    {
      "kind": "product",
      "title": "Grow a product",
      "steps": 1
    }
  ]
}
```

`totals` (left out above) is the same object as in `GET /api/overview`.

The full form, every project with everything:

```text
GET /api/agent/brief?full=true
```

Response `200`:

```json
{
  "generated_at": "2026-11-20T11:45:24Z",
  "today": "2026-11-20",
  "as_of": "2026-11-19",
  "scope": {
    "form": "full",
    "project": null,
    "status": null,
    "kind": null,
    "priority": null,
    "limit": 10,
    "projects": 4,
    "others": 0,
    "skipped": {
      "paused": 0,
      "agent_off": 0
    },
    "attention_left_out": 0,
    "one_project": "/api/agent/brief?project={slug}",
    "note": "`projects` are the ones to work on, in working order. `others` is one line for each other project you may work on; `skipped` names the paused and switched-off ones. Ask for one project to get its ideas in full, each pattern's why and how, and its playbook."
  },
  "rules": {
    "mode": "full auto",
    "...": "as GET /api/agent/rules"
  },
  "totals": {
    "projects": 4,
    "visitors_7d": 700,
    "visitors_change_pct": 25.0,
    "visitors_compared": {
      "projects": 1,
      "week": 700,
      "previous_week": 560
    },
    "revenue_30d": null,
    "awaiting_approval": 1
  },
  "attention": [
    {
      "kind": "approval_waiting",
      "severity": "medium",
      "project": "pailpal",
      "project_name": "PailPal",
      "title": "Waiting for approval: Post to Show HN",
      "detail": "Proposed 2026-11-20T11:45:24Z",
      "ref": {
        "type": "action",
        "id": 1
      }
    }
  ],
  "projects": [
    {
      "slug": "pailpal",
      "name": "PailPal",
      "kind": "product",
      "status": "live",
      "priority": 1,
      "agent_mode": "auto",
      "tagline": "Bin day reminders",
      "description": "",
      "url": "https://pailpal.example",
      "repo": "example-user/pailpal",
      "local_path": "~/dev/pailpal",
      "hosting": "railway",
      "revenue_model": "ads",
      "tags": [
        "uk"
      ],
      "launched_on": "2025-03-01",
      "north_star": "visitors_30d",
      "north_star_target": 20000.0,
      "north_star_current": 1260,
      "primary_host": "pailpal.example",
      "hosts_down": [],
      "measured": true,
      "visitors_source": "posthog",
      "traffic_days": {
        "week": 7,
        "previous_week": 7,
        "comparable": true
      },
      "visitors_7d": 700,
      "visitors_prev_7d": 560,
      "visitors_change_pct": 25.0,
      "visitors_30d": 1260,
      "views_7d": null,
      "views_30d": null,
      "visitors_series": [
        100,
        100,
        100,
        100,
        100,
        100,
        100
      ],
      "revenue_30d": null,
      "stars": null,
      "uptime_7d": null,
      "response_ms": null,
      "cert_days": null,
      "last_push": null,
      "days_since_push": null,
      "monthly_cost": 1.0,
      "hosts": [
        {
          "host": "pailpal.example",
          "is_primary": true,
          "probe": true,
          "up": null,
          "cert_days": null
        },
        {
          "host": "pailpal.app",
          "is_primary": false,
          "probe": true,
          "up": null,
          "cert_days": null
        }
      ],
      "health": {
        "score": 100,
        "grade": "good",
        "reasons": [
          "Nothing needs attention"
        ]
      },
      "pattern_gaps": [
        {
          "key": "analytics",
          "label": "Analytics",
          "group": "Basics",
          "state": "unknown",
          "auto": true
        },
        {
          "key": "https",
          "label": "HTTPS",
          "group": "Basics",
          "state": "unknown",
          "auto": true
        }
      ],
      "patterns_in_place": [],
      "goals": [
        {
          "id": 1,
          "title": "20k visitors a month",
          "metric": "visitors_30d",
          "baseline": null,
          "target": 20000.0,
          "due": "2027-01-31"
        }
      ],
      "tasks": [
        {
          "id": 1,
          "title": "Submit the sitemap",
          "detail": "",
          "lane": "now",
          "kind": "growth",
          "owner": "owner",
          "priority": 3,
          "due": null
        }
      ],
      "experiments": [
        {
          "id": 2,
          "title": "Email digest",
          "hypothesis": "",
          "change": "",
          "channel": "email",
          "metric": "",
          "baseline": null,
          "target": null,
          "status": "idea",
          "impact": 4,
          "confidence": 5,
          "ease": 9,
          "score": 180,
          "started": null
        }
      ],
      "recent_actions": [
        {
          "id": 1,
          "run_id": null,
          "title": "Post to Show HN",
          "kind": "launch",
          "risk": "approval",
          "status": "proposed",
          "result": "",
          "evidence_url": "",
          "author": "agent",
          "created_at": "2026-11-20T11:45:24Z",
          "done_at": null
        }
      ],
      "playbook": "Grow a product"
    }
  ],
  "others": [],
  "skipped": {
    "paused": [],
    "agent_off": []
  },
  "portfolio_tasks": [],
  "approval_queue": [
    {
      "id": 1,
      "project": "pailpal",
      "title": "Post to Show HN",
      "kind": "launch",
      "detail": "Draft A",
      "created_at": "2026-11-20T11:45:24Z"
    }
  ],
  "approved_to_do": [],
  "recent_runs": [],
  "patterns": [
    {
      "key": "analytics",
      "label": "Analytics",
      "group": "Basics",
      "auto": true,
      "applies_to": [
        "product",
        "site",
        "game"
      ],
      "why": "Know who visits",
      "how": "Add the shared loader"
    }
  ],
  "playbooks": [
    {
      "kind": "product",
      "title": "Grow a product",
      "steps": [
        {
          "title": "Fix search basics",
          "detail": "Sitemap first",
          "channel": "seo"
        }
      ]
    }
  ]
}
```

Shortened here: `totals` shows 6 of its keys; `attention`, `projects` and `patterns` show the first one; in the
project, `visitors_series` shows the last 7 of 30, `pattern_gaps` the first 2 and `experiments` the first 1.
`GET /api/agent/brief?project=pailpal` returns the same project row, with `others` empty.

`projects.*.pattern_gaps` carries no `why` or `how`: look the `key` up in the top-level `patterns` (the catalogue),
where each how-to appears once.

### `GET /api/agent/rules`

The rules on their own: the short lists the Agent page shows, and `rule_book`, the whole of `docs/GROWTH.md`
(empty when the file is not there). `needs_approval` carries every case of the rule book's approval list.

```text
GET /api/agent/rules
```

Response `200` (each list shows its first 2 entries):

```json
{
  "mode": "full auto",
  "summary": "You may change, merge, deploy and submit on your own. Anything said in the owner's name, money, prices, deleting or migrating data, new accounts, licences and legal text, making a private repository public, and reversing a decision the owner made all wait for their approval. Log everything you do or want to do as an action. When a rule here and a project's own CLAUDE.md, RUNBOOK or STATE.md disagree, the project's file wins.",
  "may_do_without_asking": [
    "Audit: fetch public pages of tracked hosts, read repositories and the analytics you have access to",
    "Fix the automatic patterns: HTTPS redirects, the a.js tag, favicon, title and description, share image, canonical tag, JSON-LD, robots.txt, sitemap, ads.txt, cross links, an email form"
  ],
  "needs_approval": [
    "Anything posted, sent or published in their name: Product Hunt, Hacker News, Reddit, LinkedIn, X, forum posts, emails, direct messages, an App Store submission, and pull requests, issues or comments on repositories they do not own",
    "Any mailing to a list of users or subscribers, however small"
  ],
  "never": [
    "Touch work that is not a side project (a day job, home infrastructure): it is not tracked here",
    "Mark an approval action running or done before it is approved (the API answers 409)"
  ],
  "deploys": [
    "Use the path the project documents and nothing else. If there is no documented path, ask",
    "PailPal: through the deploy guard, never from a worktree. Do not ALTER existing tables (it fails the Railway deploy); a schema change is planned with the owner"
  ],
  "limits_per_run": "Change at most three projects, deploy each at most once, start at most one experiment per project. A run that only measures and reports is a good run.",
  "agent_mode": {
    "auto": "The rules above apply.",
    "propose": "Every action needs approval: the API treats your actions as risk 'approval'.",
    "off": "Do nothing here. The API rejects your actions with 403."
  },
  "protocol": [
    "POST /api/agent/runs when you start; keep the id.",
    "GET /api/agent/brief is the compact brief: the projects to work on next in full, one line for each of the others. GET /api/agent/brief?project={slug} gives any one project in full; status, kind, priority and limit narrow the list."
  ],
  "rule_book": "# Growth agent: operating rules\n\n... the whole of docs/GROWTH.md ..."
}
```

### Runs

`POST /api/agent/runs` starts a run. Body: `engine` (free text), `summary` and `project`, all optional. `201`
with the run, which carries `project_id` (`null` for a general run). With `project` the run is that project's
owner run: besides the global caps, the project needs an owner (`409`), the agent must not be off there
(`403`), and its weekly owner budget must have room (`409`, e.g. "no run started for PailPal: this week's
owner budget of $8.00 (stage 2) is spent ($8.10 since 2026-11-16). It resets on Monday"). An owner run that is
still going holds its remaining per-run allocation against the site budget. Outstanding call estimates keep
that allocation held after a crash until reconciled.

```text
POST /api/agent/runs
```

```json
{
  "engine": "claude-fable-5"
}
```

Response `201`:

```json
{
  "id": 2,
  "started_at": "2026-11-20T09:51:40Z",
  "finished_at": null,
  "engine": "claude-fable-5",
  "ok": null,
  "summary": ""
}
```

`PATCH /api/agent/runs/{id}`: `ok` (boolean), `summary`, `engine`, `finished` (boolean). Sending `ok`, or
`finished: true`, stamps `finished_at`.

```text
PATCH /api/agent/runs/1
```

```json
{
  "ok": true,
  "summary": "Submitted one sitemap; proposed a Show HN post."
}
```

Response `200`:

```json
{
  "id": 1,
  "started_at": "2026-11-20T09:51:39Z",
  "finished_at": "2026-11-20T09:51:40Z",
  "engine": "claude-fable-5",
  "ok": true,
  "summary": "Submitted one sitemap; proposed a Show HN post."
}
```

`GET /api/agent/runs?limit=20` lists runs, newest first, with how many actions each logged. Not in the original
spec: added because the Agent page lists runs.

```text
GET /api/agent/runs?limit=2
```

Response `200`:

```json
{
  "runs": [
    {
      "id": 2,
      "started_at": "2026-11-20T09:51:40Z",
      "finished_at": null,
      "engine": "claude-fable-5",
      "ok": null,
      "summary": "",
      "actions": 0,
      "actions_done": 0,
      "actions_waiting": 0
    },
    {
      "id": 1,
      "started_at": "2026-11-20T09:51:39Z",
      "finished_at": "2026-11-20T09:51:40Z",
      "engine": "claude-fable-5",
      "ok": true,
      "summary": "Submitted one sitemap; proposed a Show HN post.",
      "actions": 1,
      "actions_done": 0,
      "actions_waiting": 1
    }
  ]
}
```

### Actions

| Field | Type | Notes |
|---|---|---|
| `project` | slug or null | `null` = across the portfolio |
| `run_id` | integer or null | Must be an existing run |
| `title` | string | Required |
| `kind` | string | `audit` `code` `seo` `submit` `launch` `content` `outreach` `monetise` `ops` (default) |
| `risk` | string | `auto` (default) or `approval` |
| `status` | string | On create: `proposed` (default) `running` `done` `failed` |
| `detail` | string | Markdown: what and why, including the full draft for anything that needs approval |
| `result` | string | Markdown: what happened |
| `evidence_url` | string | `http(s)://...` or empty |
| `author` | string | Authenticated requests use the credential’s domain author. Tokenless local creates default to `agent`. |
| `actor` | string or null | Read-only creating credential, `owner` or `gaffer`. |

Rules the server enforces:

- An action with risk `approval` cannot be created as, or moved to, `running` or `done` until it has been approved: `409`.
- In a project with `agent_mode: "propose"`, every action by the agent is stored with risk `approval`, whatever was sent.
- In a project with `agent_mode: "off"`, the agent cannot create actions or move one to `running` / `done`: `403`.
- `risk` can be raised to `approval` while the action is `proposed`, and never lowered: `409`.
- Moves allowed through `PATCH`: `proposed` or `approved` -> `running`, `done`, `failed`; `running` -> `done`, `failed`;
  `failed` -> `running`, `proposed`. `done` and `rejected` are final. `approved` and `rejected` are reached only
  through their endpoints (sending them in a `PATCH` is a 422).
- `done_at` is stamped on `done` and `failed`; `decided_at` on approve and reject. `approver` says who approved:
  `owner` (the operator credential or local console), `api` (a tokenless local script) or `limit` (the tracker, inside the limits the owner
  delegated; the action's `result` then reads "approved under the owner's limit set <date>"). `''` until approved.
- **An approval covers the text that was approved.** Once an action that needs approval has been approved or
  rejected, a `PATCH` that changes its `title`, `detail` or `kind` is a `409`. `result`, `evidence_url`,
  `run_id` and `status` can still change. To redraft, move the action to `proposed` (from `failed`; the new text
  may come in the same `PATCH`): that clears `decided_at`, so it needs approving again.
- `risk` in a response is the risk the server enforces: an agent action in a `propose` project reads `approval`
  even when it was logged as `auto` before the project was switched. The approval queue (the overview's
  `awaiting_approval`, the attention list, a run's `actions_waiting`, the brief's `approval_queue`) uses the same
  rule. `done` and `rejected` actions keep the risk they were logged with.
- When `SP_DISCORD_WEBHOOK` is set, an action that starts waiting for approval is posted to Discord, and so is
  a run's summary the first time the run is closed.
- Every action in a response carries `open_in_claude`: `{"url", "plain_url", "cwd", "prompt", "live"}` while it waits
  for the owner (`proposed`,
  with the effective risk `approval`), except an action of kind `spend` (spending, an envelope, the portfolio caps or
  the delegated limits: one click with their key). `null` otherwise. See Claude Code sessions.

```text
PATCH /api/actions/1        (after it was approved)
```

```json
{
  "detail": "Draft B"
}
```

Response `409`:

```json
{
  "detail": "this action was approved as written, so its detail cannot change: move it back to 'proposed' to redraft it, or propose a new action"
}
```

`POST /api/actions`: `201` with the action.

```text
POST /api/actions
```

```json
{
  "project": "minigame",
  "title": "Add a meta description",
  "kind": "seo",
  "status": "running",
  "detail": "The home page has none."
}
```

Response `201`:

```json
{
  "id": 3,
  "run_id": null,
  "project_id": 2,
  "title": "Add a meta description",
  "kind": "seo",
  "risk": "auto",
  "status": "running",
  "detail": "The home page has none.",
  "result": "",
  "evidence_url": "",
  "author": "agent",
  "created_at": "2026-11-20T09:51:40Z",
  "decided_at": null,
  "done_at": null,
  "project": "minigame",
  "project_name": "Mini Game"
}
```

`PATCH /api/actions/{id}`: `title`, `kind`, `risk`, `status`, `detail`, `result`, `evidence_url`, `run_id`.

```text
PATCH /api/actions/2
```

```json
{
  "status": "running"
}
```

Response `409`:

```json
{
  "detail": "this action needs approval before it can be 'running'"
}
```

`POST /api/actions/{id}/approve` and `POST /api/actions/{id}/reject`: body optional, `{"note": "..."}` is
appended to `result`. Approve works on a `proposed` action; reject on `proposed` or `approved`; otherwise `409`. Approving an action of kind `spend` is `409` while `SP_OWNER_KEY` is not configured, and requires operator access plus the key in `X-Owner-Key` (see Spend).

```text
POST /api/actions/2/approve
```

```json
{
  "note": "Post it on Tuesday morning UK time."
}
```

Response `200`:

```json
{
  "id": 2,
  "run_id": 1,
  "project_id": 1,
  "title": "Post PailPal to Show HN",
  "kind": "launch",
  "risk": "approval",
  "status": "approved",
  "detail": "**Title:** Show HN: PailPal - bin day reminders for the UK\n\nDraft body ...",
  "result": "**Approved:** Post it on Tuesday morning UK time.",
  "evidence_url": "",
  "author": "agent",
  "created_at": "2026-11-20T09:51:39Z",
  "decided_at": "2026-11-20T09:51:40Z",
  "done_at": null,
  "project": "pailpal",
  "project_name": "PailPal"
}
```

```text
PATCH /api/actions/2
```

```json
{
  "status": "done",
  "result": "Posted.",
  "evidence_url": "https://news.ycombinator.com/item?id=1"
}
```

Response `200`:

```json
{
  "id": 2,
  "run_id": 1,
  "project_id": 1,
  "title": "Post PailPal to Show HN",
  "kind": "launch",
  "risk": "approval",
  "status": "done",
  "detail": "**Title:** Show HN: PailPal - bin day reminders for the UK\n\nDraft body ...",
  "result": "Posted.",
  "evidence_url": "https://news.ycombinator.com/item?id=1",
  "author": "agent",
  "created_at": "2026-11-20T09:51:39Z",
  "decided_at": "2026-11-20T09:51:40Z",
  "done_at": "2026-11-20T09:51:40Z",
  "project": "pailpal",
  "project_name": "PailPal"
}
```

```text
POST /api/actions/4/reject
```

Response `200`:

```json
{
  "id": 4,
  "run_id": null,
  "project_id": 1,
  "title": "Email past users about the app",
  "kind": "outreach",
  "risk": "approval",
  "status": "rejected",
  "detail": "Draft: ...",
  "result": "",
  "evidence_url": "",
  "author": "agent",
  "created_at": "2026-11-20T09:51:40Z",
  "decided_at": "2026-11-20T09:51:40Z",
  "done_at": null,
  "project": "pailpal",
  "project_name": "PailPal"
}
```

`GET /api/actions?status=&project=&run=&limit=`: newest first. `status` is one of `proposed` `approved` `running`
`done` `failed` `rejected`; `project` a slug; `run` a run id; `limit` 1-1000 (default 200). The approval queue is
`status=proposed` filtered to `risk == "approval"`.

```text
GET /api/actions?project=pailpal&limit=2
```

Response `200`:

```json
{
  "actions": [
    {
      "id": 4,
      "run_id": null,
      "project_id": 1,
      "title": "Email past users about the app",
      "kind": "outreach",
      "risk": "approval",
      "status": "rejected",
      "detail": "Draft: ...",
      "result": "",
      "evidence_url": "",
      "author": "agent",
      "created_at": "2026-11-20T09:51:40Z",
      "decided_at": "2026-11-20T09:51:40Z",
      "done_at": null,
      "project": "pailpal",
      "project_name": "PailPal"
    },
    {
      "id": 2,
      "run_id": 1,
      "project_id": 1,
      "title": "Post PailPal to Show HN",
      "kind": "launch",
      "risk": "approval",
      "status": "done",
      "detail": "**Title:** Show HN: PailPal - bin day reminders for the UK\n\nDraft body ...",
      "result": "Posted.",
      "evidence_url": "https://news.ycombinator.com/item?id=1",
      "author": "agent",
      "created_at": "2026-11-20T09:51:39Z",
      "decided_at": "2026-11-20T09:51:40Z",
      "done_at": "2026-11-20T09:51:40Z",
      "project": "pailpal",
      "project_name": "PailPal"
    }
  ]
}
```

```text
POST /api/actions
```

```json
{
  "project": "hey-quillmate",
  "title": "Rewrite the landing page"
}
```

Response `403`:

```json
{
  "detail": "the agent is switched off for this project (agent_mode is 'off')"
}
```

## Owners

An owner is the agent run in charge of growing one project (the growth-agent plan of 22 Nov 2026). A project has
an owner when `owner_enabled` is true. Its settings live in the `owners` table; the rules in
`app/logic/owner.py`, the text of what each stage and level means in `app/logic/owner_playbook.py`.

**Stage** (0-4), worked out daily by the `stage` job from numbers the tracker already holds:

| Stage | Name | When |
|---|---|---|
| 0 | Launch kit | Launched under 14 days ago, or not launched yet (status `idea`/`building`, or a future `launched_on`) |
| 1 | Getting found | Under 100 visitors a week |
| 2 | Search tests | 100 to 1,000 visitors a week, or 10,000+ search impressions over 30 days (Search Console) |
| 3 | Conversion tests | Over 1,000 visitors a week |
| 4 | Revenue | 10 or more paying customers (Stripe subscriptions per product; a hand-typed number does not count) |

Visitors are the project's `visitors_7d`. A number that is not measured counts as 0 and `stage_why` says so.
Paying customers come only from Stripe (the daily stats files' subscriptions per product): a `paying_customers`
metric typed in by hand is ignored, because anyone can type one and it would raise the stage and the budget. A
stage pinned with `PATCH ... {"stage": n}` wins until it is unpinned (`{"stage": null}`); the job still records
what the numbers say as `auto_stage`, and `stage_why` gives both. Ending up at a stage higher than the one in
force raises the owner's budget, so it waits for the owner: pinning above it, and unpinning a pin that sits below the
numbers. Pinning at or below it, or unpinning a pin at or above the numbers, is immediate.

**What waits for the owner**: anything that gives the owner more room. Turning an owner on (it costs up to the stage's
weekly budget), level 2, a higher stage (above), and moving the kill date later or removing it. The `PATCH`
answers `202`, leaves the field as it was and proposes an action (risk `approval`, posted to Discord like every
other approval); `POST /api/actions/{id}/approve` on that action makes the change and marks it `done`; rejecting
it drops the request. One request per field waits at a time: asking for a different value meanwhile is a `409`;
asking for the same one again returns it (text brought up to date). An approval covers the request's title and
text as the tracker wrote them: if they were edited since, approving changes nothing and the action is marked
`failed` ("Not applied"). Taking room away needs nothing: switching the
owner off, a lower level or stage, an earlier kill date (or the first one). The other fields (`cadence`,
`channel`, `goal_metric`, `charter_md`, `charter_path`) change at once and each `PATCH` that changes any of them is
logged as one finished action ("Owner settings changed: ..."), with the charter's changes as a diff, so a
rewritten "Never" list shows. This is the same guard as every other approval: the agent may propose, only the owner
approves.

**Level**: 1 propose (opens pull requests and proposes actions), 2 ship reversible changes within the fence with
an automatic undo. A `merged` outcome names a pull request on the project's GitHub repository. The third in a row
with no `harm` meets the promotion rule, and asks the owner to confirm level 2 with the three pull requests listed
(`level_request`): the tracker has no GitHub access to check that they were merged, so it does not raise the
level on the agent's word alone. Any `harm` withdraws a waiting raise, sends a level-2 owner back to 1 and starts
the streak again; lowering the level by hand needs nothing and also starts the streak again. Every level change is
a finished action in the project's log.

**Budget** (US dollars a week, Monday to Sunday UTC, from the `cost_usd` of the project's own runs): stage 0 or 1
$3, stage 2 $8, stage 3 or 4 $15, on top of the agent's global caps (`GET /api/agent/budget`). The site reserves headroom for each active owner run.
`held_usd` includes outstanding calls from interrupted runs until their costs are reconciled.

**Spend trials**: the brief carries what the spend module (`GET /api/projects/{slug}/spend`, `/api/spend/reviews`,
`/api/spend/calibration`) knows, and a site with a spend trial live is due every day whatever its cadence
(`live_trial`). Until that module is there these are `null` (`false` for `live_trial`).

### `GET /api/agent/owners`

```json
{
  "owners": [
    {
      "slug": "pailpal",
      "name": "PailPal (UK)",
      "stage": 3,
      "stage_source": "auto",
      "level": 1,
      "cadence": "daily",
      "live_trial": false,
      "due": false,
      "why_not_due": "it already ran today",
      "last_run_at": "2026-11-22T10:48:15Z",
      "weekly_budget_usd": 15.0,
      "spent_week_usd": 2.4,
      "remaining_usd": 12.6,
      "kill_on": "2027-01-21",
      "charter_present": true
    }
  ]
}
```

Most important first: projects customers pay for, then other earning ones, then priority, then the further along.
`due`: daily (or with a spend trial live, whatever the cadence), no owner run yet today; weekly, none yet this
week; and budget remains, the agent is not off there, the project is in the agent's scope and it is live or building.
`why_not_due` says why not (`""` when due). Starting a run for a project that is off or out of scope is a `403`, and
a run already open there can reserve no more model calls (`409`).

### `GET /api/projects/{slug}/owner`

The owner brief, everything one owner run needs in one read (shortened here):

```json
{
  "generated_at": "2026-11-22T10:49:43Z",
  "today": "2026-11-22",
  "project": {"slug": "pailpal", "name": "PailPal (UK)", "kind": "product", "status": "live", "agent_mode": "auto",
              "url": "https://pailpal.example", "repo": "example-user/pailpal", "revenue_model": "ads",
              "launched_on": "2025-03-01", "north_star": "lookups", "hosts": ["pailpal.example"]},
  "assigned": [{"id": 88, "title": "From the demand radar: Garden waste collection dates", "lane": "now",
                "kind": "growth", "priority": 2, "due": null, "created_at": "2026-11-24T09:12:00Z",
                "detail": "From the demand radar (opportunity #12, brief v1). Gaffer: this is assigned ..."}],
  "assigned_total": 1,
  "assigned_rule": "Work these first, Now before Next: ship each within your level (level 2's fence), else propose it; ...",
  "owner": {"owner_enabled": true, "stage": 3, "stage_source": "auto", "level": 1, "cadence": "daily",
            "kill_on": "2027-01-21", "days_to_kill": 60, "merged_streak": 0, "harm_count": 0, "live_trial": false,
            "due": false, "why_not_due": "it already ran today", "owner_enabled_request": null,
            "stage_request": null, "level_request": null, "kill_on_request": null,
            "...": "the PATCH fields and the budget"},
  "charter": {"markdown": "# PailPal growth charter ...", "path": "GROWTH.md", "present": true,
              "channel": "seo", "goal_metric": "lookups", "kill_on": "2027-01-21"},
  "stage": {"number": 3, "name": "Conversion tests", "when": "Over 1,000 visitors a week",
            "work": ["Test the sign-up and checkout pages", "..."], "tests": "One experiment at a time, ...",
            "always": ["No page without data behind it: ...", "..."], "source": "auto",
            "why": "1,260 visitors in the last 7 days (over 1,000). Note: no Search Console numbers; ...",
            "checked_at": "2026-11-22T10:49:01Z", "auto_stage": 3, "waiting_for_owner": null},
  "level": {"number": 1, "name": "Propose", "may": ["..."], "moves": "Up to level 2 after 3 changes ...",
            "never": ["Anything in the owner's name ...", "..."], "merged_streak": 0, "promote_after": 3,
            "harm_count": 0, "waiting_for_owner": null},
  "budget": {"weekly_usd": 15.0, "spent_week_usd": 2.4, "held_usd": 0.0, "runs_going": 0, "remaining_usd": 12.6,
             "week_from": "2026-11-16", "runs_week": 1, "allowed": true, "why": ""},
  "sessions_with_owner": {"this_week": 2, "last_week": 3, "minutes_this_week": 35, "avoidable_this_week": 1,
                        "learning_tasks_open": 1},
  "session_learnings": [{"at": "2026-11-23T10:31:00Z", "kind": "action", "ref": 1,
                         "title": "Post the write-up to r/UKPersonalFinance", "needed": "agent", "outcome": "done",
                         "fix": "Draft Reddit posts in the subreddit's own format before asking",
                         "note": "the owner only reworded the title", "task": {"id": 31, "lane": "next", "owner": "agent"}}],
  "paying_customers": {"count": null, "source": "no payments feed for it yet"},
  "experiment": {"id": 375, "title": "Council titles with the next collection day", "metric": "gsc_clicks",
                 "min_count": 400, "read_on": "2026-12-06", "days_to_read": 14, "pages": ["/council/*"],
                 "status": "running", "started": "2026-11-22", "...": "the other experiment fields"},
  "experiments_running": 1,
  "funnel": {
    "as_of": "2026-11-21",
    "windows": {"last_7_days": {"from": "2026-11-15", "to": "2026-11-21"},
                "last_28_days": {"from": "2026-10-25", "to": "2026-11-21"}},
    "last_7_days": {"visit": 1260, "signup": 2, "checkout": null, "paid": null, "promo_click": null, "cta_click": 51},
    "last_28_days": {"visit": 5040, "signup": 6, "checkout": null, "paid": null, "promo_click": null, "cta_click": 51},
    "measured_since": {"signup": "2026-11-10", "checkout": null, "paid": null, "promo_click": null, "cta_click": "2026-11-17"},
    "collected_at": "2026-11-22T06:00:12Z"
  },
  "spend": null,
  "live_trial": false,
  "trial_reviews": null,
  "calibration": null,
  "radar_outcomes": [{"opportunity_id": 9, "name": "Council bin day pages",
                      "line": "Council bin day pages: Search Console clicks for its queries 40 before, 95 four weeks after the change shipped (+55)."}],
  "waiting_for_owner": {"approvals": [{"id": 1, "title": "Post the write-up to r/UKPersonalFinance", "kind": "outreach",
                                     "detail": "Draft: ...", "author": "agent", "created_at": "2026-11-22T10:48:15Z",
                                     "open_in_claude": {"url": "sideprojects-item://open?kind=action&id=1",
                                                        "plain_url": "claude-cli://open?cwd=...&q=...", "cwd": "...",
                                                        "prompt": "/sideproject work action 1", "live": null}}],
                      "tasks": [{"id": 2, "title": "Connect Stripe", "lane": "now", "priority": 3, "due": null,
                                 "open_in_claude": {"...": "as above, /sideproject work task 2"}}]},
  "rules": "GET /api/agent/rules (the rule book); this brief's stage, level and charter narrow it"
}
```

- `assigned`: the project's open agent-owned tasks (Hand to <Site> on the Demand page makes them from a demand
  radar brief), Now first, at most 5 with each detail cut at 1,500 characters (the whole task is in
  `GET /api/tasks?project=<slug>`; `assigned_total` counts them all). It sits near the top so the runner's 12,000-character cut never drops it: the
  owner works these first, shipping within its level, else proposing. `radar_outcomes`: what the changes handed to it
  did (Search Console clicks for the brief's queries, before and four weeks after).
- `funnel`: `visit` is the project's visitors over the window (the same numbers as `visitors_7d`); the others are
  the shared loader's `hl.track` events counted by the `funnel` collector. Both windows end on the last complete
  day of traffic. A step is `null` (not measured), never `0`, until the first day one of the project's hosts sent
  that event (`measured_since`); from then on a day without it counts as zero. Visits are `null` when no day in
  the window has a visitor number. `collected_at` is `null` until the collector has read PostHog.
- `stage`: a project the daily job has not classified yet gets what the numbers say now (nothing is stored by a
  `GET`).
- `spend`: the project's real-money envelope (the spend module's short form of `GET /api/projects/{slug}/spend`)
  once that exists; `null` until then.
- `trial_reviews`: the last 10 spend-trial reviews from every site (`GET /api/spend/reviews?limit=10`), and
  `calibration`: how past trials' plans compared with what happened (`GET /api/spend/calibration`). An owner
  proposing a trial starts from both. `null` until the spend module exists.
- `live_trial`: a spend trial is live on this site, so it is due every day.
- `waiting_for_owner`: the project's actions waiting for their approval, and their open tasks on it. Each carries
  `open_in_claude` (`null` for a task in `later`, and for a spending or limits approval). The runner drops these
  links from the copy it gives Gaffer.
- `sessions_with_owner`: the Claude Code sessions the owner opened on this site this week and last, the minutes, how many
  could have gone to Gaffer (`access` or `agent`) and the session-learning tasks still open.
- `session_learnings`: the site's last 5 sessions that ended `access` or `agent`, one per session-learning task, each
  with its `fix`, its `note` (cut to 300 characters) and the task it filed (`id`, `lane`, `owner`; its title is
  "Session learning: " and the fix). Read them before proposing anything like them: the point is that the next one
  goes to Gaffer, not to the owner. Both keys come straight after `budget`, as the runner cuts the brief it gives Gaffer at
  12,000 characters.

### `PATCH /api/projects/{slug}/owner`

| Field | Type | Notes |
|---|---|---|
| `owner_enabled` | boolean | On: `202` and a request for the owner's approval (the stage is worked out at once, so the request says the budget), or `200` and on at once when the site's stage is inside the owner limit the owner delegated and the owner would come back at level 1 (Spend, "Delegated limits"). Off: at once (the owner keeps its level) |
| `stage` | 0-4 or null | Pins the stage; `null` unpins it (the numbers decide again). Ending higher than the stage in force: `202` and a request for the owner's approval |
| `level` | 1 or 2 | Down: at once. Up to 2: `202` and a request for the owner's approval, always |
| `cadence` | string | `daily` or `weekly` (default). At once, logged |
| `kill_on` | day or null | No paying customer by then parks the site (the owner proposes it). The first one, or earlier: at once. Later, or `null` to remove it: `202` and a request for the owner's approval |
| `channel`, `goal_metric`, `charter_path` | string | The charter's one channel, its goal number, its file in the repository. At once, logged |
| `charter_md` | string | The charter, Markdown. At once, logged with a diff |
| `author` | string | `agent` (default) or `owner`: written on the requests and log entries this makes. It approves nothing |

Answers `200` (or `202` when something waits for the owner) with the owner settings: the stored fields plus
`stage_source`, `stage_name`, `level_name`, `charter_present`, `last_run_at`, `live_trial`, `due`, `why_not_due`,
`days_to_kill`, `weekly_budget_usd`, `spent_week_usd`, `remaining_usd`, and `owner_enabled_request`,
`stage_request`, `level_request` and `kill_on_request` (a change waiting for the owner: `{"id", "title", "status",
"created_at", "value"}`, or `null`; a `null` value asks to unpin the stage or remove the kill date).

```text
PATCH /api/projects/quillmate/owner
```

```json
{
  "level": 2
}
```

Response `202`:

```json
{
  "owner_enabled": true,
  "stage": 1,
  "level": 1,
  "merged_streak": 0,
  "...": "the other settings",
  "owner_enabled_request": null,
  "stage_request": null,
  "level_request": {
    "id": 5,
    "title": "Raise Quillmate's owner to level 2 (ship within limits)",
    "status": "proposed",
    "created_at": "2026-11-22T10:49:43Z",
    "value": 2
  },
  "kill_on_request": null
}
```

### `POST /api/projects/{slug}/owner/outcome`

`{"kind": "merged" | "harm", "ref": "...", "detail": "..."}`. A merge's `ref` is the merged pull request's address
on the project's own GitHub repository (`https://github.com/{repo}/pull/{n}`, stored in that form; `422` for
anything else, or when the project has no repository on file) and counts once (`409` the second time). The
merge that meets the promotion rule (three in a row with no harm) proposes level 2 to the owner, listing the pull
requests (`level_request`, posted to Discord); the level stays where it is until they approve. A harm's `detail`
says what dropped; it withdraws a waiting raise and sends a level-2 owner back to 1. `409` for a project with no
owner. `201`:

```json
{
  "outcome": {"id": 3, "project_id": 5, "kind": "merged", "ref": "https://github.com/example-user/quillmate/pull/41",
              "detail": "", "level_before": 1, "level_after": 1, "created_at": "2026-11-22T10:49:43Z"},
  "level_changed": false,
  "level_request": {"id": 7, "title": "Raise Quillmate's owner to level 2 (ship within limits)", "status": "proposed",
                    "created_at": "2026-11-22T10:49:43Z", "value": 2},
  "owner": {"level": 1, "merged_streak": 3, "harm_count": 0, "...": "the owner settings, as PATCH answers"}
}
```

### `POST /api/experiments/{id}/start` and `/read`

`start` makes an idea the project's one running experiment and stamps `started`. Its optional body fills in
`metric`, `min_count`, `read_on`, `pages` and `baseline` in the same call. `422` until the experiment has a
metric, a minimum count and a `read_on` after today; `409` when it is not an idea, or when the project already
has an experiment running (the message names it). Answers `200` with the experiment. The plain `PATCH` and
`POST` follow the same rules (see Experiments); the console's Start button asks for these fields and uses
`start`.

`read` closes a running experiment: `{"verdict": "win" | "loss" | "inconclusive", "result": 512, "learnings": "...",
"stopped_for_harm": false}` sets `status: done`, the verdict, result and learnings, and stamps `ended`. `409` for
an experiment that is not running, and before its `read_on` unless `stopped_for_harm` is true (a test stopped
because it did harm is read early, and keeps `stopped_for_harm: true`).

```json
{
  "detail": "experiment #375 is read on 2026-12-06 (14 days from now): reading it sooner calls it on too few events. Only a test stopped because it did harm is read early: send \"stopped_for_harm\": true and say what the harm was in learnings"
}
```

## Revenue

### `GET /api/revenue`

The Revenue page in one call: the target, the totals, and the money by site, family and source. One Stripe
account can sell for several projects; the daily stats files split such an account by product (its
`stripe_products.json`) and these keys follow from that:

- `projects[].last_30d` (and `previous_30d`, `month_to_date`): a project's row includes the Stripe payments for
  its own products. A refund comes off the day it was made, so a row can be negative.
- `sources`: pounds per feed over the last 30 days. A Stripe account is one source, split or not.
- `unattributed_gbp` gives the 30-day total on no project. Pulse keeps fractional pennies through aggregation.
  Use this total for display because older snapshots may have rounded each label separately.
- `unattributed`: money that is on no project. From a split account that is `stripe:<ACCOUNT>:unattributed`
  (payments Stripe has no product for), and `stripe:<ACCOUNT>:<slug>` when the daily stats files name a project
  this app does not have. Either can be put on a project with `POST /api/sources/revenue-map`.
- `paid.last_30d` is every Stripe pound, on a project or not, net of refunds, plus what was typed in by hand on
  products a customer pays for, and `paid.ads_last_30d` is the rest of the total.
- `projects[].share_pct` is worked out from the unrounded amounts. It is `null` when the total rounds to £0.00.
- `recurring`: monthly recurring revenue on the newest day that carried it, or `null` before Stripe is connected.
  `gbp`, `day`, `subscriptions` and `accounts` are always there. A split account adds `projects` (slug -> pounds
  a month), `products` (one row per Stripe product that has subscribers) and, when some of it is on no project,
  `unattributed_gbp`.

```text
GET /api/revenue
```

Response `200` (only the keys described above):

```json
{
  "sources": [
    {"source": "stripe:SHARED", "gbp": 78.99},
    {"source": "adsense", "gbp": 4.46}
  ],
  "unattributed": [
    {"label": "stripe:SHARED:unattributed", "gbp": 25.0}
  ],
  "recurring": {
    "gbp": 354.23,
    "day": "2026-11-20",
    "subscriptions": 6,
    "accounts": {"SHARED": 354.23},
    "projects": {"pailpal": 5.23, "quillmate": 45.0, "termtally": 299.0},
    "products": [
      {"product": "TermTally Data API Business", "project": "termtally", "gbp": 299.0, "subscriptions": 1},
      {"product": "Quillmate Team", "project": "quillmate", "gbp": 45.0, "subscriptions": 1},
      {"product": "PailPal Premium", "project": "pailpal", "gbp": 5.23, "subscriptions": 3}
    ],
    "unattributed_gbp": 5.0
  }
}
```

## Spend (real money)

The owner's per-site launch budget with a maximum drawdown (22 Nov 2026), spent only as week-long trials, each with a
business case. Rules in `app/logic/spend.py` (limits, approvals, freeze), `app/logic/spend_case.py` (what a
proposal must carry, and the arithmetic) and `app/logic/spend_trials.py` (the week, the review, the learning loop);
the agent's side is in docs/GROWTH.md, "Money". Pounds only. Every limit starts at £0, which means spending is off,
so until the owner sets a project's envelope and the two portfolio caps, every proposal waits as `needs_budget` (below).

- **Who may do what.** Both roles may propose a trial, record actuals, log a change or a daily reading, stop and
  file the review. Pausing a whole item requires operator access. Setting an envelope, setting the portfolio caps, resuming an item and marking a trial live are
  the owner's: those calls answer `202` with an approval action (kind `spend`) and change nothing until that action is
  approved with `POST /api/actions/{id}/approve`, the same step as every other approval. The console's buttons file
  the request and approve it in one click. A newer request for the same envelope or caps replaces one still
  waiting. Once applied, the action is marked `done` (or `failed` when it no longer fits), so it never sits in the
  agent's list of approved things to do. Every applied decision is posted to Discord ("Spend approved", "Budget
  set", "Trial live", ...), so an approval the owner did not give is seen at once. An envelope request or a trial inside
  the limits the owner delegated is approved by the tracker itself, the same way (see "Delegated limits" below).
- **The money lock: approving spending needs the owner's key.** The console's own page is not proof enough for money
  (a script can forge `Sec-Fetch-Site`), so:
  - while `SP_OWNER_KEY` is not configured on the server, `PUT /api/projects/{slug}/spend/envelope` and
    `PUT /api/spend/settings` with any figure above £0 answer `409` ("Set the owner approval key first", naming
    the figures), and `POST /api/actions/{id}/approve` on any action of kind `spend` answers `409` the same way.
    £0 is always accepted (it turns spending off). A change approved while the key was set is not applied if the
    key is gone by the time it settles (the change reads `refused`, its action `failed`);
  - with `SP_OWNER_KEY` configured, approving an action of kind `spend` (and an owner request, see Owners) answers
    `403` unless the request has operator access (same-origin console in tokenless local mode) and carries the key
    as `X-Owner-Key`; the `403` has the header `X-Owner-Key: needed`, and the console asks the owner for the key once and
    keeps it in their browser.
  No path approves money on the header alone. Rejecting is never restricted: it only ever reduces spend.
- **An approval binds the exact amount.** A proposal writes the amount into the action's title and detail. When
  the owner approves, the item's `approved_gbp` is fixed at that amount; no endpoint changes it, and a new figure is a
  new proposal. A request whose title, detail or kind was edited after it was written binds nothing (the item
  reads `rejected`, the action is voided). Decisions are applied in the order the owner made them, and the headroom is
  checked again before an amount binds: if the limits fell (or the site froze) while a proposal waited, approving
  it binds nothing, the item reads `rejected` with the reason, and Discord says so.
- **Headroom** (`headroom.gbp`) is the smallest of `headroom.terms`: `launch_budget` (budget minus spent and
  committed), `max_drawdown` (maximum minus drawdown minus committed), `portfolio_drawdown` and
  `portfolio_month` (the caps minus the portfolio's drawdown or this month's spend, minus everything committed).
  `binding` names the smallest. It is `0` with a reason in `why_not` while spending is off or frozen.
- **Committed** is what items still claim and have not spent: a proposal waiting for the owner holds its amount, an
  approved or live item (or one asked to stop) holds what is left of its approved amount, a paused item gives its
  claim back (resuming re-checks it).
- **Drawdown** is actual spend minus the revenue the collectors attributed to the project from the day after its
  envelope was first set to yesterday (`revenue_from`, `revenue_to`). Cautious on purpose: `revenue_known` is
  false when the project has no collected revenue figure, and it then counts as £0; a figure typed in by hand
  (`POST /api/projects/{slug}/metrics`, source `manual`) never counts, because anyone can type one; and when a
  host or a revenue label (`POST /api/sources/revenue-map`) was added to the project after the owner last set its
  envelope, its revenue counts as £0 (`revenue_counted: false`, the reason in `revenue_why`) until they set the
  envelope again. The portfolio's drawdown adds up only the projects that are down.
- **Freeze.** When a project's drawdown reaches its maximum, when the portfolio's drawdown reaches its cap, or
  when an actual is more than its approved amount (or anything is spent on an item never approved): new
  proposals are refused, approved and live items become `stop_requested`, proposals still waiting are withdrawn,
  a task is added for the owner (`owner: "agent"`, lane `now`) to pause them on the platform, and one for the owner
  (`owner: "owner"`) for items they run by hand, and Discord is alerted through the usual webhook. Only the owner lifts it,
  by setting the envelope (or the caps) again.
- **£0 turns spending off.** When the owner sets an envelope figure (or a portfolio cap) to £0, approved items there (or
  everywhere) become `stop_requested` with an owner task, and waiting proposals are withdrawn. It is not a freeze:
  setting a figure above £0 again is enough. When the owner withdraws an approval (rejects an approved action), a live
  item is asked to stop and a paused one is stopped for good.
- Writes take the database's write lock before they read the figures, so two proposals at once cannot share the
  same headroom. A read takes it only when it has something to settle, and then reads everything again under it,
  so two pages loading at once never freeze (or alert) twice.
- **Actuals** are running totals (`actual_gbp` is the total spent on the item so far, with `evidence`): a lower
  figure is a `409`.
- **Proposals at £0 (`needs_budget`).** The Spend page shows each proposed trial and its business case before you choose figures. A complete proposal that does not fit (spending off, or more than the headroom) is
  `201` with `"needs_budget": true`, `"action": null` and `why`; the item's status is `needs_budget` and
  `budget_short` lists each limit it does not fit under: `{"cap", "name", "left_gbp", "short_gbp", "set",
  "detail"}` (a limit at £0 is short by the whole amount). It holds no headroom and has no approval action, so it
  is not in `waiting_for_owner`. Reads show what is short now (`budget_short`) and what was short when it was proposed
  (`budget_short_then`). When a budget or cap the owner raises makes room (and the site has no other open trial and the
  window has not ended), the next read or write moves it to `proposed` and writes its approval action then, with
  the exact amount, the business case and the model panel. One `needs_budget` item per site: a newer proposal for
  the site (waiting or not) replaces it, and the older one reads `superseded` (`superseded_by`). A frozen site is
  still a `409`, and so is a site with an open trial. Pausing or reading a `needs_budget` item is a `409`; stopping
  it withdraws it. `GET /api/projects/{slug}/spend` has the site's `needs_budget` item; `GET /api/spend` counts
  `needs_budget_items` and `needs_budget_gbp` per site and in all.
- **Discord, once each.** A new proposal waiting for the owner, and a proposal kept as `needs_budget`, are each posted
  once to Discord as Gaffer · <Site> (the webhook username), one line plus a link to
  `https://sideprojects.labs.example/#/spend/<id>`. A `needs_budget` item that later goes to the owner is posted once
  more, as waiting for approval.
- **The model panel.** `panel_id` names the panel (`POST /api/panels`) the figures rest on (`422` when there is no
  such panel). The panel is attached to the item (found under `GET /api/panels?subject=spend:<id>`), its per-model
  table with "models disagree" flags goes into the approval action's detail, and each item carries it as `panel`.
- **Visits by campaign.** `open_trial.visits` is what the trial's campaign (`trial-<id>`) brought, from the
  breakdown collector: `{"campaign", "measured", "views", "week", "days", "from", "to", "why"}` (`measured` false,
  with the reason, until campaigns are broken down for the site's hosts).
- Item `status`: `needs_budget` (complete, waiting for a budget: no action yet), `superseded` (replaced while it
  waited), `proposed` (waiting for the owner), `approved` (bound, not live yet), `live` (the owner set it live), `paused`,
  `stop_requested`, `stopped`, `closed` (reviewed), `rejected`.

### Delegated limits

The owner sets the limits once, with their key; a request inside them is approved by the
tracker itself; anything outside waits for them. Rules in `app/logic/limits.py`.

| Limit | Form default | A request is inside when |
|---|---|---|
| `site_budget_max_gbp` | 60 | an envelope request's launch budget and maximum drawdown are both at most this |
| `site_budgets_total_max_gbp` | 200 | every site's launch budgets together, after the change, are at most this, and at most the portfolio's maximum drawdown |
| `trial_max_gbp` | 25 | a spend trial's total is at most this, and it passes every existing rule (its business case, the headroom, one open trial per site, the freeze, its 7-day window not over) |
| `owner_enable_max_stage` | 1 | an owner-enable request is for a site at this stage or lower (`null`: no owners) |
| `expires_on` | 2027-01-31 | today is on or before this day; after it nothing is approved under the limits |

£0 for a figure delegates nothing of that kind. An envelope request is also outside when the site (or the portfolio)
is frozen, or what sends revenue to the site changed since the owner last set its budget, because approving an envelope
lifts a freeze and accepts that change, and both stay the owner's.

- **Setting them is the owner's, exactly like the portfolio caps.** `PUT /api/spend/limits` that raises any limit (a higher
  figure, a higher stage, a later expiry, or any limit when none are in force) answers `202` with an approval action
  of kind `spend` (its `detail` is a table of every limit, now and once approved) and `raised` naming what it widens.
  Approving it requires operator access and the owner's key (`X-Owner-Key`), and while `SP_OWNER_KEY` is not configured
  the `PUT` is a `409`. The console files the request and approves it in one click. A newer request replaces one
  still waiting.
- **Narrowing requires operator access.** No separate spending approval key is needed. A `PUT` that only lowers figures or brings the expiry forward answers `200` with
  `"applied": true` and takes effect at once; `DELETE /api/spend/limits` clears them. Both are logged as a finished
  action, posted to Discord, and drop a wider request still waiting for the owner. Neither sweeps: they can only approve
  less. Narrowing works out again the reason each waiting request shows, against the narrower limits; once the
  limits are cleared or expire, no request shows one. Under authentication the tracker records the operator credential. Tokenless local calls retain console-origin attribution.
- **When a request is checked.** Once when it is made (an envelope request, an owner-enable request, a spend
  proposal with its approval action, including a `needs_budget` proposal the moment a budget makes room), and every
  request waiting is checked once more when the owner sets or raises the limits (the sweep, at the next read or write). A
  request made while the limits were not in force is checked the first time they are. A request outside the limits
  is not checked again until the owner sets them again.
- **Inside: approved by the tracker, the same way as the owner's approval.** The same code path as
  `POST /api/actions/{id}/approve` (`app/logic/approvals.py`), with the same effects: the envelope is set, the trial's
  amount binds (and the owner gets the set-up task), the owner is turned on. The action records `approver: "limit"` and its
  `result` reads "approved under the owner's limit set <date> (<figures>)". It is posted to Discord once, as Gaffer · <Site>:
  "approved under your limit: ...", with a link to the Spend page; there is no separate "waiting for approval" post.
  The creating call answers `approved_under_limit: true` (the envelope request then `200`, the owner `PATCH` `200`).
- **Outside: it waits for the owner as before**, with the limit it exceeds: `limit_why` on the creating call, on proposed
  spend items, and on each `waiting_for_owner` entry; one more line on its Discord post ("Outside your limits: ...");
  and `GET /api/spend/limits` lists it under `outside`.
- **Never approved under the limits:** the portfolio caps, the limits themselves, resuming a paused item, marking a
  trial live (an approved trial still needs the owner to mark it live), level 2 (including an owner-enable request for an
  owner that was switched off at level 2: it would come back at level 2, so it waits for the owner), a higher stage, a later
  kill date, lifting a freeze, anything on a project whose `agent_mode` is `propose` or `off` when it is checked, an
  owner for a project that is not `live` or `building`, anything after `expires_on`, and anything while `SP_OWNER_KEY`
  is not configured.
- **Who can file a request.** Only the operator may request an envelope or enable a site owner. Trials may
  be proposed by Gaffer. The tracker checks delegated limits and the project's current status and agent mode.
  An envelope approved under those limits returns `200` and `approved_under_limit: true`.

`GET /api/spend/limits` answers:

```json
{
  "limits": {"site_budget_max_gbp": 60.0, "site_budgets_total_max_gbp": 200.0, "trial_max_gbp": 25.0,
             "owner_enable_max_stage": 1, "expires_on": "2027-01-31"},
  "active": true, "why_inactive": "", "expired": false,
  "summary": "site budgets up to £60.00 each, £200.00 in all; trials up to £25.00; owners up to stage 1; until 2027-01-31",
  "set_at": "2026-11-23T09:00:00Z", "set_by_action": 41, "narrowed_at": null, "cleared_at": null,
  "changed_by": "owner", "version": 1, "key_configured": true,
  "defaults": {"site_budget_max_gbp": 60.0, "site_budgets_total_max_gbp": 200.0, "trial_max_gbp": 25.0,
               "owner_enable_max_stage": 1, "expires_on": "2027-01-31"},
  "owner_budget_usd": 3, "site_budgets_total_gbp": 50.0, "portfolio_max_drawdown_gbp": 300.0,
  "approved": [{"kind": "trial", "ref": 7, "action_id": 44, "title": "Spend up to £20.00 with Google Ads ...",
                "status": "approved", "decided_at": "2026-11-23T09:05:00Z", "project": "pailpal",
                "project_name": "PailPal", "agent_name": "Gaffer · PailPal", "approved_gbp": 20.0,
                "link": "#/spend/7", "result": "**Approved:** approved under the owner's limit set 2026-11-23 (...)"}],
  "approved_trials_gbp": 20.0,
  "outside": [{"kind": "trial", "action_id": 45, "project": "minigame", "project_name": "Mini Game",
               "title": "Spend up to £40.00 ...", "author": "agent", "created_at": "...",
               "why": "its total of £40.00 is above your trial limit of £25.00"}],
  "waiting_for_owner": null,
  "never": ["the portfolio caps", "these limits", "..."]
}
```

The owner brief's `spend.limits` carries the limits in force (`active`, the five figures, `why_inactive` and a note),
so an owner knows what will be approved at once and what will wait for the owner (it sizes a trial to what it needs to
tell, never to fit a limit).

### Every spend is a trial

`POST /api/projects/{slug}/spend` takes:

| Field | |
|---|---|
| `kind` | `ads`, `listing`, `sponsorship`, `tool` or `other` |
| `vendor`, `what` | the platform, and what is bought |
| `amount_gbp` | the trial's total: what the owner approves, and the platform's own total budget |
| `daily_cap_gbp` | at most `amount_gbp` |
| `starts_on`, `ends_on` | the window: `ends_on` at most `starts_on` + 7 (`422` otherwise) |
| `hypothesis` | what we will learn |
| `metric` | `cost_per_signup`, `cost_per_checkout`, `cost_per_paid`, or `click_through` when nothing else is measured |
| `success_threshold` | the most £ per result for a win, or for `click_through` the least click-through rate in % |
| `stop_rule` | the stop rules, for example "stop if £20 is spent with no sign-up" |
| `creative` | `{"variants": [{"id": "A", "text": "..."}], "image": "what the image shows"}`: every ad copy variant exactly as it will run |
| `landing_url` | the page visitors land on; the server adds `utm_source=<platform>&utm_medium=paid&utm_campaign=trial-<item id>` (replacing any `utm_*`) and returns it as `tracked_url` |
| `targeting` | keywords, audience or placements |
| `platform` | optional: `utm_source` (made from the vendor when left out, `Google Ads` -> `google-ads`) |
| `mode` | `manual` (default: no ad platform is connected, so the owner sets it up and makes each change) or `api` |
| `business_case` | see below |
| `why`, `run_id`, `author` | optional |

`creative`, `landing_url` and `targeting` are required for `ads`, `listing` and `sponsorship` (they buy visits) and
may be left out for `tool` and `other`. A missing or wrong field is a `422` that names every one.

- **One open trial per site.** A proposal is a `409` while the site has another trial that waits for the owner, is
  approved, live, paused or stopping, or ran (was live, or spent anything) and has no review yet.
- **After approval** (mode `manual`) the owner gets a task with the set-up sheet: the platform's total budget = the
  approved amount, the daily cap, the start and end date, the tagged landing URL, the targeting and each variant.
  They set it up, then marks it live (`POST /api/spend/{id}/live`, the owner only, `202`).
- **During the week** the owner logs each change with `POST /api/spend/{id}/log`
  (`{"kind": "change", "change": ..., "target" or "split", "why"}`): `pause_variant` and `resume_variant` (an
  approved variant id), `pause_target` and `resume_target` (a keyword or placement in the approved targeting), or
  `shift_budget` (`split`: £ a day per approved variant, adding up to no more than the daily cap). Anything beyond
  the approval (new copy, new targeting, a higher cap) is a `409`: a new proposal. In `manual` mode each change is
  also a task for the owner (`task_for_owner`). A daily reading is `{"kind": "reading", "day", "impressions", "clicks",
  "visits", "signups", "checkouts", "paid", "note"}` (any of them; visits by the trial's UTM campaign). Pause,
  stop, actuals, approval, live and the review are logged too: each item's `log` lists the newest 30 entries.
- **The review** (`POST /api/spend/{id}/review`) is required to close a trial that ran, and is accepted on its
  last day (`ends_on`) or once it is stopped (`409` before). Body: `visits` (required), `impressions`, `clicks`,
  `signups`, `checkouts`, `paid` (null where not measured), `revenue_gbp` (taken so far), `verdict`
  (`win`/`loss`/`inconclusive`), `learnings`, `recommendation` (`stop`/`repeat`/`scale`; scaling is a new
  proposal). The server works out the cost per result against the threshold, compares plan with actual on every
  line (volumes scaled to what was actually spent) with the forecast error per line, the actual ROI and the
  projected lifetime ROI from actual conversion. The review is stored on the item (`review`, `review_md`), as an
  experiment (channel `paid`, status `done`), posted to Discord, and carried in the Monday message.
- `GET /api/spend/reviews?limit=10` lists the newest reviews across every site (site, platform, spend, cost per
  result, verdict, one-line learning). `GET /api/spend/calibration` gives, per line, the median of actual / plan
  over every reviewed trial with a sentence ("Past plans assumed 3.0x the visit to sign-up that happened (4
  trials)"). `owner_summary(conn, project)` in `app/logic/spend.py` is the short form for an owner brief: the
  figures, `live_trial` (with `due_daily`: the owner runs daily while a trial is live or its review is due, and
  `utm_campaign`), the last 10 `trial_reviews` and the `calibration` lines.

### The business case

`business_case` is required; the server checks it
and works out everything that follows, so the arithmetic the owner reads is never the proposer's own. Every number is a
figure: `{"value": 0.04, "basis": "measured", "source": "...", "dates": "..."}` or `{"value": 0.04, "basis":
"assumed", "reason": "..."}`. Rates are shares between 0 and 1.

| Key | |
|---|---|
| `revenue_model` | `paid` (customers pay) or `ads` (the site earns per visit) |
| `kind` | `return` (expected ROI above 0) or `learning` (expected ROI 0 or below); must match the worked-out ROI |
| `unlocks` | required for `learning`: the decision its result unlocks |
| `price_gbp`, `months_paid` (1 = one-off), `payment_fee_pct` | `paid`: the value of a customer |
| `revenue_per_1000_visits_gbp` | `ads`: measured from the tracker's revenue and analytics |
| `cost_per_visit_gbp` | always, with `source` naming the platform's own estimate |
| `visit_to_signup`, `signup_to_checkout`, `checkout_to_paid` | `paid` (optional for `ads`) |
| `best` | at least one of the figures above as it would be in the best case, each with its basis |
| `results_needed` | optional, default 5: results needed to judge the threshold |
| `small_trial_reason` | required when the trial is too small to tell |

Worked out and returned on the item (`business_case`) and shown as tables in the approval request: lifetime value
after fees (or value of a visit), expected visits, sign-ups, checkouts, paying customers, revenue within 90 days
and over a customer's lifetime, ROI = (lifetime revenue - spend) / spend, payback in months, break-even
conversion (visit to paid) and break-even cost per visit, the three cases (worst: the whole amount lost;
expected; best), and whether it is big enough to tell (the visits it buys against the visits needed to see
`results_needed` results at the threshold).

```text
GET /api/projects/pailpal/spend
```

Response `200` (one item shown, `plan_md` and `log` shortened):

```json
{
  "project": "pailpal",
  "name": "PailPal (UK)",
  "currency": "GBP",
  "envelope": {"launch_budget_gbp": 100.0, "max_drawdown_gbp": 60.0, "started_at": "2026-11-22T11:52:01Z",
               "changed_at": "2026-11-22T11:52:01Z"},
  "spent_gbp": 8.4,
  "committed_gbp": 26.6,
  "revenue_since_gbp": 0.0,
  "revenue_known": false,
  "revenue_counted": true,
  "revenue_why": "",
  "revenue_from": "2026-11-23",
  "revenue_to": "2026-11-21",
  "drawdown_gbp": 8.4,
  "headroom_gbp": 25.0,
  "headroom": {
    "gbp": 25.0,
    "binding": "max_drawdown",
    "binding_name": "the maximum drawdown",
    "terms": {"launch_budget": 65.0, "max_drawdown": 25.0, "portfolio_drawdown": 165.0, "portfolio_month": 115.0},
    "spending_on": true,
    "why": ""
  },
  "spending_on": true,
  "why_not": "",
  "frozen": false,
  "frozen_at": null,
  "frozen_why": "",
  "portfolio_frozen": false,
  "open_trial": {"id": 2, "status": "live", "vendor": "Google Ads", "platform": "google-ads",
                 "what": "Search ads, variant A only", "starts_on": "2026-11-22", "ends_on": "2026-11-29", "day": 1,
                 "approved_gbp": 35.0, "actual_gbp": 8.4, "daily_cap_gbp": 5.0, "metric": "cost_per_signup",
                 "success_threshold": 3.0, "stop_rule": "Stop at £15 with no sign-up",
                 "tracked_url": "https://pailpal.example/?utm_source=google-ads&utm_medium=paid&utm_campaign=trial-2",
                 "utm_campaign": "trial-2", "mode": "manual", "review_due": false, "due_daily": true},
  "items": [
    {
      "id": 2,
      "project": "pailpal",
      "kind": "ads",
      "vendor": "Google Ads",
      "what": "Search ads, variant A only",
      "status": "live",
      "amount_gbp": 35.0,
      "approved_gbp": 35.0,
      "actual_gbp": 8.4,
      "committed_gbp": 26.6,
      "over_gbp": 0.0,
      "starts_on": "2026-11-22",
      "ends_on": "2026-11-29",
      "metric": "cost_per_signup",
      "success_threshold": 3.0,
      "daily_cap_gbp": 5.0,
      "stop_rule": "Stop at £15 with no sign-up",
      "hypothesis": "Variant A alone gets sign-ups under £3",
      "platform": "google-ads",
      "creative": {"variants": [{"id": "A", "text": "Never miss bin day"}], "image": ""},
      "landing_url": "https://pailpal.example/",
      "tracked_url": "https://pailpal.example/?utm_source=google-ads&utm_medium=paid&utm_campaign=trial-2",
      "targeting": "bin day; UK",
      "mode": "manual",
      "business_case": {"revenue_model": "paid", "kind": "return", "expected": {"visits": 140.0, "roi": 2.64}},
      "plan_md": "**Hypothesis:** Variant A alone gets sign-ups under £3 ...",
      "why": "",
      "note": "",
      "action_id": 7,
      "author": "agent",
      "run_id": null,
      "approved_at": "2026-11-22T11:53:40Z",
      "rejected_at": null,
      "live_at": "2026-11-22T11:53:40Z",
      "needs_review": true,
      "review_due": false,
      "review": null,
      "reviewed_at": null,
      "review_md": "",
      "log": [{"id": 14, "item_id": 2, "kind": "reading", "what": "Reading for 2026-11-22: 33 visits, 2 signups",
               "why": "stop rule not met", "detail": {"day": "2026-11-22", "visits": 33, "signups": 2},
               "author": "agent", "run_id": null, "task_id": null, "created_at": "2026-11-22T11:53:41Z"}],
      "created_at": "2026-11-22T11:53:40Z",
      "updated_at": "2026-11-22T11:53:41Z"
    }
  ],
  "waiting_for_owner": [],
  "settings": {"portfolio_max_drawdown_gbp": 200.0, "portfolio_monthly_cap_gbp": 150.0, "changed_at": "2026-11-22T11:52:01Z"}
}
```

```text
POST /api/projects/pailpal/spend
```

```json
{"kind": "ads", "vendor": "Reddit", "what": "Promoted post", "amount_gbp": 500, "daily_cap_gbp": 80,
 "starts_on": "2026-11-24", "ends_on": "2026-11-30", "hypothesis": "...", "metric": "cost_per_signup",
 "success_threshold": 3, "stop_rule": "...", "creative": {"variants": [{"id": "A", "text": "..."}]},
 "landing_url": "https://pailpal.example/", "targeting": "r/unitedkingdom", "business_case": {"...": "..."}}
```

Response `201`, kept as `needs_budget` because it does not fit (abridged):

```json
{
  "item": {"id": 3, "status": "needs_budget", "amount_gbp": 500.0, "action_id": null, "needs_budget": true,
           "budget_short": [{"cap": "max_drawdown", "name": "the maximum drawdown", "left_gbp": 25.0,
                             "short_gbp": 475.0, "set": true,
                             "detail": "maximum drawdown £60.00, drawdown now £8.40, committed and not spent £26.60"}],
           "panel_id": null, "panel": null, "...": "..."},
  "action": null,
  "needs_budget": true,
  "why": "It waits for a budget: short by £475.00 under the maximum drawdown (maximum drawdown £60.00, drawdown now £8.40, committed and not spent £26.60).",
  "spend": {"...": "the project as above"}
}
```

With no envelope set it is kept the same way, short under every limit at £0 (`"detail": "not set (£0)"`); a frozen
site, or one with an open trial, answers `409`; an incomplete business case, `422` with `"this proposal cannot go
to the owner yet: business_case.price_gbp is missing (...); ..."`. A proposal that fits is `201` with `item`, `action`
(the approval action), `"needs_budget": false` and `spend` (the project as above). The
`202` answers carry `waiting_for_owner: true`, `change`, `action`, `note` and `spend`. `log` answers `201` with
`entry`, `task_for_owner`, `item` and `spend`; `review` answers `201` with `item`, `experiment` and `spend`.

## Model panel

The runner's `agent/panel.py` asks each engine it has a credential for (claude, codex, kimi, deepseek) the same
question, blind to the others, with the same data pack, and posts what they said; rules in `app/logic/panels.py`.
The tracker works out the combined figures itself, so the numbers the owner reads are never the proposer's own sums.

### `POST /api/panels`

```json
{"subject": "spend:12", "question": "What does £50 of search ads buy?", "project": "pailpal",
 "views": [{"engine": "claude", "model": "claude-opus-5-5", "role": "forecast",
            "lines": {"visits": {"low": 80, "expected": 100, "high": 150},
                      "signups": {"low": 5, "expected": 10, "high": 20}},
            "key_assumption": "20p a click", "would_change_mind": "a cost per click above 50p",
            "cost_usd": 0.04, "seconds": 21},
           {"engine": "deepseek", "role": "premortem", "why": "nobody searches for it", "lines": {...}}],
 "skipped": [{"engine": "kimi", "why": "no credential"}, "codex: timed out"],
 "data_pack": {"visitors_7d": 812}, "cost_usd": 0.11, "run_id": 7}
```

- `subject`: `spend:<id>`, `forecast:<slug>:<YYYY-MM>` or `decision:<slug>` (anything after the prefix of letters,
  digits, `_ . : -`). The project comes from `project`, or from the subject (the slug, or the spend item's site).
- A view: `engine` (required), `model`, `role` (`forecast`, default, also sent as `view`; or `premortem`: the one
  view asked to assume the plan failed, with its reason in `why` or `why_it_failed`), `lines` as an object (`{"visits": {...}}`) or a list (`[{"line": "visits", ...}]`), each with
  `low`, `expected`, `high` (numbers; sorted, with a note, when given out of order) and optionally its own
  `key_assumption` and `would_change_mind`; `key_assumption`, `would_change_mind`, `why`, `cost_usd`, `seconds` for
  the view. At most 12 views and 40 lines a view; a line's name is letters, digits, `_ . : -`. `skipped` takes
  objects or `"engine: why"` strings; `dropped` (views that timed out or answered with bad JSON) is listed with
  them as `"dropped: <why>"`. `cost_usd` is the sum of the views' costs when left out.
  Line figures and costs above 1,000,000,000,000 are refused (`422`).
- Unknown top-level fields are ignored (named in `ignored_fields`), so a newer runner's richer panel is still
  stored; `combined` and `diversity` sent by the runner are worked out again here (`recomputed`). Every problem with
  the views is named in one `422`.
- `201` with the panel: `id`, `subject`, `project`, `item_id`, `question`, `views`, `lines`, `combined`,
  `disagree` (the lines where models disagree), `diversity`, `engines`, `skipped`, `cost_usd`, `run_id`, `author`,
  `created_at`, `actuals`, `scores`, `scored_at`, `table_md` (the per-model table as the owner reads it).
- **Combined, per line,** from the forecast views (the pre-mortem is shown beside them, never mixed in): `median` of
  the expected figures, `low` and `high` the lowest and highest expected figure, `spread` = high / low (null when
  low is 0 or below while high is above it), `disagree` when two or more views gave the line and high / low is more
  than 3 (or low is 0 or below and high above it), `views` (how many), `range_low` and `range_high` (the widest of
  the views' own ranges) and `premortem` (the pre-mortem's expected figure).
- **Diversity** from the engines that answered: three or more different engines `high`, two `medium`, one (two
  models of the same engine) `low`.

### `GET /api/panels?subject=&project=&limit=20` and `GET /api/panels/{id}`

Newest first. `subject=spend:<id>` also finds the panel a spend proposal named in `panel_id`. One panel adds its
`data_pack`.

### `POST /api/panels/{id}/score`

`{"actuals": {"visits": 140, "signups": 3, "paid": null}, "evidence": "PostHog, trial-4, 23-29 Nov"}`: what
happened per line (null: not known yet), and where the figures came from (kept in `scores.evidence`). For each
view and each line with an actual, the error is the absolute log ratio `|ln(expected / actual)|` (0 is exact, 0.69
is out by a factor of 2); when either figure is 0, both get 1 added first (`smoothed: true`); a negative figure is
not scored. Actuals merge with earlier ones (a six-month forecast is scored six months on; the newest figure for a
line wins) and every view is scored again. The answer: the `panel` (with `scores`: per view `lines`, `scored_lines`,
`mean_error`, and the panel `median` scored the same way), `scored` and `unknown_lines` (names not on the panel).
`422` when no actual names a line on the panel.

### `GET /api/panels/track-record`

`engines`: per engine `mean_error` (over every scored line of its forecast views), `count` (lines) and `panels`,
most accurate first; `premortem` the same for the pre-mortem views; `panel_median` (the combined median scored the
same way); `panels_scored`; `how`. The owner brief carries it as `panel_track_record`.

## Claude Code sessions

Rules in `app/logic/sessions.py`; the skill's side in
`skills/sideproject/SKILL.md` ("Work one item with the owner").

**The link.** A task the owner owns in `now` or `next`, and an action waiting for their approval (not of kind `spend`), carry
`open_in_claude`:

```json
{"url": "sideprojects-item://open?kind=task&id=313",
 "plain_url": "claude-cli://open?cwd=%2FUsers%2Fyou%2Fdev%2Fpailpal%2Fpailpal&q=%2Fsideproject%20work%20task%20313",
 "cwd": "/Users/you/dev/pailpal/pailpal", "prompt": "/sideproject work task 313",
 "live": {"status": "idle", "remote_url": "https://claude.ai/code/session_01AbCd", "started_at": "2026-11-23T19:30:00Z",
          "seen_at": "2026-11-23T19:43:00Z", "stale": false}}
```

`url` names only the item. On the Mac the "Side Project Tracker Item" app (built by `tools/item-handler/build.sh`) hands it
to `skills/sideproject/scripts/item_open.py open-url`, which refuses anything but exactly
`sideprojects-item://open?kind=task|action&id=<n>`, asks `GET /api/sessions/brief` for the item and refuses it unless
it still carries `open_in_claude`, then starts the item's one Claude Code session in the herdr session
`sideprojects` (a workspace labelled `task-313 <title>` in `cwd`, an agent named `task-313`, Remote Control on,
`prompt` typed in and not sent) or, when it already runs, brings it forward in iTerm. Version 2, 23 Nov 2026 (the owner:
"i've updated some of the session stuff - want to copy the new code?").

`plain_url` is Claude Code's own deep link (the "Claude Code URL Handler" app): a one-off session in `cwd` with
`prompt` typed in, no herdr and no claude.ai link. The console shows it as a small "plain link" for when the Side
Projects Item app is missing.

Only a session that was really opened is logged as `opened`. The button itself logs nothing: `item_open.py` logs
`opened` (`where` `link`) when it starts the item's session, and nothing when it finds the session running and
brings it forward. A session lives for days, so a second press, even from a page loaded before the session started,
would otherwise be counted as a second session (with the real one left "unrecorded"). A click on the plain link,
which always starts a new one-off session, is logged by the console with the part of the page it was on. `cwd` is the project's `local_path` when that is an absolute path (or `~/...`) under
`SP_DEV_ROOT` (`/Users/you/dev` here) and not under any `SP_SESSION_EXCLUDE` folder (compared without case, after
resolving `..`); otherwise the tracker's folder, `SP_TRACKER_DIR`. `item_open.py` applies the same rule
again, also to where a symlink leads, and uses the tracker's folder when the project's is not on the Mac.

`live` is the item's running session as the Mac last reported it (`PUT /api/sessions/live`), or `null`: `status` is
herdr's (`idle` or `done`: waiting for the owner; `working`; `blocked`: Claude is asking something), `remote_url` is only
ever a `https://claude.ai/code/session_...` link (`''` until Claude shows it), `stale` is true when the Mac has not
reported for 15 minutes. A report older than 24 hours is not shown at all.

### `POST /api/sessions`

| Field | Type | Notes |
|---|---|---|
| `event` | string | `opened` (a session was opened: `item_open.py` when it starts the item's session, never when it brings a running one forward; or a click on the console's plain link), `started` or `ended` (the skill) |
| `kind` | string | `task` or `action` |
| `ref` | integer | The task's or action's id, 1 to 2^63-1; `422` when there is none. Its project is recorded from the item |
| `where` | string | `plan`, `project`, `owner`, `gaffer` (where the plain link was pressed), `link` (the Side Project Tracker Item app), `cli` (the skill, or `item_open.py` run by hand) or `''` |
| `needed` | string | `ended` only, required: `hands` (only the owner could physically do it), `secret` (a password, token or approval only they can give), `judgement` (a decision only they can make), `access` (the agent lacked a tool or permission it could be given), `agent` (an agent could have done it alone) |
| `outcome` | string | `ended` only, required: `done`, `partial` or `parked` |
| `minutes` | integer | `ended` only, 0-1440. Left out: from the item's latest press or start with no ending since, when that is under 12 hours back; else `null` |
| `note` | string | What happened, at most 2,000 characters |
| `fix` | string | Required for `access` and `agent`: what would let an agent do it next time (at most 500) |
| `fix_owner` | string | `owner` or `agent`: who the session-learning task is for. Left out: the owner when the fix names something only they can do ("the owner to ...", their key, account or phone, a password, a sign-in, Apple Developer, App Store Connect, the bank) or Gaffer is off on the project; otherwise Gaffer |

An `ended` event with `needed` `access` or `agent` files a task "Session learning: <fix>" on the item's project
(lane `next`, kind `ops`, priority 2), or reuses an open one with the same title; the answer's `learning_task` names
it, and the project's owner brief lists it under `session_learnings`. `needed`, `outcome`, `minutes`, `fix` and
`fix_owner` on an `opened` or `started` event are a `422`. `201` with the stored event:

```json
{"id": 4, "kind": "task", "ref": 313, "project_id": 2, "event": "ended", "at": "2026-11-23T10:31:00Z", "where": "cli",
 "needed": "access", "outcome": "parked", "minutes": 18, "note": "Needed Search Console data",
 "fix": "Give Gaffer read access to Search Console", "project": "pailpal", "project_name": "PailPal",
 "title": "Write the council page",
 "learning_task": {"id": 31, "title": "Session learning: Give Gaffer read access to Search Console", "lane": "next",
                   "owner": "agent"}}
```

### `PUT /api/sessions/live`

The Mac's whole list of running item sessions (`item_open.py`: after it opens or finishes one, and every 5 minutes
from a scheduled `item_open.py status`). It replaces the previous list for projects the caller can update.
Protected rows keep their original timestamps and disappear from view after 24 hours. A transferred item can
replace an expired row when its current project is writable. The tracker lists protected items in `dropped`
and clears omitted writable sessions even if every reported item is protected. A protected-only report
returns `403` when there is no writable session to clear. An empty list clears only writable sessions.

```json
{"sessions": [{"kind": "task", "ref": 313, "status": "idle", "remote_url": "https://claude.ai/code/session_01AbCd",
               "started_at": "2026-11-23T19:30:00Z"}]}
```

At most 100 sessions. `status` is `[a-z_]` up to 20 characters, `remote_url` a claude.ai session link or `''`,
`started_at` `YYYY-MM-DDTHH:MM:SSZ` or `''`; anything else is a `422` and nothing changes. A session for an item the
tracker does not have is dropped. `200`: `{"live": [...], "dropped": [{"kind": "task", "ref": 99999}]}`, `live` as in
`GET /api/sessions/live`. When herdr does not answer the Mac sends nothing, so the last list stands (shown as
`stale`).

### `GET /api/sessions/live?project=`

`{"live": [{"kind", "ref", "title", "project", "project_name", "status", "remote_url", "started_at", "seen_at",
"stale"}]}`, newest first; none older than 24 hours.

### `GET /api/sessions?project=&limit=50`

`{"sessions": [...]}`: events as above, newest first (`limit` 1-500).

### `GET /api/sessions/summary?project=`

The "Claude Code sessions with you" card on the Gaffer page. A press and a start on the same item within 12 hours are
one session; an ending closes the latest open session of its item. An ending with no open session that comes within
12 hours of the item's last ending (`sp work end` run again, or a queued one sent late) joins that session, and the
later ending is the one counted (with the earlier minutes when it has none); otherwise it stands alone. A session
belongs to the week it started in; weeks start on Monday 00:00 UTC. `fixes` lists one ending per session-learning
task, newest first.

```json
{"week_from": "2026-11-23", "last_week_from": "2026-11-16",
 "this_week": {"sessions": 2, "ended": 2, "minutes": 35, "avoidable": 1,
               "needed": {"hands": 0, "secret": 0, "judgement": 1, "access": 1, "agent": 0}},
 "last_week": {"sessions": 3, "ended": 3, "minutes": 70, "avoidable": 2, "needed": {"...": 0}},
 "recent": [{"kind": "task", "ref": 313, "title": "...", "project": "pailpal", "at": "...", "needed": "access",
             "outcome": "parked", "minutes": 18, "note": "...", "open": false}],
 "fixes": [{"kind": "task", "ref": 313, "title": "...", "project": "pailpal", "at": "...", "needed": "access",
            "fix": "...", "learning_task": {"id": 31, "title": "...", "lane": "next", "owner": "agent"}}],
 "learning_tasks_open": [{"id": 31, "title": "Session learning: ...", "lane": "next", "owner": "agent",
                          "project": "pailpal", "project_name": "PailPal", "created_at": "..."}],
 "unrecorded": [{"kind": "action", "ref": 57, "title": "...", "project": "termtally", "at": "..."}],
 "live": [{"kind": "task", "ref": 313, "title": "...", "project": "pailpal", "status": "idle",
           "remote_url": "https://claude.ai/code/session_01AbCd", "...": "as GET /api/sessions/live"}],
 "labels": {"hands": "only the owner could physically do it", "...": "..."}}
```

`live`: the sessions running on the Mac now (the card's "Running now"), whether or not their item still waits for the owner.

`unrecorded`: this week's sessions with no ending after 12 hours (a session nobody recorded cannot teach anything).

### `GET /api/sessions/brief?kind=task&ref=313`

`can_log` says whether the current credential may record session events. When false, `sp work start` prints
a read-only brief and skips logging. Only the operator can log work on that protected project.

What `sp work start` prints: `item` (the task or action as stored, with its effective `risk`), `project` (slug, name,
url, repo, local_path, agent_mode, status; `null` for a portfolio-wide item), `folder`, `open_in_claude`, `charter`
(`buyer`, `goal`, `channel`: the charter's sections of those names, or `Buyer: ...` lines, each cut to 700 characters;
`path`, `present`), `latest_run` (Gaffer's latest owner run for the project, else its latest run that logged an action
there), `notes` and `related_actions` (the project's notes and actions that name the item, "task 313" or "task #313"),
`owner_request` (for an owner request: `field` and `value`), `earlier_sessions` (its last 5 endings), `waits_on` (one
line), `live` (its running session, as above, even when it no longer carries a link), `needed_choices` and `end` (the
command that records the session). `404` when there is no such item. `item_open.py` opens a session only for an item
whose brief carries `open_in_claude`.

## Demand radar

Fit with the existing portfolio is a small bonus in the score, never a filter. Code: `app/logic/radar.py` (signals,
opportunities, the score), `app/logic/radar_tests.py` (validation tests), `app/logic/radar_import.py` (Keyword
Planner), `app/collectors/radar.py` (the sources).

### The sources

Each live source is a collector of its own (`radar_<name>`, on the Sources page), looked at every 3 hours and
collecting once a week, on the first look from Monday 00:00 UTC, so the radar pass at 06:30 reads a fresh week.
data.gov.uk collects daily because its list only runs by most recent. Every source reads `robots.txt` first and
obeys it (with `*` and `$` patterns, RFC 9309): a disallowed path makes the source "not connected" with the step that
would connect it; a `robots.txt` that does not answer fails the run. No login, no bot-wall evasion, the app's
generic User-Agent, a pause between requests. Only titles, links, counts and short excerpts are kept, with anything
that looks like an email address, a handle, a Reddit user or a phone number taken out, and no author fields.

| Source | Collector | What | Status on 24 Nov 2026, from a test run |
|---|---|---|---|
| Own Search Console | `radar_gsc` | The queries our sites are shown for and rank 5th or worse on (or have no page for), clustered into themes. Reads what the `gsc` collector stored (which now also keeps `query_weak`, the 60 most shown such queries) | Connected: 8 themes from PailPal's queries |
| Hacker News | `radar_hn` | "Is there a tool", "I'd pay", "wish there was", "Ask HN: alternative" in the last 7 days (Algolia's API) | Connected: 30 asks from 13 searches |
| Reddit | `radar_reddit` | Public search of a list of subreddits (setting `radar_reddit_subreddits`) | Not connected: reddit.com's `robots.txt` disallows everything (`User-agent: *`, `Disallow: /`) |
| GOV.UK | `radar_govuk` | Open consultations, and announcements and guidance that create a deadline or a duty, published in the last 7 days (the search API) | Connected: 38 items from 11 searches |
| data.gov.uk | `radar_datagovuk` | Datasets most recently published or updated, at most 3 per publisher (www.data.gov.uk's search: the CKAN API moved to ckan.publishing.service.gov.uk, whose `robots.txt` disallows everything) | Connected: 14 datasets from 9 publishers |
| App Store | `radar_appstore` | Rivals' 1 and 2 star reviews for a list of terms (setting `radar_appstore_terms`), from the iTunes Search API and the review feed | Not connected: itunes.apple.com's `robots.txt` disallows `/search*` and `/*/rss/*` |
| Wikipedia | `radar_wikipedia` | The interest trend of each open opportunity's `wiki_article`: 24 months of views, the change on a year ago, the month it peaks | Connected: measured "Waste collection" |
| Keyword Planner | (upload) | Volume, cost per click and year-on-year change per keyword, from a CSV export | Connected once a file is uploaded |
| Google Trends API, SerpApi, DataForSEO, Product Hunt | | Pluggable | Not connected: each needs an application, a paid key or a developer token; the step is on the Sources page |

What each source returned on its live run is recorded in `tests/fixtures/radar/` (titles and links only) and the
tests replay it.

### Opportunities and the score

The runner's Monday pass (as Gaffer) reads the week's signals, clusters them into opportunities and sends the set.
Each opportunity has a `key` (stable across weeks), `name`, `who`, `summary`, `why_now`, `keywords` (search phrases,
matched against Keyword Planner rows), `wiki_article`, `evidence` (`[{title, url}]`), `signal_ids` and `parts`.

The score has six parts, each `{"value": 0-5 or null, "evidence"}`. A value needs its evidence; `null` means unknown
and is shown as unknown, never filled in.

| Part | Weight | Measured by the tracker when it can |
|---|---|---|
| `demand` (volume) | 3 | Keyword Planner: the matching keywords' monthly searches (the low end of a range): 50, 500, 2,000, 10,000, 50,000 are levels 1 to 5 |
| `growth` (or a seasonal window) | 2 | The strongest of: a dated GOV.UK deadline behind it (`date_mentioned` 0-6 months ahead 5, 6-12 months 4, 12-24 months 3; past, further or unparseable none); Keyword Planner's YoY change; Wikipedia (the last three months against the same three a year before: -30%, -10%, +5%, +20%, +50% are levels 1 to 5, plus 1 when the article peaks now or within three months). Each is kept in `sources`; none lowers another, nor lowers the pass's own reasoned value (kept as `radar` in `sources`, with `measured` null, when it is the highest) |
| `money` (cost per click, B2B, "I'd pay") | 3 | Keyword Planner: the highest top-of-page bid (£0.01, £0.50, £1, £2, £4) |
| `weakness` of what ranks now | 2 | |
| `test_cost` (5 = a landing page and a search ad can test it) | 2 | |
| `fit` with the owner's data or audiences | 1 | |

A measured figure replaces the pass's judgement for that part, and the pass's is kept beside it (`said`).
`score` (out of 100) counts what the evidence proves: an unknown part adds nothing. `ceiling` is what it would be if
every unknown part turned out 5. Opportunities rank by `expected`, the midpoint of the two, then by `measured` (how
many of demand, growth, money and weakness have a measurement), then score, then the pass's own order. Each lane
ranks on its own: the week's eight are the top 3 `modify` and the top 5 `new` among this week's open and watched ones.

States: `open`, `watching`, `testing`, `handed` (Hand to <Site>), `dismissed` (with a reason), `passed` (its test met
the bar), `killed` (its test did not). `testing`, `handed`, `dismissed`, `passed` and `killed` are never put back by a
later pass, under the same key or the same name; the owner can reopen a dismissed or killed one.

### `PUT /api/demand/opportunities`

```bash
curl -X PUT https://sideprojects.labs.example/api/demand/opportunities -H 'Content-Type: application/json' -d '{
  "run_id": 812,
  "opportunities": [{
    "key": "garden-waste-collection-dates", "name": "Garden waste collection dates",
    "who": "Households with a garden bin subscription", "why_now": "Renewals open in February",
    "keywords": ["garden waste collection"], "wiki_article": "Waste collection", "signal_ids": [3],
    "evidence": [{"title": "Search Console: waste collection dates", "url": "https://pailpal.example/"}],
    "parts": {"demand": {"value": 4, "evidence": "3,571 impressions in 30 days at position 7"},
              "money": {"value": null, "evidence": ""},
              "test_cost": {"value": 5, "evidence": "a landing page and a search ad"}}}]}'
```

```json
{"week": "2026-11-23", "ids": [1], "created": 1, "updated": 0, "unchanged": 0, "skipped": [],
 "unknown_signal_ids": [],
 "top": [{"id": 1, "key": "garden-waste-collection-dates", "name": "Garden waste collection dates", "score": 34,
          "ceiling": 95, "panel_id": null}]}
```

The same set again answers `"created": 0, "unchanged": 1`. `422` names every bad field
(`opportunities[0].parts.demand.value: 0 to 5, or null when nothing backs it`).

### `POST /api/demand/opportunities/{id}/panel`

The runner asks the model panel (agent/panel.py) about each of the top five: "could this make GBP 500 a month within
6 months", low / expected / high with assumptions. It stores the panel with `POST /api/panels` (subject
`demand:<key>`) and attaches it here with `{"panel_id": 7}`. A panel whose subject is not `demand:<this opportunity's
key>` is refused (`409`), so a spend or forecast panel is never shown as an opportunity's range. Keys are at most 63
characters (the runner's panel subject allows no more). The Demand page shows each line's expected figure and range,
the diversity (how many different engines answered) and the assumptions.

### Validation tests

`POST /api/demand/opportunities/{id}/test` requires operator access (`403` for Gaffer, as for reopening), so neither the radar pass nor Gaffer can start a test, and nothing about money follows from a
radar write. Body optional: `hypothesis`, `bar_signup_pct`, `bar_preorders`, `days`. It makes:

- a test: the hypothesis, the bar (the default: 3% of visitors join the waiting list, or one pre-order), 7 days,
  status `building`, `author` `owner`;
- an idea project (kind and status `idea`, family "Demand tests", tag `demand-radar`, agent mode `propose`), its slug
  the opportunity's key (never an existing project's);
- a task on it for the owner, in Now: "Build the validation page for <need>", whose detail is the page's brief. It carries
  `open_in_claude`, so the console shows Open in Claude Code.

The page (a waiting list; a pre-order link only once the owner sets a price) is built in that session, on a host of its
own with the shared loader, its form sending `hl.track('signup')` (a paid pre-order sends `hl.track('paid')`). When it
is live, `PATCH /api/demand/tests/{id}` with `page_url` and `started_on`:

- `page_url`'s host is attached to the idea project (and becomes its `url` when it has none), so the `posthog` and
  `funnel` collectors count the page's visitors and events under it. `422` for a host the tracker cannot count (not
  public); `409` for another project's host (a path on an existing site could not be told apart from it);
- `started_on` makes it `running` and sets `ends_on` (`started_on` + `days`). It is today or later, at most 30 days
  ahead; only the operator sets an earlier day (`422` otherwise), so a test is never backdated to be
  reviewed at once.

On a `propose` project Gaffer submits exactly those two fields together. The response is `202` with an
`action_id`. A new proposal is announced on Discord like any other. A retry is not. The operator approves or rejects the immutable `demand_start` action on the Gaffer page.
Until approval, the host stays unattached and the test stays `building`. Approval checks the host, date and
project permissions again. If the date has passed, reject the proposal and submit a fresh one or set the
date directly as operator. Identical retries return the same ID. A different pending start returns `409`.
Changes to the test supersede a pending start.

Each test carries `measured`, what the tracker counted for the page from `started_on` to the day before `ends_on`, cut
at the last complete day of traffic (`null` before the page is live or before its first day is complete):

```json
{"from": "2026-11-25", "to": "2026-12-01", "days": 7, "complete": true, "visits": 210, "signups": 7,
 "preorders": null, "hosts": ["garden-dates.example.org"], "missing": ""}
```

`visits` are the page's visitors day by day, summed (as `visitors_7d` everywhere); `signups` its `signup` events;
`preorders` its `paid` events, only once the owner has set a price. A figure that was not measured is `null`, never 0, and
`missing` says why: sign-ups count from the first day the page ever sent a `signup` event (as on the funnel), so the
brief has the session check one arrives the day before the test starts.

A £25 trial for it goes through the spend path (`POST /api/projects/{idea slug}/spend`: the business case); the
idea project is `propose`, so the trial waits for the owner's approval and is never approved under their delegated limits.
The test shows that trial's status, and says so when it waits because the portfolio has no room. While a test the owner
started is open (`building` or `running`) its idea project is in Gaffer's scope even when the scope is `earning`,
so the trial can be proposed before the owner chooses a revenue model. A trial they approved keeps it in scope after
the test closes, until the trial is reviewed.

`POST /api/demand/tests/{id}/review` on or after `ends_on`:

```json
{"verdict": "kill", "why": "1% joined against a bar of 3%; the search ad's clicks were cheap but nobody wanted dates by email",
 "visits": 400, "signups": 4, "preorders": null, "cost_gbp": 25}
```

`visits`, `signups` and `preorders` may be left out: the tracker takes its `measured` figures (`422` when a figure was
neither sent nor measured). It works out `signup_pct`, `cost_per_signup_gbp` and `bar_met`, and records whether the
figures were the `measured` ones or `given`, beside what it measured. `build` needs the bar met (`409` otherwise) and,
when only the sign-up rate meets it, at least 100 visitors, until the test has been extended twice (the owner, from the
console, may pass it on fewer). `kill` makes the opportunity `killed` for good (the owner can reopen it); `extend` runs it
another `days`, at most twice. The credential determines the author. In tokenless mode a claim of `owner` from outside the console is recorded as `api`. The review is written into the test (`reviews`), the opportunity (`outcome`, and `reason` and `decided_by`
for a verdict) and a note on the idea project.

For Gaffer on a `propose` project, a valid review returns `202` with `action_id` and `verdict`. The test stays
running. The operator can approve or reject the `demand_review` action on the Gaffer page. Approval records
the review and completes the action in the same transaction. Rejection leaves the test unchanged. Retrying the
same proposal returns its action ID. A different proposal while one is pending returns `409`. Changing the
test or filing a direct review supersedes the pending action. A switched-off project blocks both submission by
Gaffer and approval of an outstanding proposal.

`review_request` gives the action ID (`action_id`) and status (`proposed` or `rejected`) for the current
terms, or `null`. The runner skips pending and rejected requests. A change to the test clears that reference,
so the next pass can propose a fresh verdict even if `ends_on` stayed the same.

### `POST /api/demand/import`

The Demand page reads the file in the browser (Keyword Planner's export is UTF-16, tab-separated, with two title
lines before the header) and sends its text: `{"csv": "...", "filename": "Keyword Stats 2026-11-24.csv"}`. Columns
are matched by name: Keyword, Avg. monthly searches (a range such as `1K – 10K` keeps both ends), Competition, Top of
page bid (low range), Top of page bid (high range), and when present Currency, Three month change, YoY change and the
monthly `Searches: <Mon YYYY>` columns. Each keyword is stored as a `keyword_planner` signal (a later import updates
it).

```json
{"at": "2026-11-24T11:02:10Z", "filename": "Keyword Stats.csv", "keywords": 3, "new": 3, "updated": 0, "matched": 1,
 "by": "owner", "problems": [], "opportunities": [{"id": 1, "name": "Garden waste collection dates", "keywords": 2,
 "searches": 13000.0}]}
```

### Part 2: two lanes, fair ranking and the brief

Code: `app/logic/radar.py` (lanes, ranking, growth), `app/logic/radar_briefs.py` (the brief, Hand to, the outcome),
`app/logic/radar_tests.py` (the validation spec in the page task, Plan the build).

**Lanes.** `lane` is `modify` (a live project already serves the need: `target_project` is its slug) or `new` (a
separate product). The weekly set may send both; the tracker checks them (`422` naming the item when `modify` names
no project, an unknown one, or one that is not `live`) and, when they are left out, defaults them: `modify` for the
project when every Search Console signal behind the opportunity comes from that one live project's hosts, else
`new`. A `target_project` sent without a lane means `modify`. An opportunity stored before lanes shows the default.

**The score line.** `expected 45 (proven 26, could reach 65)`: `expected`, `score`, `ceiling`, with `confidence`
(`low` for 0-1 measured parts, `medium` 2-3, `high` 4).

**The brief.** `opportunity_briefs` keeps every version (`version`, `lane`, `target_project_id`, `body`, `markdown`,
`engine`, `cost_usd`, `run_id`, `basis`, `created_at`). The runner writes one for each of the eight when there is
none and again when `brief_due` (the opportunity's lane, target or evidence changed since the newest one: `basis`).
Cite with `s<signal id>` or `e<n>` (the opportunity's n-th evidence link), or the link itself.

| Lane | The model sends | The tracker fills |
|---|---|---|
| `modify` | `change` (1-3 sentences), `pages` (`[{kind, path, what}]`, `kind` `improve` or `add`), `effort.size` (S, M, L) and `why`, `risks`, `claims` (`[{text, cites}]`, optional) | `target`; `queries` (each Search Console theme behind it on the target's hosts: impressions, clicks, position, `no_page`, example queries, its cite); `expected_gain` (clicks a month if the existing pages move from their position now to 3: impressions a month x (the click-through at 3 - at its position now), from the stated table; the revenue that implies at the project's own revenue per visit; `line` says it in words); `project_28d` (visits, revenue, revenue per visit); `effort.who` (Gaffer · <Site> when its owner is on, else a session with the owner); `measure` (clicks before, and after 4 weeks); `existing_pages` (what the site had when the brief was checked); each page item's `existing_pages` and `pattern` when its path names pages the site has |
| `new` | `product`, `who_pays` (`{who, why, cites}`), `mvp` (3-6), `not_in_v1`, `data_sources` (`[{name, url, what}]`, the url from the evidence), `rivals` (`[{name, fails_at, cites}]`), `money` (`model`: subscription, one-off, lead fee or ads; `price_range`), `channel` (`first`, 5-10 `keywords`), `domain_ideas` (2-3), `effort` (`build_days`, `token_cost_usd`), `risks`, `kill_rule`, `validation` (`headline`, `subhead`, 3 `bullets`, `cta`, `question`, `trial.keywords`, two `trial.ads`) | `validation.bar` (the default), `validation.trial.budget_gbp` (25), `money.note` ("suggestion: prices are the owner's"), each domain idea marked `unchecked`. The panel's range is shown beside the brief, not in it |

The click-through table: 1 27.6%, 2 15.8%, 3 11%, 4 8.4%, 5 6.3%, 6 4.9%, 7 3.9%, 8 3.3%, 9 2.7%, 10 2.4%, 11-20 1%,
21+ 0.3% (a typical organic curve; an assumption, stated in every brief). When a theme has no impressions or no
average position, its gain is `null` (not worked out, never 0), and so is `expected_gain.clicks_month` when no theme
has one; the markdown then says why.

No invented numbers: a figure anywhere in the brief's text (`change`, `pages[].what`, `effort.why`, a claim,
`who_pays`, a rival, a risk, `product`, `mvp[].why`, `not_in_v1`, `channel.first`, `kill_rule`, `money.why` and the
validation copy) must be in the sources it cites (or, for a field without citations, any source behind the
opportunity) or in the tracker's own figures. The pool is only what can be cited: each signal's title, excerpt, count
and figures, each evidence link's title, and what the tracker measured (the queries' impressions, clicks and positions,
the gain, the target's visits and revenue; the bar, the trial and the panel's range; the score parts it measured). It
leaves out the dates of its windows and the click-through table. A figure rounded to 1-3 significant digits counts
when it is within 10% of the one it rounds (5,400 may be "5,000"; 1,600 is never "2,000"), a whole number up to 10
always does, and a date counts only by its year ("1 April 2027" needs 2027 in a source; "6 April" and "06:30" are not
figures). `money.why` may restate the suggested price range and `effort.why` the build days and token cost. Not
checked: `price_range` (a suggestion), the keywords, the page paths, the domain ideas and the waiting-list question.

No outside links: a link in the brief's text (bare, or as a Markdown link) must be one of the opportunity's signal or
evidence links, or for a change a page on the target project's own hosts. Signals are internet text, and the brief
becomes a task an agent works and a page the owner clicks.

```bash
curl -X POST https://sideprojects.labs.example/api/demand/opportunities/12/brief -H 'Content-Type: application/json' \
  -d '{"engine": "claude", "cost_usd": 0.22, "run_id": 812, "body": {
        "change": "Make each council garden-waste page answer the date question first, so it ranks and converts.",
        "pages": [{"kind": "improve", "path": "/garden-waste/{slug}",
                   "what": "next garden-waste date in the title and first line, the sign-up prompt beside it"}],
        "effort": {"size": "S", "why": "built from the council data the site has"},
        "risks": ["Councils publish dates late"],
        "claims": [{"text": "Shown 5,400 times a month at position 8.2", "cites": ["s41"]}]}}'
```

A refusal lists every reason:

```json
{"detail": ["mvp: 3 to 6 features (got 1)", "kill_rule: required",
            "claims[0].cites: 's999' is not a signal or an evidence link behind this opportunity",
            "who_pays.why: 2,000 is in none of the sources it cites nor the tracker's figures (no invented numbers: cite where it comes from, or leave it out)"]}
```

**What the site already has**. Code: `app/logic/radar_pages.py`. For a change, the pack's
`measured.existing_pages` is the target project's live pages, read from each of its hosts' public `/sitemap.xml`
(else the sitemaps its robots.txt lists), sitemap indexes followed on its own hosts only, at most 50,000 pages, with the
app's generic User-Agent, kept per host for a day (one that could not be read is tried again after an hour). It never
fails the pack: `status` is `read`, `no_sitemap` (the site publishes none) or `failed` (it did not answer), with a
`note`. Pages are grouped by path pattern: a segment with many values under one parent is `{slug}`
(`/garden-waste/{slug}`: one page per council), a section with many pages of its own keeps its name
(`/bin-collection/place/{slug}`). `patterns` are those whose path words are words of the opportunity's name, keywords
or Search Console themes (a word on fewer of the site's pages counts for more; a pattern counts by the share of its
pages that match), each with `pages` (all of that pattern), `relevant_pages`, the matched `words` and examples (30 at
most between them); `site_patterns` lists every pattern on the site with its count (40 at most).

```json
{"status": "read", "note": "3,372 pages read from the sitemap of pailpal.example", "base": "https://www.pailpal.example",
 "pages": 3372, "relevant_pages": 2624,
 "patterns": [{"pattern": "/garden-waste/{slug}", "pages": 99, "relevant_pages": 99,
               "words": ["council", "garden", "waste"], "examples": ["/garden-waste/aberdeen-city-council"]}],
 "site_patterns": [{"pattern": "/bin-collection/postcode/{slug}", "pages": 1252}, {"pattern": "/garden-waste/{slug}", "pages": 99}]}
```

Each page item's `kind` is `improve` (a page the site has) or `add` (one it has not), and its `path` a path on the
site starting with `/` (a placeholder `{council}`, `:council`, `[council]` or `*` stands for any one segment). With the
sitemap read, the check refuses an `add` whose path names pages that exist and an `improve` whose path names none. When
every Search Console query behind the change already reaches the site (each says `no_page: false`), an `add` stands
only when its path is genuinely absent from a sitemap that was read, and at least one item must be an `improve`: the
change is then about making the pages that rank rank and convert (titles and descriptions for the queries, the answer
on the page, internal links, structured data, speed, the sign-up prompt).

```json
{"detail": ["pages[0]: /garden-waste/{council} already exists on PailPal (/garden-waste/{slug}: 99 pages, e.g. /garden-waste/aberdeen-city-council): never propose a page that exists; make it kind \"improve\" and say how to make those pages rank and convert better"]}
```

A change brief whose body has no `existing_pages` (written before 25 Nov 2026), or one written while the site's
sitemap could not be read (`status: failed`), is `brief_due`, with `brief_due_why` saying so: the runner writes it again
at its next hourly tick, and Hand to waits for it.

**Hand to <Site>** (`POST .../hand`, operator only) makes a task in Now on the target project ("From the demand radar:
<need>", kind `growth`, the brief's markdown as its detail), owned by `agent` when the project's owner is on (it
appears in the owner brief's `assigned`, which Gaffer · <Site> works first) or by `owner` when it is not (with Open in
Claude Code). The opportunity becomes `handed`; `handoff` keeps the task, who it went to, and the clicks for the
brief's queries at that moment (from the stored Search Console queries, else the brief's figure). Only the brief
written for the opportunity's target and evidence as they are now is handed: `409` when the newest brief names another
site or `brief_due` is true (Gaffer writes a new one on its next hourly tick), and the Demand page disables the button
then. An opportunity stored before lanes is saved with the lane and target it was handed under. Four weeks after the
task is done (`handoff.outcome_due_on`), the radar pass sends `POST .../outcome`, once (`409` after); the outcome line
goes into the opportunity and a review note on the project (the agent's, unless the owner wrote it from the console), and
The owner brief's `radar_outcomes` carries it.

**Plan the build** (`POST /api/demand/tests/{id}/plan`, operator only) after a test's verdict is `build`: one task per
MVP feature (`Build: <feature>`, the owner's, the first in Now and the rest in Next, each with the product, the feature's
why, what is not in v1 and the data sources), and the idea project's status becomes `building`.

## Tills and the demand list

Two collectors feed these, and neither needs a table: what they find is kept in the `settings` table
(`till_state`, `till_alerted`, `demand_lists`).

- **`till`** (daily) walks each earning product's payment path without paying. The catalogue, with the reason for
  every request, is `app/logic/tills.py`: a page must answer 200 and show its buy control (for a single-page app,
  one of its own scripts must call the checkout endpoint); every Stripe payment link on it must answer 200; and
  each POST is one the product's code refuses after its origin or CSRF check and before Stripe (an unknown
  household, a made-up API key, no sign-in, an empty form field, an unsigned webhook event). A product that fails
  is walked once more after 20 seconds before it counts as broken. States: `ok`, `closed` (the product says it is
  not on sale yet) and `broken`. Discord hears once when a till breaks and once when it is no longer broken.
  TermTally's `POST /developers/checkout` is never requested: it creates a Stripe session and emails the owner.
- **`demand`** looks every 3 hours and searches once a week, on the first look on or after Monday 00:00 UTC.
  Each phrase in `app/logic/demand.py` is searched (quoted) on Hacker News through Algolia's free API over the
  last 7 days; a hit counts when the phrase is in its own words and it reads like a request. The best few per
  product (one per thread) go to the Ask page's model chain (`SP_CHAT_PROVIDERS`, no tools), which keeps at most
  five, gives a one-line reason and drafts a reply that names a product only where it truly answers. With no
  model answering, the strongest requests are kept with a template draft and `drafted_by: "template"`.

Both appear in `GET /api/review/weekly` (`tills`, `demand`) and in the Monday message
(`POST /api/review/weekly/send`): one line for the tills and up to five lines for the threads, cut to fit before
the link.

### `GET /api/tills`

```text
GET /api/tills
```

Response `200` (`products` has one entry per product, in the shape below):

```json
{
  "products": ["..."],
  "counts": {"ok": 6, "closed": 0, "broken": 2, "unchecked": 0},
  "checked_at": "2026-11-22T01:39:34Z",
  "every_hours": 24
}
```

### `GET /api/tills/{slug}`

The same entry is the project page's `till` (`null` for a project with no till).

```text
GET /api/tills/shedwise
```

Response `200`:

```json
{
  "slug": "shedwise",
  "name": "Shedwise",
  "price": "Premium and Enterprise tiers",
  "page": "https://shedwise.example/pricing",
  "project_name": "Shedwise",
  "archived": false,
  "state": "broken",
  "state_word": "Broken",
  "checked_at": "2026-11-22T01:39:34Z",
  "since": "2026-11-22T01:35:08Z",
  "last_ok_at": null,
  "problems": [
    "Stripe webhook refuses an unsigned event: answered 503, expected 400 (503 means the webhook's signing secret is not set, so a payment would not unlock anything)"
  ],
  "problems_short": [
    "Stripe webhook refuses an unsigned event: answered 503, expected 400"
  ],
  "checks": [
    {
      "name": "Pricing page and its upgrade button",
      "method": "GET",
      "url": "https://shedwise.example/pricing",
      "expects": "it answers 200; shows “Upgrade to Premium”; any Stripe payment link on it answers 200",
      "hint": "",
      "ok": true,
      "closed": false,
      "status": 200,
      "detail": "answered 200",
      "ms": 18
    },
    {
      "name": "Checkout asks for a sign-in before Stripe",
      "method": "POST",
      "url": "https://shedwise.example/api/billing/checkout",
      "expects": "the POST is refused with 401",
      "hint": "",
      "ok": true,
      "closed": false,
      "status": 401,
      "detail": "answered 401",
      "ms": 6
    },
    {
      "name": "Stripe webhook refuses an unsigned event",
      "method": "POST",
      "url": "https://shedwise.example/api/webhooks/stripe",
      "expects": "the POST is refused with 400",
      "hint": "503 means the webhook's signing secret is not set, so a payment would not unlock anything",
      "ok": false,
      "closed": false,
      "status": 503,
      "detail": "answered 503, expected 400",
      "ms": 6
    }
  ]
}
```

`ok`, `status`, `detail` and `ms` are `null` for a check that has not run yet.

```text
GET /api/tills/minigame
```

Response `404`:

```json
{
  "detail": "'minigame' has no till in the catalogue"
}
```

### `GET /api/demand`

```text
GET /api/demand
```

Response `200` (one item and one topic shown; `earlier` holds up to seven older lists in the same shape):

```json
{
  "current": {
    "week": "2026-11-16",
    "built_at": "2026-11-22T01:39:34Z",
    "window": {"from": "2026-11-15", "to": "2026-11-22"},
    "searches": 50,
    "candidates": 24,
    "shortlisted": 10,
    "drafted_by": "template",
    "items": [
      {
        "id": "50546482",
        "url": "https://news.ycombinator.com/item?id=50546482",
        "kind": "story",
        "title": "Ask HN: Are you sick of buying domains",
        "story_title": "",
        "story_url": "https://news.ycombinator.com/item?id=50546482",
        "text": "I've always had a wee domain habit. Over the past 25 years, I might think of some whacky idea late at night and register the domain to later try and build a pro…",
        "created_at": "2026-11-18T14:05:47Z",
        "points": 2,
        "num_comments": 3,
        "product": "namenursery",
        "product_name": "Name Nursery",
        "matched": "domain names",
        "score": 6,
        "reason": "Reads like a request and mentions “domain names” (Name Nursery).",
        "reply": "Check the renewal price as well as the first year's: many cheap or premium names renew at several times the headline price.\n\nI built Name Nursery, which turns an idea into available names plus a one-page site in a couple of minutes: https://namenursery.example",
        "mentions_product": true
      }
    ],
    "problems": ["no model is configured (SP_CHAT_PROVIDERS)"],
    "seconds": 21.3
  },
  "earlier": [],
  "this_week": "2026-11-16",
  "topics": [
    {
      "slug": "catchment-compass",
      "product": "Catchment Compass",
      "url": "https://www.catchmentcompass.example",
      "sells": "UK school catchments and admissions: the published cut-off distances, nearby schools and a guide to the chance of a place, free for parents; a £29 a month schools widget for estate agents' listings",
      "phrases": ["catchment", "school admissions", "school admission", "school places", "school place", "school applications", "Ofsted"]
    }
  ],
  "window_days": 7,
  "keep": 5
}
```

`current` is `null` before the first search. That example was made on a machine with no model configured, so its
draft is the template; with a model configured the drafts come from the Ask page's model.

### `POST /api/demand/refresh`

Searches again now (about 50 searches and one model call, up to a minute) and answers like `GET /api/demand`
plus `"made": true`. `503` with the reason when Hacker News's search does not answer at all.

## Sources and collectors

### `GET /api/sources`

```text
GET /api/sources
```

Response `200`:

```json
{
  "now": "2026-11-20T09:51:40Z",
  "scheduler_on": false,
  "collectors": [
    {
      "name": "pulse",
      "what": "Visitors, views, stars and revenue from daily stats files (optional)",
      "registered": true,
      "running": false,
      "every_minutes": 30,
      "last_run": {
        "id": 1,
        "started_at": "2026-11-20T09:51:40Z",
        "finished_at": "2026-11-20T09:51:40Z",
        "ok": true,
        "summary": "not connected: data/pulse/days not found",
        "error": ""
      },
      "last_ok_at": "2026-11-20T09:51:40Z",
      "next_due": "2026-11-20T10:21:40Z"
    },
    {
      "name": "loom",
      "what": "Apps in a loom registry (optional), to spot ones that are not filed yet",
      "registered": true,
      "running": false,
      "every_minutes": 30,
      "last_run": null,
      "last_ok_at": null,
      "next_due": "2026-11-20T09:51:40Z"
    }
  ],
  "not_connected": [
    {
      "key": "POSTHOG_API_KEY",
      "label": "PostHog (this app)",
      "why": "The posthog collector is idle: sites without daily stats files have no visitor numbers, and no site has top pages or referrers. Add POSTHOG_API_KEY=<the key> to the app's environment and restart it.",
      "command": "edit .env (see .env.example), then restart the app"
    },
    {
      "key": "SP_PULSE_DIR",
      "label": "Traffic update data",
      "why": "data/pulse/days does not exist, so the pulse collector has nothing to read",
      "command": "set SP_PULSE_DIR to a folder holding days/YYYY-MM-DD.json (docs/API.md, \"Daily stats files\")"
    },
    {
      "key": "SP_LOOM_REGISTRY",
      "label": "Loom app registry (optional)",
      "why": "data/loom-registry.json does not exist, so apps on your server are not spotted",
      "command": "set SP_LOOM_REGISTRY to a read-only copy of loom's registry.json, or leave it off"
    }
  ]
}
```

Shortened here: `collectors` shows the first 2 of 6, `not_connected` 3 of its entries.

- `collectors`: `pulse`, `loom`, `probe`, `audit`, `github`, `posthog` (and any other the collectors package registers).
  `registered` is `false` when the package does not provide it; `running` is `true` while it runs. `last_run.ok` may be
  `null` while a run is in progress. `next_due` is when the scheduler would run it next (now, when it is late or
  never ran); it only happens by itself when `scheduler_on` is `true` (`SP_COLLECT=1`).
- `not_connected`: what is not feeding numbers yet, each with the `command` the owner runs. Entries come from the traffic
  update's own list (`pulse:<name>`), a missing `POSTHOG_API_KEY` or `GITHUB_TOKEN`, and missing source paths
  (`SP_PULSE_DIR`, `SP_LOOM_REGISTRY`).

Two more keys sit beside `collectors` and `not_connected`:

- `mac_sync`: when `sync/mac_sync.py` last posted and whether that is stale (over `stale_after_days`). While it
  is stale (or has never run) it is also listed in `not_connected` with the command to run.
- `revenue`: money the pulse collector read in the last `days` days. `unattributed` lists what it could not put
  on a project (a Stripe account label, an ad host with no project), biggest first; `other_currencies` is never
  converted or counted; `map` is label -> project slug, as set with the call below. A Stripe account that is
  split by product is listed here only for what the split could not place: `stripe:<ACCOUNT>:unattributed`.

```json
{
  "mac_sync": {
    "what": "Local repositories and their last commits, static pages and Railway projects, from your Mac",
    "last_sync": null,
    "days_ago": null,
    "stale": true,
    "stale_after_days": 2,
    "command": "python3 ~/dev/utilities/sideprojects/sync/mac_sync.py",
    "scheduled": false
  },
  "revenue": {
    "days": 30,
    "total_gbp": 0.0,
    "attributed_gbp": 0.0,
    "unattributed_gbp": 0,
    "unattributed": [],
    "other_currencies": {},
    "map": {}
  }
}
```

`not_connected` entries for this app's own keys (`POSTHOG_API_KEY`, `GITHUB_TOKEN`, `SP_DISCORD_WEBHOOK`) say which
setting to add to the app's environment (`.env`, or your container's settings) and that the app needs a restart.

### Daily stats files

The `pulse` collector reads `SP_PULSE_DIR/days/YYYY-MM-DD.json`, one file a day, written by a job of your own
(anything that can count visitors per host and money per day). It reads the newest files every 30 minutes and never
writes to the folder. One file:

```json
{
  "day": "2026-11-19",
  "sites": {"kettlewatch.example": {"visitors": 180, "views": 410, "source": "edge"},
            "puddleplanner.example": {"visitors": 420, "views": 960, "source": "posthog"}},
  "stars": {"total": 140, "repos": {"lintel": 88}},
  "revenue": {"adsense": {"gbp": 3.10, "by_site": {"puddleplanner.example": 3.10}},
              "stripe": {"KETTLE": {"gbp": 12.0}}},
  "missing": ["AdSense"],
  "failed": [],
  "unmeasured": {"invoiceotter.example": "no analytics tag yet"}
}
```

`sites` gives per-host counts (any of `visitors`, `views`, `errors`, `callers`, `calls`) and where they came from;
hosts that are not filed under a project go to the inbox. `revenue` is parsed defensively: a `{host: number}` map is
attributed to hosts, a Stripe account to the project it is mapped to (`POST /api/sources/revenue-map`), and anything
else is kept as unattributed. `missing` names the money and traffic sources the job has no key for; each becomes a
`not_connected` entry. `SPEC.md` has the details.

Pulse checks each amount after converting minor units. An invalid amount is skipped without dropping other
accounts. The £1 trillion measurement limit applies to each input, so a combined daily total may exceed it.
The tracker can recover older unattributed totals from the saved label breakdown. Recollect the original
day files to rebuild project totals that were combined before input validation.

### `POST /api/sources/revenue-map`

Count a revenue label under a project. Body: `label` (as listed in `revenue.unattributed`) and `project` (a slug,
or `null` to undo). `200` with the whole map; `404` for an unknown project. It takes effect on the pulse
collector's next run, which re-reads every day file and moves the label's history with it.

```text
POST /api/sources/revenue-map
```

```json
{
  "label": "stripe:RLS_GLOBAL",
  "project": "minigame"
}
```

Response `200`:

```json
{
  "map": {
    "stripe:RLS_GLOBAL": "minigame"
  }
}
```

### `POST /api/collect/{name}`

Runs one collector now and answers with its `collector_runs` row when it finishes (this can take a while for
`audit`). `404` for a name that is not registered. A collector that fails still answers `200`, with `ok: false`
and the reason in `error`.

Two jobs feed the owners (see Owners): `funnel` (every 6 hours) asks PostHog for the funnel events `signup`,
`checkout`, `paid`, `promo_click` and `cta_click` per host and day over the last 90 days, by name, in one query
("not connected" without `POSTHOG_API_KEY`); `stage` (daily) works out every project's stage from numbers already
stored and fetches nothing. `POST /api/collect/stage` re-stages every project at once.

```text
POST /api/collect/pulse
```

Response `200`:

```json
{
  "id": 2,
  "collector": "pulse",
  "started_at": "2026-11-20T09:51:40Z",
  "finished_at": "2026-11-20T09:51:40Z",
  "ok": true,
  "summary": "not connected: /sources/pulse/days not found",
  "error": ""
}
```

```text
POST /api/collect/everything
```

Response `404`:

```json
{
  "detail": "no collector called 'everything'"
}
```

## Ingest from the Mac

### `POST /api/ingest/mac`

Sent by `sync/mac_sync.py`. All lists are optional and unknown keys are ignored. The response lists protected
matches under `skipped`, with `kind`, `key` and `project_id`. These matches leave project data, domain costs
and inbox entries untouched. Other matches in the same request still take effect, including writable projects
sharing a checkout with a protected project.

| List | Item fields | Matched to a project when | Then |
|---|---|---|---|
| `repos` | `path` (required), `name`, `remote`, `last_commit`, `commits_7d`, `commits_30d`, `dirty` | `local_path` is the same place (`~/dev/x` equals `/Users/<name>/dev/x`), else `repo` is the same GitHub repo as `remote`. Each writable match gets the numbers. `repos.matched` counts each updated checkout once | Today's `commits` (= `commits_7d`) and `commits_30d` metrics (source `mac`); `last_commit` feeds `last_push`; an empty `local_path` / `repo` is filled in |
| `hlsites` | `url` (required), `title`, `kind`, `listed`, `updated` | the project's `url` is the same page, or the site is at the root of one of its hosts | Nothing more |
| `railway` | `project` (required), `services` | a project hosted on `railway` has that slug or name | Nothing more |

Everything unmatched goes to the inbox (`local_repo`, `hlsite`, `railway`); a matched item that was waiting in the
inbox is marked assigned.

```text
POST /api/ingest/mac
```

```json
{
  "repos": [
    {
      "path": "/Users/you/dev/pailpal",
      "name": "pailpal",
      "remote": "git@github.com:example-user/pailpal.git",
      "last_commit": "2026-11-19T21:04:10Z",
      "commits_7d": 6,
      "commits_30d": 31,
      "dirty": true
    },
    {
      "path": "/Users/you/dev/doodle",
      "name": "doodle",
      "remote": "",
      "last_commit": "2026-11-18T09:00:00Z",
      "commits_7d": 2,
      "commits_30d": 2,
      "dirty": false
    }
  ],
  "hlsites": [
    {
      "url": "https://labs.example/play/snake/",
      "title": "Snake",
      "kind": "play",
      "listed": true,
      "updated": "2026-11-16"
    }
  ],
  "railway": [
    {
      "project": "pailpal",
      "services": ["web", "worker"]
    }
  ]
}
```

Response `200`:

```json
{
  "repos": {
    "matched": 1,
    "discovered": 1
  },
  "hlsites": {
    "matched": 0,
    "discovered": 1
  },
  "railway": {
    "matched": 1,
    "discovered": 0
  },
  "skipped": [],
  "matched": [
    {
      "kind": "local_repo",
      "key": "/Users/you/dev/pailpal",
      "project": "pailpal"
    },
    {
      "kind": "railway",
      "key": "pailpal",
      "project": "pailpal"
    }
  ]
}
```

## Static files

- `GET /` serves `static/index.html`.
- A path that names a file under `static/` serves that file, with or without a `/static/` prefix: `static/js/app.js`
  answers at `/js/app.js` and at `/static/js/app.js`.
- Any other path without a file extension (`/plan`, `/p/pailpal`) also serves `index.html`; the console routes with the hash.
- A missing file with an extension (`/js/nope.js`) is a `404`, as is anything outside `static/`.
- Every static response carries `Cache-Control: no-cache` (there is no build step, so a deploy shows at once).
- Unknown paths under `/api` always answer JSON `404`, never the console. `/api/openapi.json` has the machine-readable schema.

```text
GET /api/nope
```

Response `404`:

```json
{
  "detail": "no such endpoint: /api/nope"
}
```

## Where this differs from SPEC.md

- Added `GET /api/agent/runs` and `PATCH /api/hosts/{id}` (the Agent and Settings pages need them).
- `GET /api/agent/brief` is compact by default. For example, a fictional portfolio might have a 240 kB full brief.
  Use `?project=slug` for one project or `?full=true` for the whole brief. Added
  `GET /api/agent/rules`.
- The rules in the brief are the short form of `docs/GROWTH.md`, whose approval list is longer than the spec's
  two cases (prices, deleting data, new accounts, legal text, making a repository public, reversing a decision).
- Once approved, an approval action's title, detail and kind are frozen (409), and going back to `proposed`
  drops the approval.
- Browser writes from another site are refused (403). Request bodies must be `application/json` (415).
- Added `POST /api/goals/{id}/value` and `POST /api/sources/revenue-map`; `GET /api/sources` also returns
  `mac_sync` and `revenue`.
- Revenue and costs are `null` when nothing has been recorded or entered, not `0`. Revenue windows end yesterday.
- Week-on-week change is only given for two complete, like-for-like weeks (`traffic_days`).
- The app posts to Discord itself (a new approval request, a closed run) when `SP_DISCORD_WEBHOOK` is set.
- `POST /api/inbox/{id}/assign` on an item that is already filed moves it: the host, repo or local path is
  taken off the old project.
- `seed/growth.json` may carry `portfolio.tasks`: tasks that belong to no project, seeded once.
- A project's `slug` cannot be changed (the seed and every link key on it).
- `commits` in `project_metrics` is the Mac's trailing 7-day count sampled at each sync, not commits per day.
- Lists are wrapped in an object (`{"projects": [...]}`, `{"items": [...]}`, `{"actions": [...]}`, `{"runs": [...]}`).
- Added `open_in_claude` on tasks and actions, and the session log (`/api/sessions`): see Claude Code sessions.
- `open_in_claude.url` is now `sideprojects-item://open?kind=...&id=...` (one herdr session per item); Claude Code's
  own link moved to `plain_url`. Added `open_in_claude.live`, `PUT`/`GET /api/sessions/live`, the summary's `live` and
  the brief's `live`.
- Added the demand radar (`/api/demand/radar`, `/signals`, `/opportunities`, `/tests`, `/import`, `/sources`): see
  Demand radar. A panel's subject may be `demand:<opportunity key>`. The Hacker News demand list no longer keeps who
  wrote a thread. Test this requires operator access; a test's page host joins its idea project and each test carries
  `measured`; `/signals` limits each source on its own and says what it `cut`; "Collect now" waits 15 minutes between
  runs of a source.
