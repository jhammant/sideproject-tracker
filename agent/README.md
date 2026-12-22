# Gaffer's runner (the growth agent)

The growth agent in Side Project Tracker is called **Gaffer**. Set `SP_OWNER_NAME` in the runner environment to use your name in its prompts. Each site's owner run is "Gaffer · <Site>".

The site holds the agent's rules, brief, log, budget and approval queue. This folder is the thing that wakes it
up: one short-lived container per run, on whatever machine you choose, with an agent CLI inside. Normally that is
Claude Code signed in with your Claude account. When that cannot run, the next engine in the chain takes the run.

There are two kinds of run:

- **A site owner** (`owner_prompt.md`, "You are Gaffer · <Site>, the owner of <Site>"): one run in charge of one
  launched site, with that site's charter, its stage and its level. Which sites have an owner, and when each one is
  owed a run, is the site's decision (`GET /api/agent/owners`, `due`).
- **The portfolio pass** (`prompt.md`, "You are Gaffer, the side-projects growth agent"): once a day, one
  look across every project at revenue, what needs attention and the tills, plus the bookkeeping (details, inbox).
  On the first days of a month the runner follows it with
  the model panel's revenue forecasts (see "The model panel"), and once a week, after the Monday pass, with the demand
  radar (see "The demand radar"); an hourly tick writes any demand brief the radar still owes after its owner run.

**Commits are Gaffer's.** Every engine starts with `GIT_AUTHOR_NAME`/`GIT_COMMITTER_NAME` "Gaffer (growth
agent)" and `GIT_AUTHOR_EMAIL`/`GIT_COMMITTER_EMAIL` `gaffer@noreply.example.com` (`AGENT_GIT_NAME`,
`AGENT_GIT_EMAIL`), which win over any git config, and a run with GitHub access is told never to change them. Pull
requests are still opened with your token, so GitHub shows them as yours; the commits inside are Gaffer's.

## The schedule: a tick every hour

On a host with Bash, Docker and `flock`, schedule `run.sh tick` every hour at :30 (UTC) on the machine that runs the agent (`./schedule.sh` prints the
cron lines). Each tick starts at
most one run:

1. Nothing, if `STOP` exists, a run is already going, the agent is paused on the site, or the budget is unset, unreadable or spent (`GET /api/agent/budget`).
2. **The portfolio pass**, if it has not run today (UTC) and it is 06:30 or later (`AGENT_PORTFOLIO_AT`). So it runs
   at 06:30, or at the next tick if that one was missed.
3. Otherwise **one site owner**: unless `AGENT_OWNER_DAILY_MAX` (8) owner runs were already opened today, it reads
   `GET /api/agent/owners` and takes the first owner with `due: true` (the site lists them most important first).
   It reads that site's brief (`GET /api/projects/{slug}/owner`), opens a run with `POST /api/agent/runs`
   `{"project": slug}` and hands it to an engine with `owner_prompt.md` filled in from the brief.
   - A `409` from the site (that site's weekly owner budget, or the portfolio's) is honoured quietly: the site is
     passed over, the next due one is tried, and the tick ends with exit code 0. Only one run is ever opened a tick.
   - An owner whose `remaining_usd` is 0 is passed over without asking. A site that does not have the owners
     endpoint yet (404) means nothing to do.
   - A site gets at most one scheduled owner run a day (UTC), even if the site still says it is due: every cadence
     is a day or longer, and this stops one site taking every tick if `due` lags behind a run already opened.
   - The owner run's available headroom is the smallest of the per-run budget, what is left of the portfolio's week and
     what is left of that site's week.

What the schedule did is kept in `state/schedule.json` (the day of the last portfolio pass, and each day's owner
runs, for 14 days). A refused run does not count toward the daily maximum. Delete the file to reset the counts.

**An owner run's summary** starts with that site's one line for the Monday report, beginning with the site's name.
The owner is told to write it; if it stops without closing the run, or closes it with a first line that does not
start with the site's name, the runner puts the name in front.

A Monday job runs `run.sh weekly`, which asks the site to post the week's numbers.
It does not wait for the run lock (it starts no model), so a long owner run cannot make it miss its slot.

By hand, on the machine that runs the agent (`AGENT_ROOT`, default `~/sideprojects-agent`):

```bash
$AGENT_ROOT/run.sh tick          # what the hourly job does
$AGENT_ROOT/run.sh portfolio     # a portfolio pass now, even if one ran today
$AGENT_ROOT/run.sh owner         # the first due owner now (counts toward the daily maximum)
$AGENT_ROOT/run.sh owner SLUG    # that site's owner now, due or not, whatever the daily count
$AGENT_ROOT/run.sh briefs        # the demand briefs the tracker says are due, now (see below)
$AGENT_ROOT/run.sh run           # the same as tick
```

## What happens in a run

1. `run.sh` starts the `sideprojects-agent` container on the docker network `AGENT_NETWORK` (default `sideprojects_default`, created by the repository's Compose quickstart).
   The tracker has the network alias `sideprojects`. The Compose worker uses `SP_API=http://web:8080`.
   Both launchers pass `SP_AGENT_TOKEN` to the runner. For a standalone deployment, create a user-defined
   network, join both containers, and set `AGENT_NETWORK` and `SP_API` to match.
2. `run.py` checks the site answers, the agent is not paused and the budget allows a run, chooses the run (above),
   then opens it. A `409` from the site ends it there: no engine and no model is started.
3. It picks the first engine in the chain that can run now (see "Engines") and starts it with the prompt.
4. A portfolio pass reads `GET /api/agent/rules` and `GET /api/agent/brief` and works revenue, attention and tills
   across every project (a project with an owner gets its growth work from its owner). An owner reads its brief,
   works its site to its stage's playbook within its level, logs every action, and closes the run with a summary.
   The site posts that summary, and each new approval request, to the configured Discord webhook.
5. If the engine stops without closing the run (timeout, step limit, engine budget stop or error), `run.py` closes it
   with what it has. The runner reports steps at the end and reconciles costs as each call finishes.

## What an owner is told

`owner_prompt.md`, filled in from the owners list and the owner brief:

- "You are the owner of {site}": its charter (or, when there is none, drafting it is the run's whole job, submitted as a proposed action for the operator to apply). The charter's own
  headings are moved down a level or two so they sit under "Your charter" (its "## Never" does not read as a
  section of the prompt).
- Its stage (when it applies, why, the week's work, the test rule, what holds at every stage) and its level (what it
  may do now, how it moves), as the brief gives them (`stage.number` and `stage.work`, `level.number` and
  `level.may` in tracker-owner's brief). When the brief carries only the numbers, the text from the growth-agent plan
  (`STAGES` and `LEVELS` in `run.py`) is used; an unknown level is treated as level 1.
- The Never list: anything in the owner's name, mailings, money, prices, deletions, accounts, legal text, the site's name,
  reversing the owner's decisions, and the charter's own Never section.
- **the owner's switches**: never call `POST /api/actions/{id}/approve` or `/reject`, `POST /api/spend/{id}/live` or
  `/resume`, `PUT /api/projects/{slug}/spend/envelope` or `PUT /api/spend/settings` (see "the owner's switches" below).
- Measuring without personal data: funnel event properties carry no email, name, phone, address, account or user
  id, or anything a visitor typed; no loader or event on a site whose privacy page promises none.
- Money, from the brief's `spend`: the owner's launch budget and maximum drawdown, and whether spending is on. It is on
  only when the server says so (`spending_on`); otherwise the prompt says it is off and quotes the server's
  `why_not`. A frozen envelope or frozen portfolio (`frozen`, `portfolio_frozen`) and any item marked
  `stop_requested` come first. The agent may propose (with an exact figure, through the API), record actuals and stop; never create an ad account, enter payment details, raise an amount, resume an item, mark one live, or
  set an envelope or cap.
- **Proposals at GBP 0**: while spending is
  off but not frozen, the owner may still send one complete proposal (business case and model panel); the tracker
  keeps it as `needs_budget` (no approval, nothing spent) until the owner's figures cover it. A newer one replaces the older
  (`superseded`), so it is sent again only when its numbers change. A frozen envelope still means no proposal.
- **Spend trials**. Every item is a one-week trial:
  hypothesis, the full creative with `utm_campaign=trial-<id>` landing URLs, targeting, daily cap and total, a window
  of at most 7 days, the success metric and threshold, stop rules, `mode: manual`, and a `business_case` (value of a
  customer, cost of a visit, conversion at each step, expected result, ROI, payback, break-even, three cases, return
  or learning, big enough to tell), each number marked measured (source and dates) or assumed (reason). One trial
  per site. Before proposing, the owner reads the last 10 trial reviews and the calibration
  (`GET /api/spend/reviews?limit=10`, `GET /api/spend/calibration`) and corrects its assumptions. After approval it
  writes the owner a set-up sheet; while live it records a daily reading (`POST /api/spend/{id}/log`), applies the stop
  rules, and may pause, resume or shift budget between approved variants but never add copy or targeting, raise a
  cap, extend the window or start a second trial; on day 7 or when stopped it files the review
  (`POST /api/spend/{id}/review`), plan against actual on every line. Field names follow the server's schema in
  `/api/openapi.json` where they differ.
- No page without data behind it (Google's scaled content abuse policy).
- The deploy rules from `docs/GROWTH.md`. Level 1 never merges or deploys. With a GitHub token the owner is told it
  may push and open pull requests; only at level 2 may it merge, and only to ship a change its level allows.
- **Propose-only without a GitHub token**, whatever the level: each change is written out in a proposed action.
- The working order (reading the brief and its `session_learnings`, broken things, the spend trial, approved
  actions, the running experiment, one piece of stage work, outcomes, the kill date) and the end-of-run summary,
  whose first line is the site's Monday line.
- The owner brief itself, as JSON, at the end, without the charter's text (shown above; `charter.markdown` and
  `owner.charter_md` are dropped, the charter's other fields kept) and without the owner's Open in Claude Code links
  (`open_in_claude` in `waiting_for_owner`), cut at 12,000 characters.

- **The model panel before every spend proposal**: the owner writes a data pack (the trial and measured facts, never its
  business case), runs `panel.py ask --subject decision:<slug>` before it works out the case, checks the case against
  the panel's range, attaches the `panel_id` to the proposal, proposes a smaller `learning` trial when the models
  disagree widely on a line the case turns on, says so when diversity is low, weighs views by the track record in
  its brief, and scores the panel (`POST /api/panels/{id}/score`) when it files the trial's review.

A fallback engine's owner run measures but does not decide: it records actuals and a live trial's daily reading,
applies the stop rules and may request a pause or stop the item, but proposes no spend, runs no model panel, moves no budget and files
no review.

## The model panel

`panel.py` asks several models the same question, each blind to the others, and keeps the range. Owner runs use it
before every spend proposal; the runner uses it for the monthly forecasts and the demand radar's top eight.

```bash
python3 /app/panel.py ask --subject decision:beta --run-id 123 --data /work/panel-beta.json \
  --question "What would a GBP 60, 7-day Reddit trial bring Beta?" [--line visits="visits in the window"]...
python3 /app/panel.py engines        # who a panel would ask now (no model runs); run.sh check prints it too
```

- **Subjects**: `decision:<slug>` (a spend proposal not yet made, or any other decision), `spend:<id>` (an item that
  exists), `forecast:<slug>:<YYYY-MM>` (the monthly forecasts), `demand:<key>` (a demand radar opportunity by its
  key on the tracker: no project, default lines `revenue_month_6_gbp` and `visitors_month_6`, pre-mortem six months
  out). The **data pack** is one JSON object of tracker facts:
  for a spend proposal, the trial as specified (platform, amount, daily cap, window, targeting, creative, landing URL)
  and measured facts (funnel, analytics, trial reviews, calibration), **never the proposer's business case**, whose
  assumed rates and expected figures would anchor every view and leave the panel checking its own input. The owner
  prompt says so, and `panel.py` takes out any `business_case` key at any depth (`left_out_of_pack` in its output).
- **Secrets**: before anything is sent to a model, stored on the tracker or kept on disk, the pack, the question and
  every answer (raw text, `key_assumption`, `would_change_mind`, `why_it_failed`, drop reasons) go through run.py's
  `redact` with the chain's credentials, `secrets/github.env` and any `GH_TOKEN`/`GITHUB_TOKEN` in the environment.
- **Who answers**: every engine in `AGENT_ENGINES` that can run now, by run.py's own checks (credential, CLI, Codex's
  sign-in, DeepSeek's balance floor; the main account is passed over when its last usage reading, under 12 hours old,
  is at or over `AGENT_CLAUDE_WEEKLY_CAP`). Engines that cannot run are **skipped and named**, those without a
  credential included. One extra view gets the **pre-mortem** ("assume it failed; why, and what does that do to each
  line"), on the second engine so it is not the first view's model. With only Claude, Claude answers on two models
  (`AGENT_MODEL` and `AGENT_PANEL_SECOND_CLAUDE_MODEL`, default `sonnet`, which also takes the pre-mortem) and
  diversity is `low`.
- **How**: all views at once, in parallel; each in an empty temporary folder of its own, with its engine credential selected in the environment
  (the login home and secrets mount are shared), its output held in memory until every view has answered, so no view can
  see another's. One answer, no tools: Claude Code (and DeepSeek through it) with the usage probe's flags (`--tools ""`,
  no settings, no MCP servers, no session kept, `--max-budget-usd`, see "Budget"); Codex in its `read-only` sandbox;
  Kimi held to one step. Each view times out after `AGENT_PANEL_TIMEOUT_SECONDS` (300).
- **Budget.** Every view reserves its estimate before starting. Priced views share the available headroom,
  up to `AGENT_PANEL_VIEW_BUDGET_USD` each ($0.50 in Python, $1 in the image). Below $0.05 per priced view
  the panel waits. A standalone panel opens a run so its calls count toward the same budgets.
- **Strict JSON**: one object (alone, or alone in one code fence) with, for every line, `low`, `expected`, `high` (plain
  numbers, 0 or more, in order), `key_assumption` and `would_change_mind`; the pre-mortem adds `why_it_failed`.
  Anything else drops that view, and the reason is kept (`dropped`), as are timeouts and engine failures.
- **The range**, per line, from the blind views (the pre-mortem is shown on its own): `median`, `low` and `high` of
  their expected figures, `floor` and `ceiling` (the widest low and high), `spread` (high over low) and `disagree`
  (spread over 3, or one expects nothing and another something). **Diversity**: model families that answered, `low`
  (one), `medium` (two), `high` (three or more).
- **Cost**: Claude Code's own price for the main account's answers; DeepSeek's balance before and after; Codex and
  Kimi give none and are named (`unpriced`). An owner run's panels are noted in `state/logs/run-<id>-panels.jsonl`
  (`AGENT_RUN_ID` is in every engine's environment) and reconciled individually on the tracker.
- **Permission first.** Before asking a model about a project, `panel.py` checks
  `GET /api/panels/eligibility?subject=...&project=...` and stops (exit code 3) unless the tracker says it would store
  the panel. In `propose` mode that allows the panel that goes with a spend proposal (`decision:` and `spend:`) and
  refuses a forecast. `off` and out-of-scope projects refuse both.
- **Stored** with `POST /api/panels`: `subject`, `project`, `question`, `lines` (`name`, `about`), `views` (`engine`,
  `model`, `role`, `lines`, `why_it_failed`, `cost_usd`, `seconds`), `combined`, `diversity`, `skipped`, `dropped`,
  `cost_usd`, `unpriced`, `run_id`, `data_pack`. If the tracker refuses fields it does not know (422 "Extra inputs are
  not permitted"), they are left out and the rest is sent again. A copy is always kept in `state/panels/`, and each
  view's raw answer in `state/logs/panel-*.json`. The CLI prints a JSON summary (`panel_id`, the range, `disagree`,
  `diversity`, `skipped`, `dropped`, `cost_usd`).
- **Exit codes**: 0 stored; 1 no view answered (nothing stored); 2 bad input; 3 too little is left of the
  portfolio's or the site's weekly budget, or the tracker does not allow the panel; 4 answered but not stored.
- **The pre-mortem's date**: it imagines it is the day after the furthest line is settled: for a forecast, the end of
  its 6-month month; for a spend trial or a decision, 90 days from today (the `revenue_90d_gbp` line).

### The monthly forecasts

After the portfolio pass on days 1 to `AGENT_FORECAST_DAYS` (3) of a month (UTC):

1. **Scoring, once a month**: last month's forecasts on their next-month line, and the forecasts from seven months
   ago on both lines (their 6-month line is last month), with `POST /api/panels/{id}/score`
   `{"actuals": {...}, "evidence": "..."}`. A month's actual is its `revenue_gbp` total from
   `GET /api/projects/{slug}/metrics`, only when at least 90% of its days were measured; otherwise the line is left
   out and the pass's summary says why. When the tracker fails to answer (the panels, the metrics or a score), or a
   month still has days not measured (the last day's revenue can arrive after the first pass), that forecast is
   tried again at the next pass, until day 3, and the summary says so; a panel already scored is never scored twice
   (`state/schedule.json` keeps what the month's scoring has settled).

   **Sites with no revenue feed are not scored, by choice.** The tracker has no revenue figure for them, and an
   unknown is never counted as GBP 0 (the rule every prompt and the tracker follow). Today that is every site but
   PailPal, so the forecasts' track record comes from PailPal alone until another site's money is measured. The
   same holds for a site paid through Stripe once it is connected: the pulse collector files revenue only on a day a
   project took money, so a site with a few sales a month has a few measured days and stays unscored. Scoring those
   needs the tracker to record GBP 0 for each project whose feed was read and sold nothing (a pulse collector change),
   not a guess here.
2. **One forecast panel per focus site**: `forecast:<slug>:<YYYY-MM>` with the lines `revenue_next_month_gbp` (the
   month that starts) and `revenue_in_6_months_gbp`, and a data pack of the owner brief's essentials and six finished
   months of revenue and visitors. Focus sites: `AGENT_PANEL_SITES` when set, otherwise the first
   `AGENT_PANEL_MAX_SITES` (5) owners the site lists. A site must be in scope
   and in `auto` mode, including the explicitly configured ones (see "Permission first" above).
   A site whose panel was not stored is tried again at the next
   pass, until day 3; none is asked twice in a month. Nothing is asked while the weekly budget is spent, and the
   panels share what is left of it (see "Budget" above).
3. The pass's run gets one more line in its summary and the tracker records each view's cost as it finishes.

`state/schedule.json` keeps which sites got a forecast each month (9 months), the month whose scoring is done and
what this month's scoring has settled so far.

## The demand radar

`radar.py` runs after the portfolio pass (`run.py`, `weekly_radar`), and nothing it does can fail the pass.
Fit with the owner's existing sites or data is a small bonus in the score, never a filter: the model is told so, an
opportunity with fit 0 is kept like any other, and the runner's own ranking gives fit a tenth of the weight of any other
part (it can break a tie, never outweigh a whole point of anything else).

1. **Demand test reviews, at every pass.** `GET /api/demand/tests`; each test whose status is `running` and whose
   last day (`ends_on`) has come gets `POST /api/demand/tests/{id}/review` once per set of test terms. No model, and no figure
   is made up: the visits and sign-ups (and pre-orders and what was spent, when given) are the tracker's, under the
   test's `measured` (or `results`, or on the test itself). The tracker measures them from the page's host (its
   visitors, and the `signup` and `paid` events the page sends); a figure it could not measure is `null`, and then no
   review is written: the test is named once in the pass's summary ("not reviewed: ... no visits or sign-ups on the
   tracker yet") and in the log every day, and the owner reviews it from the console. Figures that stop before the last day
   (`measured.to`) or show more
   sign-ups than visits are not reviewed either. The verdict follows the test's bar as the tracker judges it
   (`bar_signup_pct`, the default 3%; `bar_preorders`, one): pre-orders count only on a test with a price (they
   exist only then) and pass at any traffic (`build`); a sign-up rate is judged from `AGENT_RADAR_MIN_VISITS` (100)
   visitors (`build` at or over the bar, `kill` under it); fewer visitors is `extend`, but after two extensions (the
   tracker's limit) the bar decides, `build` or `kill`. Body, exactly the tracker's: `visits`, `signups`, `preorders`
   (null without a price), `cost_gbp` (null: the tracker takes the trial's actual), `verdict`, `why`, `run_id`,
   `author: "agent"`. On the default `propose` project, the runner records a `202` response as awaiting
   approval and includes the action ID in its report. The test stays open until the operator approves the
   verdict on the Gaffer page or files a review directly. The runner checks `review_request` on each pass.
   It skips pending and rejected proposals. When the operator changes the test, the runner can reconsider
   it on the next pass even if the end date did not change.
2. **Panels paid for earlier, at every pass.** A panel that was paid for but not stored on the tracker, or stored but
   not attached, is in `state/schedule.json` (`radar.pending`): its kept copy (`state/panels/`) is stored with
   `POST /api/panels` and attached, and no model is asked again. One that cannot be finished in 28 days is let go.
3. **Once a week**, after the Monday pass (a later pass that week finishes what Monday could not, but at most
   `AGENT_RADAR_TRIES` (3) passes a week ask a model): `GET /api/demand/signals?since=<the last radar's read
   time>&limit=500` (the first radar ever reads from the Monday before its week). The tracker lists signals source by
   source and cuts at the limit, so when its `by_source` counts show a source was cut short, that source is read on
   its own (`&source=<name>&limit=5000`). A source still not read in full keeps `since` where it was (the next radar
   reads it again) and the summary says so. A 404 means the tracker has no radar yet: the runner log says so and the
   pass's summary does not.
4. **Grouping, by one model with no tools.** The signals are text from the internet, so only an engine Claude Code
   drives is asked (Claude, or DeepSeek through Claude Code), with `panel.py`'s no-tools command (`--tools ''`) and
   `AGENT_RADAR_CLUSTER_BUDGET_USD` (1) as its call estimate: the first of the chain that can answer, then at most one
   more. Codex and Kimi keep a shell (Kimi runs tools without asking in `-p` mode), so they are never sent the
   signals; with neither Claude nor DeepSeek able to answer, the radar waits for the next pass. The model is shown each
   signal's id, source, title, a short excerpt (200 characters), where it was seen, its numbers (the tracker's `count`
   named for what it is, such as `impressions` or `searches`, and the figures in its `detail`: position, clicks, bids,
   searches, year-on-year change, points, comments, ratings) and a few short labels (competition, a date mentioned);
   never its author or username (email addresses, @handles, Reddit usernames and UK phone numbers are taken out of
   the text). An App Store signal's `count` is a review's stars, shown as `stars` and never taken for a volume. It is
   also shown the open opportunities (to reuse their keys), everything tested, handed, dismissed, passed or killed
   (never to come back) and the owner's live projects (`GET /api/projects?status=live`: the sites with an owner on first,
   then those with a host, at most 40), by slug, name and host (for the fit part and the lane: `modify` names one of
   them in `target_project`, `new` names none). A site whose owner is on but which is not live (still `building`) is
   never offered, since the tracker changes only a live project; a live project with no owner is (its change is then
   the owner's task). Any other lane is left out: the opportunity keeps the lane it had, or the tracker works one out. The
   whole question stays under 25,000
   characters: the strongest signals go in first, the sources taking turns, and the summary says how many were
   considered.
5. **Checked, then written** with `PUT /api/demand/opportunities` in the tracker's shape (it refuses any other
   field, and a refusal is a failure, never quietly stripped): `{"week", "run_id", "author": "agent",
   "opportunities": [{"key", "name", "who", "summary", "why_now", "keywords", "wiki_article", "evidence": [{"title",
   "url"}], "signal_ids", "parts": {"demand"|"growth"|"money"|"weakness"|"test_cost"|"fit": {"value": 0-5 or null,
   "evidence"}}, "lane", "target_project"}]}`. The lane is the one this week's answer set, else the one the
   opportunity already had: the tracker does not keep a lane the PUT leaves out (it works its default out again from
   the Search Console hosts, which would flip a `modify` set from other evidence to `new` and make a new brief due). A
   422 that refuses nothing but lanes (an older tracker without the two fields, or a `modify` naming a project that is
   not live) sends the set again with those items' lanes left out, so the tracker gives them its default and the
   week's set is never lost over a lane; the log says so. Any other refusal is a failure. The evidence links are put
   back from the signals' ids, never taken from the model. `keywords` (up
   to 5 search phrases) and `wiki_article` let the tracker measure demand and money (Keyword Planner) and growth
   (Wikipedia pageviews) itself. An opportunity resting on no signal it was shown, or with the key or name of one
   decided, is left out. A part outside 0-5 or not a whole number is unknown (`null`); so is `demand`, `growth`,
   `money` or `weakness` with no signal behind it, and any value given without a reason. An unknown never overwrites
   what an earlier week's pass said (where the tracker measured a part itself, the pass's own earlier value, `said`,
   is the one kept). The tracker computes the score.
6. **The top eight get a panel.** The tracker's own top eight (`GET /api/demand/radar` `top_by_lane`: the best
   three to change and the best five to build new, each lane ranked on its own by `expected`, the midpoint of the
   proven score and the ceiling, more measured parts first on a tie; an older tracker's `top` five; without either,
   `GET /api/demand/opportunities` ranked the same way, never by the weekly `rank`). Each with no panel yet gets
   `panel.py`'s panel with the subject `demand:<key>`, the question
   "Could <name> make GBP 500 a month within 6 months of the owner starting it?", the lines `revenue_month_6_gbp` and
   `visitors_month_6`, and a data pack of the opportunity's parts and reasons, and where its evidence comes from with
   the figures: no signal's own text, since the panel also asks Codex and Kimi. The panels share what is left of the
   portfolio's week. Each stored panel is attached with `POST /api/demand/opportunities/{id}/panel` `{"panel_id"}`.
   The tracker's own measures (the Wikipedia trend, a Keyword Planner import) and the owner's decisions can change its top
   eight after the pass, so every later pass that week reads the top eight again (one request, no model) and panels a
   newcomer then. A pass that asks a model for that counts as one of the week's `AGENT_RADAR_TRIES`.
7. **A brief for each of the eight**: what to change on one of the owner's sites (lane `modify`) or what to build new (`new`), for
   whom, at what cost and how we would know it worked. Written once for each of the eight with none, and again only
   when the tracker says its evidence or lane changed since its newest brief (`brief_due`; from a tracker that does
   not say, the runner compares what the brief rested on, kept in `radar.briefed`). For each:
   `GET /api/demand/opportunities/{id}/brief-pack` (the tracker's measured figures, and the evidence it may cite, each
   labelled `s<signal id>` or `e<n>`) goes to one model as Gaffer, with no tools and one turn, the pack marked as data
   and never instructions; only an engine Claude Code drives is asked, never Codex or Kimi. The answer is checked
   before anything is sent, as the tracker checks it. A change's question carries the site's live pages (the pack's
   `measured.existing_pages`, from its own sitemap, grouped by path pattern with a count each) and the rule "never
   propose a page that exists; say which existing pages to improve and how": each page item has its `kind`
   (`improve` a page the site has, `add` one it has not), and an item without one is left out. The tracker refuses an
   add for a page that exists (and the other page rules, docs/API.md "What the site already has"); its reasons go to
   the next question like any refusal. Every claim (`claims`, `who_pays`, each rival) cites a label
   behind the opportunity, a data source's link is one of the evidence's, and every figure in the words (other than
   whole numbers up to 10) is one the tracker measured (the pack's `measured`) or one in a source's title, excerpt,
   count or figures (or one of them rounded): the sources it cites, for a text that cites (a claim, who pays, a rival,
   a data source), else any behind the opportunity. The opportunity's own scores, the date and the shape's examples
   are no source. An item that fails is left out, and a brief missing a required field is not sent, its reasons kept
   for the next question. A pack too large for the question (18,000 characters) gives way in its evidence only (the
   excerpts first, then items from the end, each one's label leaving `may_cite` with it); the check still reads the
   whole pack; a change's pack first lets go of the site's other page patterns (`existing_pages.site_patterns`), never
   the relevant ones. Then
   `POST /api/demand/opportunities/{id}/brief` `{"body", "markdown", "engine", "cost_usd", "run_id"}`, the body in the
   tracker's shape for the lane; the target, the queries, impressions, positions and clicks, the expected gain, the
   revenue per visit, who does the work, the test's bar and the trial's budget are the tracker's, never sent. A 422
   (with its reasons) is said in the summary and the reasons go back to the model at the next try. Spend:
   `AGENT_RADAR_BRIEF_BUDGET` (USD 0.40) for each brief's question, sized to the remaining weekly and per-run headroom (the site's `per_run_usd`, or `AGENT_RUN_BUDGET_USD`), counting all the radar spent in that run: on
   Monday the clustering and the panels come first, and the briefs get what they leave. A brief's `cost_usd` is
   every engine asked for it (one whose answer could not be used included). At most `AGENT_RADAR_BRIEF_TRIES` (2)
   questions a week for one opportunity. Briefs not written (the budget, a model that could not answer) are owed to
   the next hourly tick (`radar.owed`): after its owner run, the tick reads the top eight again and writes them under
   a run of its own ("Gaffer, demand briefs"), opened only when a model is about to be asked, never when the
   week's budget is spent. Once the week's pass has written its set, every hourly tick also reads the top eight (one
   request, no model unless one is due) and writes a brief the tracker says is due (`brief_due`, its reason in
   `brief_due_why`: say a change brief written before the brief pack had the site's pages), within the week's tries;
   one whose tries are spent waits for next week without a word. A brief paid for but not stored
   (`radar.brief_pending`) is sent again as it was at the next tick, never asked for again, and let go after 28 days.

   By hand, `run.sh briefs` does the same now, with no portfolio pass and no owner run: each brief the tracker says is
   due gets up to `AGENT_RADAR_BRIEF_TRIES` questions in one run whatever the week's tries so far (as `owner SLUG` by
   hand is not held by the daily count), a refusal's reasons going into the next question, inside the brief budget,
   the week's budget and the run's cap. With nothing due it asks nothing and opens no run.
8. **The outcome of a handed change, at every pass.** the owner's Hand to <Site> on the Demand page turns a change brief
   into a task on the site (worked first by its owner, or the owner's when no owner is on) and the opportunity's state
   becomes `handed`. Four weeks after that task closes (the tracker's `handoff.outcome_due_on`), the runner asks the
   tracker to write the outcome (`POST /api/demand/opportunities/{id}/outcome` `{"run_id", "author": "agent"}`): the
   tracker measures the Search Console clicks for the brief's queries before (kept at Hand to) and after, and writes
   them into the opportunity and, as a review note, into the site's notes, which its owner brief carries
   (`radar_outcomes`). Written once (`radar.outcomes`); no model. One the tracker cannot write yet (no clicks for the
   queries now, or not due by its own date) is said once, tried daily, and let go after six weeks: a figure is never
   made up.
9. The pass's run gets the radar's lines in its summary, 600 characters at most with a link to the Demand page (the
   lanes' names, the briefs written and left, the outcomes), and the tracker records each call's cost as it finishes.

`state/schedule.json` keeps the radar's week, its read time, how far the week got, the tests reviewed or waiting for
figures, the panels and briefs still to store, the briefs owed this week and each one's tries, what each brief rested
on, the tracker's last refusal of each, and the outcomes written. `run.sh check` says how far this week's radar got,
the briefs owed, and whether the tracker answers `GET /api/demand/signals`.

The owner prompt (`owner_prompt.md`) tells each site's owner to work its brief's `assigned` tasks first (ship what its
level allows, else propose), to close one only once its change is live, and to read `radar_outcomes`; `brief_json()`
puts `assigned`, `assigned_total`, `assigned_rule` and `radar_outcomes` at the top of the attached brief, each task's
detail cut at 3,000 characters, so the 12,000-character cut never takes them.

## Operator controls

The tracker returns `403` when a worker credential tries to change authority, including budgets, scope,
pause/resume, site-owner settings, delegated limits, or an approval decision. The full policy is in
`app/access.py`. The runner also reports commands that name selected operator endpoints in its run summary.
Give the worker only its `SP_AGENT_TOKEN`. The operator access token and spending approval key belong on
the web service and with the operator.

## Engines

`AGENT_ENGINES` is the chain, in order. The default is `claude,codex,kimi,deepseek`.

| Engine | What runs | Model | Credential | Run it gets |
|---|---|---|---|---|
| `claude` | Claude Code, your Claude account | `opus` | `secrets/claude.env` | full |
| `codex` | Codex CLI, the ChatGPT subscription | `gpt-6-astra` | a sign-in kept in `state/home/.codex/` | audit and propose only |
| `kimi` | Kimi Code CLI, the Kimi subscription | `k3.1-pro` | a sign-in kept in `state/home/.kimi-code/` | audit and propose only |
| `deepseek` | Claude Code pointed at DeepSeek's API (paid by the token) | `deepseek-v4-pro` | `secrets/deepseek.env` | audit and propose only |

**Which engine runs.** An engine with no credential is passed over without a word. Before anything starts:

- `claude`: one Haiku turn with no tools (about 500 tokens, two seconds) reads the account's weekly usage.
  At or over `AGENT_CLAUDE_WEEKLY_CAP` (85), or refused, and it is skipped. (The account's token may only run
  models, so the usage endpoint refuses it; this is the one reading the token can get.)
- `deepseek`: the balance is read. Under `AGENT_DEEPSEEK_MIN_USD` (5) and it is skipped.
- `codex`: `codex login status`. `kimi`: the sign-in file exists. Their limits are only known once they run.

After a failed start, the next engine takes the run only if the first one **could not run**: a refused or
expired token (401, 403), a usage or rate limit, a spent balance, an overloaded model, a missing CLI, or an exit
within `AGENT_QUICK_EXIT_SECONDS` (45) without running a single command. It never takes over a run that
**started**: any action logged for the run (`GET /api/actions?run=<id>`), any command the engine ran, a closed
run or a timeout means the run ends there, and no second engine can repeat what the first one logged.

**What a fallback run may do.** Engines not listed in `AGENT_FULL_ENGINES` (default `claude`) get the same
prompt and rule book plus a section that limits them to audits and proposals: nothing is pushed, merged,
deployed or submitted, approved actions are left for the next full run, and the detail-fill and inbox steps are
skipped. The GitHub token is not put in their environment at all, and their limits are lower (80 steps,
3 projects, 12 actions, 5 approvals). To give an engine the full run, add it: `AGENT_FULL_ENGINES=claude,codex`.

**Where it shows.** The run's `engine` field names the engine that did the run. A fallback run's summary ends
with one line saying which engine ran and why each earlier one was skipped. The Agent page's runner report
(`model`) lists the chain.

**Turning an engine off.** Take it out of `AGENT_ENGINES` (the `Dockerfile`, or `AGENT_ENV_FILE`) (`AGENT_ENGINES=claude`
turns every fallback off), or take its credential away:

```bash
rm $AGENT_ROOT/secrets/deepseek.env
rm $AGENT_ROOT/state/home/.codex/auth.json
rm $AGENT_ROOT/state/home/.kimi-code/credentials/kimi-code.json
```

`run.sh check` lists every engine as `ready`, `no credential` or `unavailable (why)` without running a model.

## Limits

| Limit | Where |
|---|---|
| One run at a time, at most one run a tick, 45 minutes a run | `run.sh` (lock), `run.py` (`tick`), `Dockerfile` (`AGENT_TIMEOUT_MINUTES`) |
| Portfolio pass: 150 steps; 6 projects, 30 actions, 8 approval requests, 5 detail fills, 10 inbox items | `Dockerfile` (`AGENT_MAX_TURNS`, `AGENT_MAX_PROJECTS`, `AGENT_MAX_ACTIONS`, `AGENT_MAX_APPROVALS`, `AGENT_MAX_FILLS`, `AGENT_MAX_INBOX`), stated in `prompt.md` |
| Site owner: 100 steps, its one site, 15 actions, 5 approval requests; 8 owner runs a day | `Dockerfile` (`AGENT_OWNER_MAX_TURNS`, `AGENT_OWNER_MAX_ACTIONS`, `AGENT_OWNER_MAX_APPROVALS`, `AGENT_OWNER_DAILY_MAX`), stated in `owner_prompt.md` |
| A weekly budget and a per-run budget in dollars | the site (`GET /api/agent/budget`); `AGENT_RUN_BUDGET_USD` can lower the per-run allowance |
| Each owner's weekly budget in dollars (by stage) | the site (`GET /api/agent/owners`, `remaining_usd`; `POST /api/agent/runs` answers 409 when it is spent) |
| Real money (launch budget, maximum drawdown) | the site only, set by the owner; the agent may propose, record actuals and stop |
| What it may do alone and what waits for the owner | `docs/GROWTH.md`, enforced by the API (409 until approved) |
| Per project: `auto`, `propose`, `off` | the project's Settings tab |

Set a weekly budget, a per-run budget, or both on the **Gaffer** page before the first model run.
Clearing both switches model work off. If the budget is unreadable the runner logs a skip.
Only the operator can allow unpriced engines, using the **Unpriced engines** control on the same page.
The opt-in also covers custom Claude model names and models that previously completed without reporting a price.

| Engine | Time and turns | USD accounting |
|---|---|---|
| Claude | Timeout and `--max-turns` | Reports list-price usage. `--max-budget-usd` can overshoot by the cost of the final turn. |
| DeepSeek | Timeout and Claude Code's turn limit | Cost is inferred from the balance before and after each call. Other users of the key can affect the reading. The CLI's USD stop uses an estimated price. |
| Kimi | Timeout and `KIMI_LOOP_MAX_STEPS_PER_TURN` | Opt-in only. Cost unknown. |
| Codex | Timeout. The step limit is a prompt instruction. | Opt-in only. Cost unknown. |

Before every model call the tracker reserves an estimate against the week, the run and any site-owner budget.
The main engine reserves up to $1 against its expected usage. Its CLI receives the available headroom.
The usage probe requests $0.01. Panel views, radar grouping and briefs reserve their individual call budgets.
An unpriced panel view holds $0.05 while running. These figures govern admission. Actual usage can exceed them.

Settlement replaces each hold with the reported charge. The weekly spend figure sums known costs.
A run with any unpriced work shows **cost unknown**, even if another call in it reported a price.
Interrupted calls without a final cost report, including a missing DeepSeek balance reading, keep their holds
across restarts and week boundaries. To reconcile one, inspect
`GET /api/agent/runs/{run_id}/calls`, confirm the provider charge and send it as `cost_usd` to
`PATCH /api/agent/calls/{call_id}`. Use `null` for confirmed unpriced usage. Repeating a settlement is safe.

## Stopping it

- **Pause**: the "Pause the agent" button on the site's Agent page. No run starts until it is resumed.
- **Budget**: when the site's weekly budget is spent, no run starts until the week turns. When one site's owner
  budget is spent, that site gets no owner run until the week turns.
- **One site**: switch its owner off on the site (`owner_enabled`); the tick never picks it again.
- **Stop on the machine**: `touch $AGENT_ROOT/STOP` (remove the file to allow runs).
- **Remove the schedule**: delete the cron lines (or your scheduler's job).
- **Take the token away**: `rm $AGENT_ROOT/secrets/claude.env`.

## What it can reach

The worker can reach the tracker and public internet. Engines run as the same user in one container,
with writable `/state` and `/work` and the entire read-only `/run/agent-secrets` mount. The runner
selects provider variables per engine, but an engine with shell access can read other providers' mounted
credentials and the shared login home. Treat every enabled engine as trusted with those files.

For a full run, the launcher can put a GitHub token from `secrets/github.env` into the environment.
Scope it to the side-project repositories the worker needs.

```bash
(umask 077; read -rsp "GitHub token: " T; printf "GH_TOKEN=%s\n" "$T" > $AGENT_ROOT/secrets/github.env)
```

### Credentials for the engines

**claude.** A Claude Code OAuth token (`claude setup-token`) in `secrets/claude.env` (mode 0600):

```bash
(umask 077; read -rsp "Claude Code token: " T; printf "CLAUDE_CODE_OAUTH_TOKEN=%s\n" "$T" > $AGENT_ROOT/secrets/claude.env)
```

**deepseek.** An API key in `secrets/deepseek.env`. Make a key for the agent alone at platform.deepseek.com, so it
can be revoked on its own:

```bash
(umask 077; read -rsp "DeepSeek API key: " T; printf "DEEPSEEK_API_KEY=%s\n" "$T" > $AGENT_ROOT/secrets/deepseek.env)
```

**codex** and **kimi** sign in with a browser and then renew their own tokens, so their sign-in has to live
somewhere the CLI can write: the engines' home, `state/home`, not the read-only `secrets/`. Sign in on the agent's
machine itself, in the agent's image. Each command prints a link and a one-time code to open in any browser; nothing
secret is typed or shown. Do not copy `~/.codex/auth.json` or `~/.kimi-code/credentials/` from another machine: both
hold a renewing token, and two machines renewing the same one can sign each other out.

```bash
docker run --rm -it --user "$(id -u):$(id -g)" -v $AGENT_ROOT/state:/state --entrypoint codex sideprojects-agent:latest login --device-auth -c cli_auth_credentials_store=file
```

```bash
docker run --rm -it --user "$(id -u):$(id -g)" -v $AGENT_ROOT/state:/state --entrypoint kimi sideprojects-agent:latest login
```

Codex's device sign-in has to be allowed first, once: enable device code login in ChatGPT's security settings.
Add `--region ...` if your Kimi account is not in the default region.

The agent runs with permission prompts off and reads public web pages, so a page could try to steer it. Prompts instruct it to treat page content as data. DeepSeek and Kimi are third-party services whose providers
see the brief and pages supplied to their models.

## Settings

Defaults in the `Dockerfile`; override any in a file named by `AGENT_ENV_FILE` (passed to `docker run --env-file`).
The image overrides some Python defaults, including the per-view panel budget. The tracker's address is `SP_API` (from inside the container), the console's
`SP_SITE_URL` (for links), and `SP_AGENT_TOKEN` for tracker authentication. Use a worker-specific env file.

| Variable | Default | What it is |
|---|---|---|
| `AGENT_ENGINES` | `claude,codex,kimi,deepseek` | The chain, in order |
| `AGENT_FULL_ENGINES` | `claude` | Engines trusted with the full run; the rest audit and propose only |
| `AGENT_CLAUDE_WEEKLY_CAP` | `85` | Percent of the main account's week above which `claude` is skipped |
| `AGENT_DEEPSEEK_MIN_USD` | `5` | Balance under which `deepseek` is skipped |
| `AGENT_MODEL`, `AGENT_CODEX_MODEL`, `AGENT_KIMI_MODEL`, `AGENT_DEEPSEEK_MODEL` | `opus`, `gpt-6-astra`, `kimi-code/k3.1-pro`, `deepseek-v4-pro` | Each engine's model |
| `AGENT_CODEX_EFFORT` | `high` | Codex reasoning effort |
| `AGENT_MAX_TURNS` | `150` | Step cap for a full run |
| `AGENT_REDUCED_MAX_TURNS` | `80` | Step cap for a fallback run |
| `AGENT_TIMEOUT_MINUTES` | `45` | Wall-clock cap for the whole run, whichever engines it tries |
| `AGENT_MAX_PROJECTS`, `AGENT_MAX_ACTIONS`, `AGENT_MAX_APPROVALS` | `6`, `30`, `8` | Per-run limits in the prompt |
| `AGENT_MAX_FILLS`, `AGENT_MAX_INBOX` | `5`, `10` | Bookkeeping limits in the prompt (0 on a fallback run) |
| `AGENT_OWNER_DAILY_MAX` | `8` | Owner runs opened a day (UTC) by the tick; `owner SLUG` by hand is not held by it |
| `AGENT_OWNER_MAX_TURNS`, `AGENT_OWNER_MAX_ACTIONS`, `AGENT_OWNER_MAX_APPROVALS` | `100`, `15`, `5` | An owner run's limits (a fallback engine gets at most 80 steps, 12 actions, 5 approvals) |
| `AGENT_PORTFOLIO_AT` | `06:30` | UTC time from which the day's portfolio pass is owed |
| `AGENT_RUN_BUDGET_USD` | not set | An additional per-run limit once a tracker budget is set |
| `AGENT_PANEL_TIMEOUT_SECONDS` | `300` | A model panel view still running then is dropped |
| `AGENT_PANEL_VIEW_BUDGET_USD` | `1` in Docker, `0.5` in Python | Claude Code's `--max-budget-usd` for one panel answer, at most (less when the week has less left) |
| `AGENT_PANEL_SECOND_CLAUDE_MODEL` | `sonnet` | The second Claude model when Claude answers a panel alone |
| `AGENT_PANEL_MAX_SITES`, `AGENT_PANEL_SITES` | `5`, not set | The monthly forecasts' focus sites: the first N owners, or these slugs |
| `AGENT_FORECAST_DAYS` | `3` | The monthly forecasts are owed on days 1 to N of a month (UTC) |
| `AGENT_RADAR_CLUSTER_BUDGET_USD` | `1` | Claude Code's `--max-budget-usd` for the radar's grouping question, at most (less when the week has less left) |
| `AGENT_RADAR_TIMEOUT_SECONDS` | `600` | The grouping question's time limit |
| `AGENT_RADAR_TRIES` | `3` | Passes a week that may ask a model for the radar |
| `AGENT_RADAR_MAX_OPPORTUNITIES` | `12` | Opportunities written a week, at most |
| `AGENT_RADAR_PACK_CHARS` | `18000` | Characters of signals and earlier opportunities in the grouping question (the whole question never passes 25,000) |
| `AGENT_RADAR_MIN_VISITS` | `100` | Visitors a demand test needs before its sign-up rate is judged |
| `AGENT_RADAR_BRIEF_BUDGET` | `0.40` | Claude Code's `--max-budget-usd` for one brief's question, at most (less when the week or the run has less left) |
| `AGENT_RADAR_BRIEF_TRIES` | `2` | Questions a week for one opportunity's brief |
| `AGENT_RADAR_BRIEF_PACK_CHARS` | `18000` | Characters of the tracker's brief pack shown in one brief's question (its longest lists give way first; a change's pack carries the site's existing pages) |
| `AGENT_RADAR_BRIEF_TIMEOUT_SECONDS` | `300` | One brief's question's time limit |
| `AGENT_GIT_NAME`, `AGENT_GIT_EMAIL` | `Gaffer (growth agent)`, `gaffer@noreply.example.com` | The author and committer of every commit an engine makes |
| `AGENT_QUICK_EXIT_SECONDS` | `45` | A failure this fast with no command run counts as "could not run" |
| `AGENT_SCHEDULE` | not set: worked out from the settings above | Text for the Agent page |

## Changing it

Edit the files here, run the tests, then `./agent/deploy.sh` (builds the image where the agent runs, here or over ssh
with `AGENT_SSH=user@host`, and runs `run.sh check`).

```bash
python3 -m unittest discover -s agent/tests     # or: python3 -m pytest agent/tests -q
```

`agent/tests/test_owner_runner.py` runs the runner against a fake site on a local port (no model, no engine): tick
selection, the daily maximum, 409s, the pause switch, the owner prompt (including one built from a brief in the
exact shape tracker-owner sends), spend trials and the business case, the spend envelope wording, the owner's switches and
the tripwire, privacy, and the Monday line.

`agent/tests/test_panel.py` covers the model panel and Gaffer's identity, with a fake site and fake engines (an
in-process asker, and fake `claude`, `codex` and `kimi` programs put first on PATH for the real subprocess path):
views asked in parallel and blind, skipped and dropped engines, strict JSON, timeouts, low diversity, cost totals,
the tracker refusing unknown fields, the monthly schedule and scoring, the prompts, the commit author, and panel costs
added to a run.

`agent/tests/test_radar.py` covers the demand radar with fake engines and a fake tracker as strict as the real one
(unknown fields refused, `state`, ranking by score, `demand:<key>` subjects, an integer `panel_id`, measured counts in
a review): the Monday pass end to end (signals since the last radar, every source read in full, one no-tools question
as Gaffer, what is written, the tracker's top five panelled and attached, the run's summary and cost), Codex and Kimi
never sent the signals, no signal text in a panel's pack, evidence only from signals, unknown parts left unknown,
nothing decided coming back, no personal data sent or stored, fit a bonus and never a filter, the question's and the
summary's size, retries within the week, panels never paid for twice, the demand test reviews against their bar, the
ledger and the check. `agent/tests/test_radar_contract.py` sends the same requests to the tracker's real demand
routes on a temporary database, with the owner's Test this sent as the console sends it and the day-7 figures measured by
the tracker itself; it is skipped only where those routes or FastAPI are missing (`SP_TRACKER_ROOT=<checkout>` runs it
against another checkout). Its part-2 tests (lanes, the top eight, a brief for each that the tracker takes as sent,
no brief written twice, a site whose owner is on but which is still being built never costing the week's set, the
tracker's own 422 for a lane answered by sending the set again without it, a lane kept in a later week that gives
none, and a handed change's outcome four weeks after its task closes) run where the tracker has
`app/logic/radar_briefs.py`; with `app/logic/radar_pages.py` (each host's sitemap a fixture, never the network), a
change's question carries the site's existing pages, and an add for a page that exists is refused by the tracker and
asked again with its reason at the next tick.

`agent/tests/test_radar_briefs.py` covers part 2 with fake engines and a fake tracker shaped like the tracker unit's
(its lane check included): the lanes the pass sends, only live projects offered and accepted (with or without an
owner), a lane the tracker refuses sent again without it (and an older tracker that refuses lanes), a refusal of
anything else still a failure, an earlier lane kept, nothing handed coming back, the top eight by lane (never a handed
one) and the runner's own ranking by `expected`, a brief for each of the eight from a no-tools question as Gaffer,
every claim cited and each figure from what it cites or the tracker's measures (never the opportunity's own score),
what the tracker measures never sent, a brief that cannot stand never sent and asked for again with its reasons, the
tracker's refusal said and fed back, briefs written again only when the evidence or lane changed, a brief's cost
counting every engine asked, the brief budget, the week's budget and the run's cap (counting all the radar spent in
the run), the briefs left written at the next hourly tick under a run of their own (none opened when nothing is owed
or the week is spent), a paid-for brief stored without asking again, Codex and Kimi never asked, a big brief pack
giving way in its evidence only, the outcome of a handed change (once, never before four weeks or with an open task,
never a made-up figure, let go after six weeks), the owner prompt's assigned tasks and `brief_json()`'s order. Its
`ExistingPages` tests: a change's question carries `existing_pages` and the rule, each page item's kind, a brief the
tracker says is due written at the next hourly tick though none was owed (none when its tries are spent), and
`run.sh briefs` by hand (a refusal fed into a second question in the same run; nothing asked when nothing is due).

Logs: `tail $AGENT_ROOT/state/logs/runner.log`; each engine's full output for a run is
`state/logs/run-<id>-<engine>.jsonl` (and `.err`).

The schedule: `./agent/schedule.sh` prints the two cron lines (the hourly tick and the Monday summary). `deploy.sh`
never changes a schedule.
