---
name: sideproject
description: Put a project on your Side Project Tracker ($SP_URL) and keep it up to date from any folder - what it is, where it lives, how it earns, its tasks, its launch, its growth charter and site owner, its launch budget and maximum drawdown, its archive. Use for "/sideproject", "track this", "is this tracked?", "what's left on this project", "mark it launched", "archive this project", "how is <project> doing", "how are we doing against the revenue target", "who owns <site>", "give <site> a launch budget of £X with a maximum drawdown of £Y", "what have we spent". Also "/sideproject work task|action ID" (the console's Open in Claude Code button). Also use it WITHOUT being asked whenever a session starts a new project of the owner's own, gives one its first public URL or deploy, adds a domain, switches on payments or ads, or finishes a piece of work that was a task on the tracker. Never for work that is not a side project (a day job, client work) or home infrastructure.
---

# /sideproject: track it, and keep it tracked

The owner's side projects live on one tracker at `$SP_URL` (default <http://127.0.0.1:8765>; send `SP_AGENT_TOKEN`
when it has one). It tracks revenue in GBP against an optional monthly target and includes Gaffer, the growth agent. A project that is not on the tracker gets no uptime
checks, no audit, no revenue line and no agent. This skill is how a project gets on, and stays right.

Everything goes through one script (standard library only):

```bash
SP=~/.claude/skills/sideproject/scripts/sp.py
python3 $SP here            # start here, every time
```

**Opened with `/sideproject work task <id>` or `/sideproject work action <id>`?** the owner pressed "Open in Claude Code" on
the tracker. Skip everything else and follow "Work one item with the owner" below.

The site answers only at home or on the VPN. Away from both, reads fail with a plain message and writes are
queued in `~/.sideprojects/queue.jsonl`. The next `sp` command retries them in order. A timeout, HTTP 408, 429
or 5xx pauses the queue and new writes wait behind it. Only one command flushes at a time. Writes added
during a flush, including session events from the item opener, stay in order for the next flush. Tell the owner when
something was queued rather than sent.

## What counts as a side project

The owner's own products, sites, games, small pages, APIs, open-source repositories and ideas. **Not** work for an employer or
clients, not home infrastructure, not a private personal utility that will never have a
public face. If `sp here` says "NOT TRACKED" in one of those, leave it untracked and say why in one line.

## When to act without being asked

| What just happened | Do |
|---|---|
| A new project folder of the owner's own was created, or first commit | `sp here`; if not tracked, `sp add` as `idea` or `building` |
| First deploy, or it got a public URL | `sp launch SLUG --url https://...` (sets live, launch date, host; starts the first checks; starts the site owner and drafts its charter, see below) |
| A domain or extra host was added | `sp host SLUG add example.com` |
| Payments or ads were switched on | `sp set SLUG revenue_model=subscriptions` (or `ads`, `one-off`, `affiliate`) and tell the owner which money feed needs connecting (below) |
| Work that was a task on the tracker is finished | `sp done TASK_ID` |
| the owner decided something that changes the project's direction | `sp note SLUG "title" --body "..." --decision` |
| The project is finished with, parked for good, or replaced | ask the owner, then `sp archive SLUG` |

Say in one line what you changed on the tracker. Do not ask first for the rows above (except archive): the owner
asked for this to happen by itself.

## Adding a project

`sp here` prints what the folder says about itself (git remote, host names in `fleet.app.yaml`, `hl.json` or
`CNAME`) and the families already in use. Fill the rest from the README and the code, not from guesses:

```bash
python3 $SP add --name "Tall Tale" --kind game --status building \
  --category "Games and kids" --tagline "Rank your team by height" \
  --revenue-model none --host talltale.example.com
```

- `--kind`: product (meant to earn), site, game, api, oss, tool, idea.
- `--category`: reuse a family from the list `sp here` printed. Make a new one only when none fits.
- `--status`: idea, building or live. `live` sets the launch date to today.
- `--revenue-model`: ads, subscriptions, one-off, affiliate, or none. Leave it out when it is not decided:
  an empty value is honest, and the tracker shows it as a decision waiting for the owner.
- The folder becomes the project's path, and its git remote its repository, automatically.

A project that is meant to earn shows up in the growth agent's work the same day. One that is not is tracked
(uptime, audit, traffic) and agent work depends on the configured scope.

## Keeping it right

```bash
python3 $SP set SLUG status=live tagline="..." category="Business tools" priority=2
python3 $SP task SLUG "Add the pricing page" --kind growth --lane now          # --owner agent hands it to the agent
python3 $SP metric SLUG subscribers 41                                          # a number no collector can see
python3 $SP metric SLUG revenue_gbp 12.50 --day 2026-11-19                      # money with no feed (Amazon Associates)
python3 $SP list --earning         # the projects that earn, by revenue
python3 $SP revenue                # the target, the total, and each earning site
python3 $SP progress-export --config public-progress.json  # regenerate the public revenue page
```

`sp here` and `sp status SLUG` show the gaps the daily audit found ("missing: Analytics, Sitemap ...").
When you are already working in that project and a gap is a small, safe change in the code in front of you
(the shared page-view loader on a public site, a sitemap, a title and description, a share image), fix it as
part of the work and let the next audit confirm it. Do not go looking for gaps in other projects.

## Site owners and the charter

Every launched site gets an owner: the growth agent's run in charge of that one site (rules in the tracker's
`docs/GROWTH.md`, "Site owners"). `sp launch` starts it:

- turns the owner on at level 1 (propose), daily for priority 1 or 2 and weekly otherwise, with a kill date of the
  launch day plus 74 days (two weeks of launch kit, then 60 days of the channel); the tracker sets the stage;
- drafts the charter from `templates/GROWTH.md` and the tracker (Buyer, Goal, Channel, Till, Stage, Autonomy level,
  Budget, Kill date, Never), marking what nobody knows "Owner to fill";
- writes it as `GROWTH.md` in the project's folder when the tracker knows the folder and it is on this machine. It
  never overwrites a `GROWTH.md` already there and never commits. **Tell the owner the file is there, uncommitted, for them
  to correct and commit.** Do not commit it for them unless they ask.

`--no-owner` launches without one (a game made for the children, say). A project with `agent_mode: off` never gets
one.

```bash
python3 $SP owner SLUG                         # the owner: stage, level, budget, kill date, funnel, what waits
python3 $SP charter SLUG                       # the charter the tracker would draft today (writes nothing)
python3 $SP owner SLUG --charter GROWTH.md     # send a corrected charter
python3 $SP owner SLUG --stage 2               # pin the stage; --unpin lets the tracker classify it again
python3 $SP owner SLUG --cadence weekly --kill-on 2027-01-22     # --kill-on none clears it
```

Change an owner's settings only when the owner asks. `--level 2` before the owner has earned it (three merged changes in
a row with no harm) only creates an approval action: the owner approves it on the Agent page.

## Work one item with the owner (`/sideproject work task|action <id>`)

The owner opened this from the tracker's "Open in Claude Code" button, on a task of theirs in Now or Next or on something
Gaffer is waiting for them to approve. Do everything you can yourself, ask them only for what only they can do, and
record the session at the end when permitted (step 4), so the reason can be fixed and the next one goes to Gaffer.

The button gives each item one session of its own: it runs in herdr (the session "sideprojects") with Remote Control
on, so the owner can leave it and come back from iTerm, claude.ai or the Claude app, and pressing the button again brings this
same session forward. It stays open until step 5 closes it.

### 1. Load the item

```bash
python3 $SP work start task <id>        # or: work start action <id>
```

It prints the item, its project and folder, the charter's Buyer, Goal and Channel, Gaffer's latest run summary for
that project, notes and actions that name the item, earlier sessions on it and what it waits on, and logs that the
session started when permitted. If the brief says read-only, leave session logging to the operator and skip
step 4. For a validation page on a `propose` project, submit `page_url` and `started_on` together as the task
describes. A `202` means the operator must approve the start on the Gaffer page before the clock runs.
If the tracker cannot be reached, say so and stop.

### 2. Tell the owner, in two or three lines, what you need from them

Start with the one thing only they can do: a decision, a sign-in, their phone, a secret, an approval. If the item turns out
to need nothing from them, say so and do it yourself, then record it as `--needed agent` in step 4.

The usual rules hold:
- Anything outbound (an email, a post, a message, a pull request on someone else's repository) goes only on their
  "send" of the exact text.
- Secrets never go in chat: they type them into the tool or dialog that needs them.
- No `rm -rf`.
- Never touch a folder listed in `SP_SESSION_EXCLUDE`, even if a path points there.
- Never approve or reject an action yourself (`/api/actions/{id}/approve` is their button on the Gaffer page). For an
  action, help them decide, then they press Approve or Reject.

### 3. Work it with them

An ordinary interactive session. Keep it short, and finish the item here if you can.

### 4. Record it before you stop when permitted

```bash
python3 $SP work end task <id> --needed <hands|secret|judgement|access|agent> \
  --outcome <done|partial|parked> --note "<what was done, one or two sentences>" [--fix "<what would let an agent do it next time>"]
```

Pick `--needed` honestly: what the session really needed from the owner, not what the item claimed.

| needed | when |
|---|---|
| `hands` | only they could physically do it: sign, log in, use their phone, touch hardware |
| `secret` | a password, a token, or an account approval only they can give |
| `judgement` | a real decision only they can make |
| `access` | the agent lacked a tool, permission or standing approval it could be given |
| `agent` | an agent could have done it alone: its brief, its rules or the parking were wrong |

- `access` and `agent` must have `--fix`. It files a task "Session learning: <fix>" on the project for Gaffer (or for
  the owner when the fix is something only they can do; say which with `--fix-owner owner|agent` when it is not obvious), and
  that site's owner reads it in its brief (`session_learnings`).
- If you are unsure between two answers, ask the owner one short question.
- `--minutes` is worked out from `work start` unless you pass it.

Then: a task that is finished, `python3 $SP done <id>`; one that is not, leave it where it is and say what is left in
the note. An action waits for the owner's Approve or Reject on the Gaffer page. The session appears on the Gaffer page's
"Claude Code sessions with you" card (this week against last week, with the reasons).

### 5. Close the session (last)

```bash
python3 ~/.claude/skills/sideproject/scripts/item_open.py finish task <id>     # or: finish action <id>
```

Only after step 4. Tell the owner in one line that the session closes in 20 seconds, then run it: herdr closes this session's
window 20 seconds later (so your last message stays readable) and the tracker stops showing "session running". Skip it
only if the owner asks to keep the session open. In a session opened another way (the button's "plain link") it says no
session is running and does nothing. It closes only the session it runs in: if it says "this is not the ... session",
the id is wrong; check it and do not add `--force` (that is for the owner closing a session from elsewhere).

## Money: launch budgets and the maximum drawdown (the owner's alone)

Each site can have a launch budget (what it may spend in total, on ads or anything else) and a maximum drawdown
(spend minus the revenue it brings in, since the budget was set). The portfolio has a maximum drawdown and a monthly
cap across every site. All of them start at £0, which means spending is off.

```bash
python3 $SP budget SLUG --launch 200 --drawdown 50                  # ask for one site's envelope
python3 $SP budget --portfolio-drawdown 300 --monthly 100           # ask for the portfolio caps
python3 $SP spend                                                   # every envelope, spend, drawdown, headroom
python3 $SP spend SLUG                                              # one site: its envelope, items, what waits
```

- **Run `sp budget` only with figures the owner has said themselves, in this conversation, and quote their words back.** Never
  choose, round up or suggest a figure into the command.
- `sp budget` only asks. The tracker turns it into an approval action and nothing changes until the owner presses Approve
  on the Gaffer page (`$SP_URL/#/agent`). This skill never approves anything.
- An authenticated CLI uses the agent credential. Use the operator console to set budgets, change owner settings or decide approvals.
- Spending itself is proposed by each site's owner as a trial of at most 7 days with a business case, approved by
  the owner, managed by the owner for the week and reviewed at the end. `sp spend` shows where each stands.

## Money feeds (what the owner has to do, once per account)

Revenue reaches the tracker through the daily stats files (the tracker's `SP_PULSE_DIR`, written by the owner's own job;
`docs/API.md`, "Daily stats files"):

- **AdSense** and **Stripe** are connected in that job, one restricted read-only key per Stripe account. Never ask
  for a key in the chat. A new Stripe account also needs pointing at its project on the tracker's Sources page.
- Anything else (Amazon Associates, an app store): `sp metric SLUG revenue_gbp <amount> --day <date>`.

## What not to do

- Do not delete a project (`archive` keeps its history; deletion is the owner's, on the site).
- Do not approve or reject the agent's proposals, change the agent's budget or scope, or change the revenue
  target: those are the owner's, on the Agent and Revenue pages.
- Do not ask for a launch budget, drawdown or portfolio cap the owner has not named, and never approve one.
- Do not commit the `GROWTH.md` that `sp launch` wrote unless the owner asks: it is theirs to correct first.
- Do not put a secret, a key or a customer's details in a tagline, a task or a note.
- Do not track work for an employer or clients, home infrastructure or other people's repositories.
