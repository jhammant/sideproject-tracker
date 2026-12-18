PRAGMA journal_mode = WAL;

-- One row per thing the owner owns: a product, site, game, API, open-source repo, tool or idea.
CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY,
  slug TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'site',          -- product | site | game | api | oss | tool | idea
  category TEXT NOT NULL DEFAULT '',          -- the family it belongs to ("Household reminders", "Games"); free text
  status TEXT NOT NULL DEFAULT 'live',        -- idea | building | live | paused | retired (shown as "archived")
  tagline TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  url TEXT NOT NULL DEFAULT '',
  repo TEXT NOT NULL DEFAULT '',              -- "owner/name" on GitHub, or a full URL
  local_path TEXT NOT NULL DEFAULT '',        -- on the owner's Mac
  hosting TEXT NOT NULL DEFAULT '',           -- self-hosted | aws | railway | vercel | github | none
  revenue_model TEXT NOT NULL DEFAULT '',     -- ads | subscriptions | one-off | affiliate | none | ''
  north_star TEXT NOT NULL DEFAULT '',        -- the one metric this project is judged on
  north_star_target REAL,
  priority INTEGER NOT NULL DEFAULT 3,        -- 1 (top) .. 5
  agent_mode TEXT NOT NULL DEFAULT 'auto',    -- auto | propose | off  (what the growth agent may do here)
  tags TEXT NOT NULL DEFAULT '[]',            -- JSON array of strings
  launched_on TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS project_hosts (
  id INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  host TEXT NOT NULL UNIQUE,                  -- lowercase, no scheme, no "www."
  is_primary INTEGER NOT NULL DEFAULT 0,
  probe INTEGER NOT NULL DEFAULT 1            -- 1 = include in uptime checks and the pattern audit
);

-- Daily numbers per host: visitors, views, errors, callers, calls, uptime_pct, response_ms.
CREATE TABLE IF NOT EXISTS host_metrics (
  host TEXT NOT NULL, day TEXT NOT NULL, metric TEXT NOT NULL,
  value REAL NOT NULL, source TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (host, day, metric)
);

-- Daily numbers per project: stars, forks, open_issues, commits, revenue_gbp, plus anything typed in by hand
-- (subscribers, mrr_gbp, signups ...; source = 'manual').
CREATE TABLE IF NOT EXISTS project_metrics (
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  day TEXT NOT NULL, metric TEXT NOT NULL,
  value REAL NOT NULL, source TEXT NOT NULL DEFAULT '',
  input_count INTEGER NOT NULL DEFAULT 1,      -- upper bound on the validated inputs in a Pulse subtotal
  PRIMARY KEY (project_id, day, metric)
);

-- Raw uptime checks (kept 14 days) and the latest state per host.
CREATE TABLE IF NOT EXISTS probes (
  id INTEGER PRIMARY KEY, host TEXT NOT NULL, checked_at TEXT NOT NULL,
  ok INTEGER NOT NULL, status_code INTEGER, ms INTEGER, error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS probes_host_time ON probes(host, checked_at);

CREATE TABLE IF NOT EXISTS host_status (
  host TEXT PRIMARY KEY, checked_at TEXT NOT NULL, ok INTEGER NOT NULL,
  status_code INTEGER, ms INTEGER, error TEXT NOT NULL DEFAULT '',
  cert_days INTEGER,                          -- days until the TLS certificate expires
  down_since TEXT                             -- set when it first failed, cleared when it recovers
);

-- The shared-patterns grid: one row per project per pattern (see seed/playbooks.json for the catalogue).
-- auto_state comes from the audit collector; manual_state is the owner's or the agent's override and wins when set.
CREATE TABLE IF NOT EXISTS patterns (
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  key TEXT NOT NULL,
  auto_state TEXT NOT NULL DEFAULT 'unknown',    -- yes | no | unknown
  manual_state TEXT NOT NULL DEFAULT '',         -- '' | yes | no | na | doing
  evidence TEXT NOT NULL DEFAULT '',             -- what the audit saw, or a URL
  note TEXT NOT NULL DEFAULT '',
  checked_at TEXT, updated_at TEXT,
  PRIMARY KEY (project_id, key)
);

-- Things found automatically that are not yet filed under a project.
CREATE TABLE IF NOT EXISTS discovered (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,                          -- host | repo | loom_app | hlsite | railway | local_repo
  key TEXT NOT NULL, label TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '{}',           -- JSON
  state TEXT NOT NULL DEFAULT 'new',           -- new | assigned | ignored
  project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
  first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
  UNIQUE (kind, key)
);

CREATE TABLE IF NOT EXISTS goals (
  id INTEGER PRIMARY KEY,
  project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
  title TEXT NOT NULL, metric TEXT NOT NULL DEFAULT '',
  baseline REAL, target REAL, due TEXT,
  status TEXT NOT NULL DEFAULT 'open',         -- open | hit | missed | dropped
  created_at TEXT NOT NULL, closed_at TEXT
);

CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY,
  project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,   -- NULL = portfolio-wide
  title TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
  lane TEXT NOT NULL DEFAULT 'next',           -- now | next | later | done
  kind TEXT NOT NULL DEFAULT 'build',          -- build | growth | ops | fix
  owner TEXT NOT NULL DEFAULT 'owner',           -- owner | agent
  priority INTEGER NOT NULL DEFAULT 3, position REAL NOT NULL DEFAULT 0,
  due TEXT, created_at TEXT NOT NULL, done_at TEXT
);

CREATE TABLE IF NOT EXISTS notes (
  id INTEGER PRIMARY KEY,
  project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
  kind TEXT NOT NULL DEFAULT 'note',           -- note | decision | review
  title TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '',   -- body is Markdown
  author TEXT NOT NULL DEFAULT 'owner',          -- owner | agent
  created_at TEXT NOT NULL
);

-- Growth experiments and the idea backlog (status = idea). Score = impact * confidence * ease.
CREATE TABLE IF NOT EXISTS experiments (
  id INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  title TEXT NOT NULL, hypothesis TEXT NOT NULL DEFAULT '', change TEXT NOT NULL DEFAULT '',
  channel TEXT NOT NULL DEFAULT '',            -- seo | ads | launch | content | product | pricing | partnerships | email
  metric TEXT NOT NULL DEFAULT '', baseline REAL, target REAL, result REAL,
  status TEXT NOT NULL DEFAULT 'idea',         -- idea | running | done | dropped
  verdict TEXT NOT NULL DEFAULT '',            -- '' | win | loss | inconclusive
  impact INTEGER NOT NULL DEFAULT 5, confidence INTEGER NOT NULL DEFAULT 5, ease INTEGER NOT NULL DEFAULT 5,
  learnings TEXT NOT NULL DEFAULT '',
  author TEXT NOT NULL DEFAULT 'owner',
  started TEXT, ended TEXT, created_at TEXT NOT NULL,
  -- an owner's test (POST /api/experiments/{id}/start and /read): the fewest events worth reading, the day it may
  -- be read, the page group it changes (JSON array of paths), and whether it was read early because it did harm
  min_count INTEGER, read_on TEXT, pages TEXT NOT NULL DEFAULT '[]', stopped_for_harm INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS costs (
  id INTEGER PRIMARY KEY,
  project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,   -- NULL = shared
  item TEXT NOT NULL, amount_gbp REAL NOT NULL DEFAULT 0,
  period TEXT NOT NULL DEFAULT 'month',        -- month | year | once
  renews_on TEXT, note TEXT NOT NULL DEFAULT ''
);

-- Real money (GBP) a project may spend on ads, listings, sponsorships or tools: the owner's launch budget and maximum
-- drawdown, the items proposed against them and what was actually spent. Every limit starts at 0, which means
-- spending is off. Rules in app/logic/spend.py; the portfolio caps are settings.spend_settings.
CREATE TABLE IF NOT EXISTS spend_envelopes (
  project_id INTEGER PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
  launch_budget_gbp REAL NOT NULL DEFAULT 0,
  max_drawdown_gbp REAL NOT NULL DEFAULT 0,
  started_at TEXT,                             -- when the owner first set it above 0: revenue counts from the next day
  changed_at TEXT,
  frozen_at TEXT, frozen_why TEXT NOT NULL DEFAULT '',
  attribution TEXT NOT NULL DEFAULT ''         -- JSON: its hosts and revenue labels when the owner last set it
);

CREATE TABLE IF NOT EXISTS spend_items (
  id INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,                          -- ads | listing | sponsorship | tool | other
  vendor TEXT NOT NULL, what TEXT NOT NULL,
  amount_gbp REAL NOT NULL,                    -- the figure proposed: approval binds it and nothing raises it
  approved_gbp REAL, approved_at TEXT,         -- set when the owner's approval of action_id is seen
  rejected_at TEXT,                            -- refused, withdrawn or edited before approval: binds nothing
  actual_gbp REAL NOT NULL DEFAULT 0,          -- spent so far (the newest total reported)
  starts_on TEXT, ends_on TEXT,                -- the trial's window: at most 7 days
  metric TEXT NOT NULL DEFAULT '', stop_rule TEXT NOT NULL DEFAULT '', why TEXT NOT NULL DEFAULT '',
  hypothesis TEXT NOT NULL DEFAULT '',
  platform TEXT NOT NULL DEFAULT '',           -- utm_source
  creative TEXT NOT NULL DEFAULT '{}',         -- JSON: {"variants": [{"id", "copy"}], "image"}
  landing_url TEXT NOT NULL DEFAULT '', tracked_url TEXT NOT NULL DEFAULT '',   -- tracked = with the trial's UTM tags
  targeting TEXT NOT NULL DEFAULT '',
  daily_cap_gbp REAL, success_threshold REAL,  -- threshold: most £ per result, or least click-through %
  mode TEXT NOT NULL DEFAULT 'manual',         -- manual (the owner sets it up and makes each change) | api
  business_case TEXT NOT NULL DEFAULT '{}',    -- JSON: the figures given and what the server worked out from them
  live_at TEXT,                                -- when the owner said it is live on the platform
  review TEXT, reviewed_at TEXT,               -- the trial review (JSON); a reviewed item is closed
  state TEXT NOT NULL DEFAULT 'open',          -- open | paused | stop_requested | stopped
  note TEXT NOT NULL DEFAULT '',               -- why it was paused, asked to stop or stopped
  action_id INTEGER REFERENCES actions(id) ON DELETE SET NULL,
  asked TEXT NOT NULL DEFAULT '',              -- the approval request's title and detail as written
  author TEXT NOT NULL DEFAULT 'agent', run_id INTEGER,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  -- the follow-up build (22 Nov 2026): a proposal that does not fit waits as state 'needs_budget' with what is
  -- short (JSON list); a newer one for the site replaces it (state 'superseded'); the model panel it rests on; and
  -- the statuses already posted to Discord (each once)
  budget_short TEXT NOT NULL DEFAULT '', superseded_by INTEGER, panel_id INTEGER,
  announced TEXT NOT NULL DEFAULT ''
);

-- Everything that happened to a spend item: management changes, daily readings and events (when, what, why).
CREATE TABLE IF NOT EXISTS spend_log (
  id INTEGER PRIMARY KEY,
  item_id INTEGER NOT NULL REFERENCES spend_items(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,                          -- change | reading | event
  what TEXT NOT NULL, why TEXT NOT NULL DEFAULT '',
  detail TEXT NOT NULL DEFAULT '{}',           -- JSON: the change or the reading's figures
  author TEXT NOT NULL DEFAULT 'agent', run_id INTEGER,
  task_id INTEGER,                             -- the task the owner was given to make the change (manual mode)
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS spend_actuals (
  id INTEGER PRIMARY KEY,
  item_id INTEGER NOT NULL REFERENCES spend_items(id) ON DELETE CASCADE,
  total_gbp REAL NOT NULL, delta_gbp REAL NOT NULL,
  evidence TEXT NOT NULL DEFAULT '', recorded_at TEXT NOT NULL
);

-- owner-only changes (an envelope, the portfolio caps, resuming an item, marking a trial live) waiting for their
-- approval of action_id.
CREATE TABLE IF NOT EXISTS spend_changes (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,                          -- envelope | settings | resume | live
  project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
  item_id INTEGER REFERENCES spend_items(id) ON DELETE CASCADE,
  payload TEXT NOT NULL DEFAULT '{}',          -- JSON: the figures asked for
  action_id INTEGER REFERENCES actions(id) ON DELETE SET NULL,
  asked TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'waiting',       -- waiting | applied | refused | dropped
  outcome TEXT NOT NULL DEFAULT '',
  author TEXT NOT NULL DEFAULT 'agent',
  created_at TEXT NOT NULL, settled_at TEXT
);

-- The growth agent. A run is one sitting; actions are what it did or wants to do.
CREATE TABLE IF NOT EXISTS agent_runs (
  id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT,
  engine TEXT NOT NULL DEFAULT '', ok INTEGER, summary TEXT NOT NULL DEFAULT '',
  skipped INTEGER NOT NULL DEFAULT 0,
  cost_usd REAL, turns INTEGER,             -- what the runner reported; NULL when the engine does not say
  project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL   -- an owner's run: the one project it works
);

-- A reservation survives the worker and its run. Settlement and the run's priced subtotal update together.
CREATE TABLE IF NOT EXISTS agent_calls (
  id INTEGER PRIMARY KEY,
  run_id INTEGER NOT NULL REFERENCES agent_runs(id),
  engine TEXT NOT NULL, model TEXT NOT NULL, purpose TEXT NOT NULL,
  estimate_usd REAL NOT NULL, cost_usd REAL, settled_at TEXT
);
CREATE INDEX IF NOT EXISTS agent_calls_run ON agent_calls(run_id);
CREATE INDEX IF NOT EXISTS agent_calls_pending ON agent_calls(settled_at) WHERE settled_at IS NULL;

-- Ask and demand share this ledger. Reserve the configured worst case before each provider request.
CREATE TABLE IF NOT EXISTS chat_provider_calls (
  id INTEGER PRIMARY KEY, started_at TEXT NOT NULL,
  provider TEXT NOT NULL, model TEXT NOT NULL,
  reserved_microusd INTEGER NOT NULL CHECK (reserved_microusd > 0),
  input_tokens INTEGER, output_tokens INTEGER
);
CREATE INDEX IF NOT EXISTS chat_provider_calls_started ON chat_provider_calls(started_at);

CREATE TABLE IF NOT EXISTS actions (
  id INTEGER PRIMARY KEY,
  run_id INTEGER REFERENCES agent_runs(id) ON DELETE SET NULL,
  project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
  title TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'ops',            -- audit | code | seo | submit | launch | content | outreach | monetise | ops
  risk TEXT NOT NULL DEFAULT 'auto',           -- auto (agent may just do it) | approval (posts/emails in the owner's name, spending)
  status TEXT NOT NULL DEFAULT 'proposed',     -- proposed | approved | running | done | failed | rejected
  detail TEXT NOT NULL DEFAULT '',             -- Markdown: what and why, including any draft text
  result TEXT NOT NULL DEFAULT '',             -- Markdown: what happened
  evidence_url TEXT NOT NULL DEFAULT '',
  author TEXT NOT NULL DEFAULT 'agent',
  created_at TEXT NOT NULL, decided_at TEXT, done_at TEXT,
  actor TEXT,                                  -- authenticated creator: owner or gaffer; NULL for local/older rows
  approver TEXT NOT NULL DEFAULT ''            -- who approved it: owner (the console), api, or limit (inside the owner's
                                               -- delegated limits, app/logic/limits.py); '' until approved
);

CREATE TABLE IF NOT EXISTS collector_runs (
  id INTEGER PRIMARY KEY, collector TEXT NOT NULL,
  started_at TEXT NOT NULL, finished_at TEXT, ok INTEGER,
  summary TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS collector_runs_name ON collector_runs(collector, started_at);

CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);

-- A project's owner: the agent run in charge of growing that one project (app/logic/owner.py). The daily `stage`
-- job writes a row for every project it classifies; the project has an owner only when owner_enabled = 1.
CREATE TABLE IF NOT EXISTS owners (
  project_id INTEGER PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
  owner_enabled INTEGER NOT NULL DEFAULT 0,
  stage INTEGER NOT NULL DEFAULT 0,             -- 0 launch kit .. 4 revenue: the owner's pin when pinned, else auto_stage
  stage_pinned INTEGER NOT NULL DEFAULT 0,      -- 1 = the owner pinned the stage and the daily job leaves it alone
  auto_stage INTEGER,                           -- what the numbers say, kept even while pinned
  stage_why TEXT NOT NULL DEFAULT '',
  stage_checked_at TEXT,
  level INTEGER NOT NULL DEFAULT 1,             -- 1 propose | 2 ship reversible changes within the fence
  cadence TEXT NOT NULL DEFAULT 'weekly',       -- daily | weekly
  kill_on TEXT,                                 -- no paying customer by this day parks the site
  channel TEXT NOT NULL DEFAULT '',
  goal_metric TEXT NOT NULL DEFAULT '',
  charter_md TEXT NOT NULL DEFAULT '',
  charter_path TEXT NOT NULL DEFAULT '',        -- the charter's file in the project's repository (GROWTH.md)
  merged_streak INTEGER NOT NULL DEFAULT 0,     -- changes merged in a row since the last harm or demotion
  harm_count INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT
);

-- Owner changes that wait for the owner, because each gives the owner more room: turning it on, a raise to level 2, a
-- stage higher than the one in force (it raises the budget), a later or removed kill date. Each is an approval
-- action; approving it makes the change.
CREATE TABLE IF NOT EXISTS owner_requests (
  action_id INTEGER PRIMARY KEY REFERENCES actions(id) ON DELETE CASCADE,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  field TEXT NOT NULL,                          -- owner_enabled | level | stage | kill_on
  value,                                        -- untyped: 1, a level, a stage, a day; NULL unpins / removes
  asked TEXT NOT NULL DEFAULT '',               -- the action's title and detail as the tracker wrote them: an
                                                -- approval of a request edited since then changes nothing
  created_at TEXT NOT NULL
);

-- What an owner's changes did: each merge and each harm it reported (POST /api/projects/{slug}/owner/outcome).
CREATE TABLE IF NOT EXISTS owner_outcomes (
  id INTEGER PRIMARY KEY,
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,                           -- merged | harm
  ref TEXT NOT NULL DEFAULT '',                 -- the pull request, commit or page; a merge counts once per ref
  detail TEXT NOT NULL DEFAULT '',
  level_before INTEGER NOT NULL, level_after INTEGER NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS owner_outcomes_project ON owner_outcomes(project_id, created_at);

-- Funnel events per host and day from PostHog (the `funnel` collector): signup, checkout, paid, promo_click,
-- cta_click. Only days with events have a row. A step is measured from the first day its host ever sent it.
CREATE TABLE IF NOT EXISTS funnel_events (
  host TEXT NOT NULL, day TEXT NOT NULL, event TEXT NOT NULL,
  count INTEGER NOT NULL,
  PRIMARY KEY (host, day, event)
);

-- The model panel asks several engines the same question independently. Each gives low / expected / high per line. The combined figures are
-- worked out here from the views; scoring against actuals later builds each engine's track record.
CREATE TABLE IF NOT EXISTS panels (
  id INTEGER PRIMARY KEY,
  subject TEXT NOT NULL,                        -- spend:<id> | forecast:<slug>:<YYYY-MM> | decision:<slug>
  project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
  item_id INTEGER REFERENCES spend_items(id) ON DELETE SET NULL,   -- the spend proposal it was attached to
  question TEXT NOT NULL DEFAULT '',
  data_pack TEXT NOT NULL DEFAULT '{}',         -- JSON: the tracker facts every view was given
  views TEXT NOT NULL DEFAULT '[]',             -- JSON: engine, model, role, lines {name: {low, expected, high}}
  combined TEXT NOT NULL DEFAULT '{}',          -- JSON: per line median, low, high, spread, disagree
  diversity TEXT NOT NULL DEFAULT '',           -- high | medium | low
  skipped TEXT NOT NULL DEFAULT '[]',           -- JSON: engines not asked or dropped, with why
  cost_usd REAL, run_id INTEGER, author TEXT NOT NULL DEFAULT 'agent',
  actuals TEXT NOT NULL DEFAULT '{}',           -- JSON: line -> what happened (POST /api/panels/{id}/score)
  scores TEXT NOT NULL DEFAULT '{}',            -- JSON: per view and line, the absolute log ratio
  scored_at TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS panels_subject ON panels(subject, id);

-- the owner's delegated approval limits: the
-- limits are settings.spend_limits; this is the last time each request waiting for the owner was checked against them and
-- what was found. A request is checked once when it is made, and once more each time the owner sets or raises the limits
-- (app/logic/limits.py). One inside them is approved by the tracker itself (actions.approver = 'limit').
CREATE TABLE IF NOT EXISTS limit_checks (
  action_id INTEGER PRIMARY KEY REFERENCES actions(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,                           -- envelope | owner | trial
  ref INTEGER NOT NULL,                         -- the spend change, owner request (its action) or spend item
  project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
  version INTEGER NOT NULL,                     -- which setting of the limits it was checked against
  inside INTEGER NOT NULL DEFAULT 0,
  why TEXT NOT NULL DEFAULT '',                 -- the limits it exceeds ('' when inside)
  checked_at TEXT NOT NULL
);

-- Claude Code sessions with the owner (23 Nov 2026, app/logic/sessions.py): one row per event. "opened" is the owner pressing
-- "Open in Claude Code" on a task or an action waiting for them; "started" and "ended" come from the sideproject skill
-- (`sp work start|end`). An ending says what the session really needed from the owner; "access" and "agent" carry a fix and
-- file a session-learning task (learning_task_id), so the next one like it goes to an agent.
CREATE TABLE IF NOT EXISTS sessions (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,                           -- task | action
  ref INTEGER NOT NULL,                         -- the task's or action's id
  project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
  event TEXT NOT NULL,                          -- opened | started | ended
  at TEXT NOT NULL,
  "where" TEXT NOT NULL DEFAULT '',             -- plan | project | owner | gaffer (the button) | cli (the skill)
  needed TEXT NOT NULL DEFAULT '',              -- ended: hands | secret | judgement | access | agent
  outcome TEXT NOT NULL DEFAULT '',             -- ended: done | partial | parked
  minutes INTEGER,
  note TEXT NOT NULL DEFAULT '',
  fix TEXT NOT NULL DEFAULT '',                 -- access | agent: what would let an agent do it next time
  learning_task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS sessions_item ON sessions(kind, ref, at);
CREATE INDEX IF NOT EXISTS sessions_project ON sessions(project_id, at);

-- Running Claude Code sessions, one per item (23 Nov 2026, version 2: app/logic/sessions.py). The sessions run in herdr
-- on the owner's Mac, which the tracker cannot see: skills/sideproject/scripts/item_open.py reports the whole list
-- (PUT /api/sessions/live) when it opens or finishes one and every few minutes. Reports replace writable rows.
CREATE TABLE IF NOT EXISTS live_sessions (
  kind TEXT NOT NULL,                           -- task | action
  ref INTEGER NOT NULL,                         -- the task's or action's id
  project_id INTEGER REFERENCES projects(id) ON DELETE CASCADE,
  status TEXT NOT NULL DEFAULT '',              -- herdr's agent state: idle | working | blocked | done | unknown
  remote_url TEXT NOT NULL DEFAULT '',          -- its Remote Control link, https://claude.ai/code/session_...
  started_at TEXT NOT NULL DEFAULT '',          -- when item_open.py started it (the Mac's clock)
  seen_at TEXT NOT NULL,                        -- when the Mac last reported it (the tracker's clock)
  PRIMARY KEY (kind, ref)
);

-- The demand radar stores one row per signal from app/collectors/radar.py or the Keyword Planner import.
-- A repeat observation updates that row. It stores titles, links,
-- counts and short excerpts only: never a username, an author or anyone's contact details.
CREATE TABLE IF NOT EXISTS signals (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,                         -- gsc | hn | reddit | govuk | datagovuk | appstore | wikipedia | keyword_planner
  key TEXT NOT NULL,                            -- stable within the source (an item id, a link, host:theme, a keyword)
  kind TEXT NOT NULL,                           -- query_theme | ask | deadline | dataset | review | trend | keyword
  title TEXT NOT NULL,
  url TEXT NOT NULL DEFAULT '',
  excerpt TEXT NOT NULL DEFAULT '',             -- at most 300 characters, personal details taken out
  count REAL,                                   -- the number that matters: impressions, points, searches, views
  detail TEXT NOT NULL DEFAULT '{}',            -- JSON: figures and labels (position, rating, bids ...), no people
  theme TEXT NOT NULL DEFAULT '',               -- what the source was looking at: a host, a phrase, a term
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL,
  UNIQUE (source, key)
);
CREATE INDEX IF NOT EXISTS signals_seen ON signals(last_seen);

-- What the weekly radar pass (the runner, as Gaffer) made of the signals: a named need, who has it, the evidence and
-- the score parts it could back. PUT /api/demand/opportunities writes the week's set, keyed by `key`, so sending it
-- twice changes nothing. One that was tested or dismissed is never put back by a later pass.
CREATE TABLE IF NOT EXISTS opportunities (
  id INTEGER PRIMARY KEY,
  key TEXT NOT NULL UNIQUE,                     -- the pass's stable name for the need ("garden-waste-collection-dates")
  name TEXT NOT NULL,
  who TEXT NOT NULL DEFAULT '',                 -- who has the need
  summary TEXT NOT NULL DEFAULT '',
  why_now TEXT NOT NULL DEFAULT '',
  keywords TEXT NOT NULL DEFAULT '[]',          -- JSON: search phrases, matched against Keyword Planner rows
  wiki_article TEXT NOT NULL DEFAULT '',        -- an English Wikipedia article whose views measure the interest trend
  evidence TEXT NOT NULL DEFAULT '[]',          -- JSON: [{"title", "url"}]
  signal_ids TEXT NOT NULL DEFAULT '[]',        -- JSON: the signals behind it
  parts TEXT NOT NULL DEFAULT '{}',             -- JSON: part -> {"value": 0-5 or null (unknown), "evidence"}
  week TEXT NOT NULL,                           -- the Monday of the pass that last put it
  rank INTEGER,                                 -- its place in that pass's list (the pass's own order)
  state TEXT NOT NULL DEFAULT 'open',           -- open | watching | testing | handed | dismissed | passed | killed
  reason TEXT NOT NULL DEFAULT '',              -- why it was dismissed (required), or the review's verdict line
  panel_id INTEGER REFERENCES panels(id) ON DELETE SET NULL,
  outcome TEXT NOT NULL DEFAULT '',             -- JSON: the test's review, once there is one
  author TEXT NOT NULL DEFAULT 'agent',
  run_id INTEGER,
  first_seen TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  decided_at TEXT,                              -- dismissed, tested, handed, passed or killed
  decided_by TEXT NOT NULL DEFAULT '',
  -- radar part 2 (24 Nov 2026; db.py adds these to an older table)
  lane TEXT NOT NULL DEFAULT '',                -- modify (an existing project serves the need) | new | '' (defaulted)
  target_project TEXT NOT NULL DEFAULT '',      -- modify: the project's slug
  handoff TEXT NOT NULL DEFAULT ''              -- JSON: Hand to <Site>: the task, its owner and the clicks before
);
CREATE INDEX IF NOT EXISTS opportunities_week ON opportunities(week, state);

-- What to build or change, for one opportunity: written by Gaffer in the runner (POST .../brief), checked by the
-- tracker (every claim cites a signal or an evidence link; the figures it measures are its own). Newest version wins.
CREATE TABLE IF NOT EXISTS opportunity_briefs (
  id INTEGER PRIMARY KEY,
  opportunity_id INTEGER NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,
  version INTEGER NOT NULL,
  lane TEXT NOT NULL,                           -- modify | new, the opportunity's lane when it was written
  target_project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
  body TEXT NOT NULL DEFAULT '{}',              -- JSON: the checked brief, with the tracker's figures in it
  markdown TEXT NOT NULL DEFAULT '',            -- the tracker's rendering of the body (the task detail on Hand to)
  engine TEXT NOT NULL DEFAULT '',
  cost_usd REAL,
  run_id INTEGER,
  basis TEXT NOT NULL DEFAULT '',               -- the lane, target and evidence it was written from
  created_at TEXT NOT NULL,
  UNIQUE (opportunity_id, version)
);

-- A cheap validation test before anything is built: "Test this" on an opportunity. The landing page (a waiting list;
-- a pre-order link only when the owner sets a price) is built in the owner's session from the task; Gaffer reviews it on day 7.
CREATE TABLE IF NOT EXISTS demand_tests (
  id INTEGER PRIMARY KEY,
  opportunity_id INTEGER NOT NULL REFERENCES opportunities(id) ON DELETE CASCADE,
  project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,   -- the idea project made for it
  task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,          -- the owner's task: build the validation page
  hypothesis TEXT NOT NULL,
  bar_signup_pct REAL NOT NULL DEFAULT 3,       -- passes when at least this % of visitors join the waiting list
  bar_preorders INTEGER NOT NULL DEFAULT 1,     -- ... or at least this many pre-orders (only with a price)
  price_gbp REAL,                               -- the owner's alone: no pre-order link without it
  days INTEGER NOT NULL DEFAULT 7,
  page_url TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'building',      -- building | running | build | kill | (extend keeps it running)
  started_on TEXT, ends_on TEXT,
  reviews TEXT NOT NULL DEFAULT '[]',           -- JSON: every day-7 review, oldest first
  author TEXT NOT NULL DEFAULT 'owner',
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  planned_at TEXT                               -- Plan the build: when the build tasks were made from the brief
);

-- Keep the exact page and date separate from the approval text until the operator decides.
CREATE TABLE IF NOT EXISTS demand_start_requests (
  test_id INTEGER PRIMARY KEY REFERENCES demand_tests(id) ON DELETE CASCADE,
  action_id INTEGER NOT NULL UNIQUE REFERENCES actions(id) ON DELETE CASCADE,
  page_url TEXT NOT NULL,
  started_on TEXT NOT NULL
);

-- One current verdict per test. Remember rejection until the test changes or a new review is submitted.
CREATE TABLE IF NOT EXISTS demand_review_requests (
  test_id INTEGER PRIMARY KEY REFERENCES demand_tests(id) ON DELETE CASCADE,
  action_id INTEGER NOT NULL UNIQUE REFERENCES actions(id) ON DELETE CASCADE,
  review TEXT NOT NULL
);

-- Credential used for a successful database write. Keep request bodies, headers and query strings out of the log.
CREATE TABLE IF NOT EXISTS api_audit (
  id INTEGER PRIMARY KEY,
  at TEXT NOT NULL,
  actor TEXT NOT NULL,
  method TEXT NOT NULL,
  path TEXT NOT NULL
);
