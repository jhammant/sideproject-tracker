# Open in Claude Code on the Mac: one session per item (optional)

The console's "Open in Claude Code" button can start, or bring forward, one Claude Code session per tracker item.
This folder is the Mac side: a tiny app that claims the `sideprojects-item://` link scheme and hands each link to
`skills/sideproject/scripts/item_open.py`. It needs macOS, iTerm, Claude Code and herdr (which keeps the sessions
alive). Without it the console still offers Claude Code's own `claude-cli://` link.

## How a click works

1. The tracker's "Open in Claude Code" button links to `sideprojects-item://open?kind=task&id=313`. The console logs
   nothing for it (step 4 does).
2. macOS hands the link to **Side Project Tracker Item.app** in `~/Applications`, a small AppleScript applet that runs
   `item_open.py open-url <link>` in the background and logs to `~/Library/Logs/sideprojects-item.log`.
3. `skills/sideproject/scripts/item_open.py` refuses anything that is not exactly that link, asks the tracker for the
   item (`GET /api/sessions/brief`) and refuses it unless it still carries an Open in Claude Code link (your task in
   Now or Next, or an action waiting for your approval that is not a money approval). A refusal shows a Mac
   notification and starts nothing.
4. In the herdr session `sideprojects` it starts, or finds, the item's session: a workspace labelled
   `task-313 <title>` in the project's folder (never under an `SP_SESSION_EXCLUDE` folder), a Claude Code agent named `task-313`
   started with `--remote-control`, and `/sideproject work task 313` typed in and not sent. When Claude opens on a
   question first (trust this folder, new MCP servers), the prompt is typed once its input box shows, within about
   four minutes of the start; later it is dropped, so it never lands in something you are typing. A start (only a
   start) is logged on the tracker as `opened` (`POST /api/sessions`, `where` `link`):
   bringing a running session forward is not a new session.
5. It opens an iTerm window attached to that agent (or brings iTerm forward if one already shows it). Closing the
   window leaves Claude running; it is also at claude.ai/code and in the Claude app.
6. It reports the running sessions to the tracker (`PUT /api/sessions/live`), so the item shows "session running"
   and its claude.ai link. A second click finds the live session and brings it forward; two quick clicks start one.
7. At the end, `/sideproject work` records the session (`sp work end`) and runs `item_open.py finish task 313`, which
   closes the item's workspace 20 seconds later. Run from a herdr pane, `finish` closes only the session it runs in
   (herdr's `HERDR_SESSION` and `HERDR_PANE_ID` must match the item's): a session that names the wrong id is refused
   rather than closing another item's session. `--force` closes it from elsewhere.

Commands, all JSON out:

```bash
I=~/.claude/skills/sideproject/scripts/item_open.py
python3 $I open task 313            # start or find; --no-focus leaves iTerm alone
python3 $I status                   # what runs, with claude.ai links; reports it to the tracker (--no-push: not)
python3 $I finish task 313          # close it 20 s from now (--delay S; --force from another herdr pane)
HERDR_SESSION=sideprojects herdr agent attach task-313    # look at one by hand
```

State on the Mac: `~/.sideprojects/item-sessions.json` (agent name to pane, workspace, claude.ai link) and a lock file
beside it.

## Set-up

The live skill should be `~/.claude/skills/sideproject`, a link into your checkout of this repo, so `item_open.py` is
reached through it. Give `item_open.py` the same `SP_URL`, `SP_AGENT_TOKEN`, `SP_DEV_ROOT` and `SP_SESSION_EXCLUDE`
as the tracker (in the environment launchd gives the jobs below).

```bash
# 1. The herdr server for these sessions, kept alive by launchd (any job manager works): a LaunchAgent that runs
#    `herdr server` with HERDR_SESSION=sideprojects. Set HERDR_SERVER_JOB to its label so item_open.py can kick it.

# 2. Every 5 minutes, tell the tracker what runs (and type a prompt held back by a startup question): a LaunchAgent
#    (or cron line) running
python3 ~/.claude/skills/sideproject/scripts/item_open.py status

# 3. The link handler: builds ~/Applications/Side Project Tracker Item.app and registers sideprojects-item://
tools/item-handler/build.sh
```

Check it before and after:

```bash
tools/item-handler/build.sh --print     # the AppleScript and Info.plist changes, touching nothing
tools/item-handler/build.sh --check     # compiles the AppleScript only
```

## The manual check

1. On the tracker, pick a real task of yours in Now (or an action waiting for you) and press Open in Claude Code.
   The first time, macOS asks whether Side Project Tracker Item may control iTerm: allow it. Expect: one iTerm
   window with Claude Code in the project's folder, `/sideproject work task N` typed and not sent, and on the next
   page load "session running" and a claude.ai link on the item.
2. Press it again. Expect: the same session comes forward; `python3 $I status` lists one session for the item, and
   `HERDR_SESSION=sideprojects herdr workspace list` shows one workspace for it.
3. Open the claude.ai link: the same session.
4. `python3 $I finish task N`: the window closes 20 seconds later, and the item shows the button again.
5. A made-up link, `open 'sideprojects-item://open?kind=task&id=999999999'`, shows a "Not opened" notification and
   starts nothing.

## Undo

Remove the two jobs from step 1 and 2 (that stops the herdr server and every item session in it), then:

```bash
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -u "$HOME/Applications/Side Project Tracker Item.app"
rm -r "$HOME/Applications/Side Project Tracker Item.app"
```

The console keeps working without any of these: its "plain link" is Claude Code's own `claude-cli://` link.
