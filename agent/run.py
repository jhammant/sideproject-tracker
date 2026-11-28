#!/usr/bin/env python3
"""One run of Gaffer, the side-projects growth agent. Started inside the agent container by run.sh.

    run.py tick         the hourly tick: the day's portfolio pass if it is due (the first tick from 06:30 UTC),
                        otherwise one run for the first site owner the site says is due (at most 8 a day), then any
                        demand brief the radar still owes (radar.py, catch_up())
    run.py portfolio    one portfolio pass now (revenue, attention, tills across every project); on the first days of
                        a month it is followed by the model panel's revenue forecasts (panel.py, monthly()), and
                        once a week (the Monday pass) by the demand radar (radar.py), which also reviews any demand
                        test past its last day at every pass
    run.py run          the name the old 06:30 and 14:30 jobs use: the same as tick, so until ./schedule.sh replaces
                        them they give the day's portfolio pass and one owner run, and a leftover 14:30 job that
                        wins the lock from the 14:30 tick still does that tick's work
    run.py owner [SLUG] one owner run now: for SLUG, or for the first owner that is due
    run.py briefs       the demand briefs the tracker says are due now (radar.py, catch_up(by_hand=True)): no portfolio
                        pass and no owner run; whatever this week's tries so far, up to two questions each in one run
                        (a refusal's reasons go into the second), inside the brief, week and run budgets
    run.py weekly       ask the site to post the weekly summary to Discord (no model)
    run.py check        say what this container can reach and which engines are ready, and stop (no model, no run)

Nothing here decides what the agent does: that is the site's rule book (GET /api/agent/rules), prompt.md for the
portfolio pass and owner_prompt.md for a site's owner. This file only starts a run, bounds it (a step cap, a
wall-clock cap, a spending cap where the engine has one) and cleans up after it.

An engine is a headless agent CLI with a shell. AGENT_ENGINES lists them in order (default
"claude,codex,kimi,deepseek"). The first one that has a credential and can run now does the run. A later one is
used only when the earlier ones cannot run (no credential, a refused token, a usage or rate limit, the weekly cap,
an overloaded model) and never after an engine has started doing work: see decide().
Standard library only.
"""
from __future__ import annotations

import calendar
import http.client
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def env_float(name: str) -> float | None:
    try:
        return float(os.environ[name])
    except (KeyError, ValueError):
        return None


API = os.environ.get("SP_API", "http://sideprojects:8080").rstrip("/")
SITE = os.environ.get("SP_SITE_URL", "http://127.0.0.1:8765").rstrip("/")
TOKEN = os.environ.get("SP_AGENT_TOKEN", "")
HOST = os.environ.get("AGENT_HOST", "the agent host")
SCHEDULE = os.environ.get("AGENT_SCHEDULE", "")
SECRETS = Path(os.environ.get("AGENT_SECRETS", "/run/agent-secrets"))
STATE = Path(os.environ.get("AGENT_STATE", "/state"))
WORK = Path(os.environ.get("AGENT_WORK", "/work"))
HERE = Path(__file__).resolve().parent
OWNER_NAME = os.environ.get("SP_OWNER_NAME", "").strip() or "You"
OWNER_REF = "the owner" if OWNER_NAME == "You" else OWNER_NAME

STALE_AFTER = 3 * 3600                 # an open run older than this was abandoned (a crash, a reboot)

CHAIN = os.environ.get("AGENT_ENGINES", "claude,codex,kimi,deepseek")
FULL_ENGINES = os.environ.get("AGENT_FULL_ENGINES", "claude")      # the rest audit and propose only
MAX_TURNS = env_int("AGENT_MAX_TURNS", 150)
REDUCED_MAX_TURNS = env_int("AGENT_REDUCED_MAX_TURNS", 80)
TIMEOUT = env_int("AGENT_TIMEOUT_MINUTES", 45) * 60
MAX_PROJECTS = env_int("AGENT_MAX_PROJECTS", 6)
MAX_ACTIONS = env_int("AGENT_MAX_ACTIONS", 30)
MAX_APPROVALS = env_int("AGENT_MAX_APPROVALS", 8)
MAX_FILLS = env_int("AGENT_MAX_FILLS", 5)
MAX_INBOX = env_int("AGENT_MAX_INBOX", 10)
OWNER_DAILY_MAX = env_int("AGENT_OWNER_DAILY_MAX", 8)             # site-owner runs a day (UTC), one per tick
OWNER_MAX_TURNS = env_int("AGENT_OWNER_MAX_TURNS", 100)
OWNER_MAX_ACTIONS = env_int("AGENT_OWNER_MAX_ACTIONS", 15)
OWNER_MAX_APPROVALS = env_int("AGENT_OWNER_MAX_APPROVALS", 5)
PORTFOLIO_AT = os.environ.get("AGENT_PORTFOLIO_AT", "06:30")      # UTC: the first tick from then does the day's pass
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
CLAUDE_WEEKLY_CAP = env_int("AGENT_CLAUDE_WEEKLY_CAP", 85)        # percent of the main account's week
DEEPSEEK_MIN_USD = 5.0 if env_float("AGENT_DEEPSEEK_MIN_USD") is None else env_float("AGENT_DEEPSEEK_MIN_USD")
QUICK_EXIT = env_int("AGENT_QUICK_EXIT_SECONDS", 45)              # a failure this fast, with no tool call, did nothing
STOP_GRACE = 20                        # seconds an engine gets to write its last line after the time limit
PROBE_MODEL = os.environ.get("AGENT_PROBE_MODEL", "claude-haiku-4-5")
DEEPSEEK_URL = "https://api.deepseek.com"
# Engines commit under Gaffer’s name.
GAFFER = "Gaffer"
GIT_NAME = os.environ.get("AGENT_GIT_NAME", "Gaffer (growth agent)")
GIT_EMAIL = os.environ.get("AGENT_GIT_EMAIL", "gaffer@noreply.example.com")

# Variables that could carry a credential into an engine it does not belong to. Every engine starts without them.
CREDENTIAL_VARS = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
                   "ANTHROPIC_MODEL", "ANTHROPIC_SMALL_FAST_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL",
                   "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "OPENAI_API_KEY",
                   "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "KIMI_API_KEY", "KIMI_MODEL_API_KEY", "MOONSHOT_API_KEY",
                   "DEEPSEEK_API_KEY", "GH_TOKEN", "GITHUB_TOKEN", "SP_ACCESS_TOKEN", "SP_OWNER_KEY")


# ------------------------------------------------------------------------------------------------ engines

@dataclass(frozen=True)
class Engine:
    name: str              # the word used in AGENT_ENGINES
    label: str             # what the owner and the model are told
    harness: str           # which CLI drives it, so which output it writes: claude-code | codex | kimi
    binary: str
    model: str
    secret_file: str = ""  # KEY=VALUE file in the secrets folder, for engines that take a fixed key or token
    secret_key: str = ""
    login_file: str = ""   # under HOME, for engines whose CLI keeps (and renews) its own sign-in


def engines(env: dict | None = None) -> dict[str, Engine]:
    env = os.environ if env is None else env
    claude = env.get("AGENT_MODEL", "opus")
    codex = env.get("AGENT_CODEX_MODEL", "gpt-6-astra")
    kimi = env.get("AGENT_KIMI_MODEL", "kimi-code/k3.1-pro")
    deepseek = env.get("AGENT_DEEPSEEK_MODEL", "deepseek-v4-pro")
    return {
        "claude": Engine("claude", f"Claude Code ({claude}, the main account)", "claude-code", "claude", claude,
                         secret_file="claude.env", secret_key="CLAUDE_CODE_OAUTH_TOKEN"),
        "codex": Engine("codex", f"Codex CLI ({codex}, the ChatGPT subscription)", "codex", "codex", codex,
                        login_file=".codex/auth.json"),
        "kimi": Engine("kimi", f"Kimi Code CLI ({kimi.rsplit('/', 1)[-1]}, the Kimi subscription)", "kimi", "kimi",
                       kimi, login_file=".kimi-code/credentials/kimi-code.json"),
        "deepseek": Engine("deepseek", f"Claude Code on DeepSeek ({deepseek}, paid by the token)", "claude-code",
                           "claude", deepseek, secret_file="deepseek.env", secret_key="DEEPSEEK_API_KEY"),
    }


def parse_chain(text: str) -> list[str]:
    """The engine names in order, lower case, without blanks or repeats."""
    names: list[str] = []
    for name in re.split(r"[,\s]+", text.strip().lower()):
        if name and name not in names:
            names.append(name)
    return names


def mode_for(name: str, full: str = FULL_ENGINES) -> str:
    """'full' for an engine trusted with the whole rule book, 'reduced' (audit and propose only) for the rest."""
    return "full" if name in parse_chain(full) else "reduced"


def limits_for(mode: str, kind: str = "portfolio") -> dict:
    """The run's limits. `kind` is "portfolio" (the daily pass) or "owner" (one site, so one project and no
    bookkeeping); `mode` "reduced" (a fallback engine) is never looser than "full"."""
    if kind == "owner":
        full = {"turns": OWNER_MAX_TURNS, "projects": 1, "actions": OWNER_MAX_ACTIONS,
                "approvals": OWNER_MAX_APPROVALS, "fills": 0, "inbox": 0}
    else:
        full = {"turns": MAX_TURNS, "projects": MAX_PROJECTS, "actions": MAX_ACTIONS, "approvals": MAX_APPROVALS,
                "fills": MAX_FILLS, "inbox": MAX_INBOX}
    if mode == "full":
        return full
    return {"turns": min(REDUCED_MAX_TURNS, full["turns"]), "projects": min(3, full["projects"]),
            "actions": min(12, full["actions"]), "approvals": min(5, full["approvals"]), "fills": 0, "inbox": 0}


def run_budget(budget: dict | None, override: float | None = None) -> float | None:
    """Dollars this run may spend: the site's per-run figure (or the override), never more than is left this week."""
    budget = budget or {}
    caps = [float(x) for x in (override, budget.get("per_run_usd"), budget.get("remaining_usd"),
                               budget.get("call_remaining_usd")) if isinstance(x, (int, float))]
    return max(0.0, min(caps)) if caps else None


def git_author() -> dict:
    """Git's author and committer for anything an engine commits: Gaffer with a noreply address. The environment
    wins over any git config, so a repository's own settings cannot make a commit look like the owner's."""
    return {"GIT_AUTHOR_NAME": GIT_NAME, "GIT_AUTHOR_EMAIL": GIT_EMAIL,
            "GIT_COMMITTER_NAME": GIT_NAME, "GIT_COMMITTER_EMAIL": GIT_EMAIL}


def engine_env(engine: Engine, secret: dict, github: dict, mode: str, turns: int, base: dict | None = None) -> dict:
    """The environment for one engine: its own credential and nothing that belongs to another one."""
    env = {k: v for k, v in (os.environ if base is None else base).items() if k not in CREDENTIAL_VARS}
    env["DISABLE_AUTOUPDATER"] = "1"
    env.update(git_author())
    if mode == "full":
        env.update({k: v for k, v in github.items() if k in ("GH_TOKEN", "GITHUB_TOKEN")})
    if engine.name == "claude":
        env["CLAUDE_CODE_OAUTH_TOKEN"] = secret.get(engine.secret_key, "")
    elif engine.name == "deepseek":
        small = env.get("AGENT_DEEPSEEK_SMALL_MODEL", "deepseek-flash")
        env.update({"ANTHROPIC_AUTH_TOKEN": secret.get(engine.secret_key, ""),
                    "ANTHROPIC_BASE_URL": DEEPSEEK_URL + "/anthropic", "ANTHROPIC_MODEL": engine.model,
                    "ANTHROPIC_SMALL_FAST_MODEL": small, "ANTHROPIC_DEFAULT_HAIKU_MODEL": small,
                    "ANTHROPIC_DEFAULT_SONNET_MODEL": engine.model, "ANTHROPIC_DEFAULT_OPUS_MODEL": engine.model,
                    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "API_TIMEOUT_MS": "600000"})
    elif engine.name == "kimi":
        env.update({"KIMI_LOOP_MAX_STEPS_PER_TURN": str(turns), "KIMI_CODE_NO_AUTO_UPDATE": "1",
                    "KIMI_DISABLE_TELEMETRY": "1"})
    return env


def engine_command(engine: Engine, prompt: str, turns: int, budget_usd: float | None = None,
                   work: Path | str = WORK) -> list[str]:
    """The exact command line. See README.md for the supported engines."""
    if engine.harness == "claude-code":
        command = ["claude", "-p", prompt, "--output-format", "stream-json", "--verbose",
                   "--permission-mode", "bypassPermissions", "--model", engine.model, "--max-turns", str(turns)]
        if budget_usd is not None:
            command += ["--max-budget-usd", f"{budget_usd:.2f}"]
        return command
    if engine.harness == "codex":
        # No step cap and no budget flag exist: the runner's time limit bounds it. The container is the sandbox
        # (Codex's own one turns the network off, and the agent works through curl).
        return ["codex", "exec", "--json", "--skip-git-repo-check", "--ignore-user-config", "--ephemeral",
                "--color", "never", "-s", "danger-full-access", "-m", engine.model,
                "-c", f"model_reasoning_effort={os.environ.get('AGENT_CODEX_EFFORT', 'high')}",
                "-c", 'cli_auth_credentials_store="file"', "-C", str(work), "--", prompt]
    if engine.harness == "kimi":
        # The step cap is KIMI_LOOP_MAX_STEPS_PER_TURN (engine_env); in -p mode tools run without asking.
        return ["kimi", "-p", prompt, "-m", engine.model, "--output-format", "stream-json"]
    raise ValueError(f"no command for harness {engine.harness!r}")


# ------------------------------------------------------------------------------- what an engine's output says

@dataclass
class Outcome:
    ok: bool = False
    returncode: int | None = None
    seconds: float = 0.0
    timed_out: bool = False
    tool_calls: int | None = None      # None: the output could not be read, so nobody knows
    turns: int | None = None
    cost_usd: float | None = None      # only when the CLI reports a cost it can price
    final_text: str = ""
    error_text: str = ""
    api_status: int | None = None
    rate_limit: dict | None = field(default=None, repr=False)


def json_lines(text: str):
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                yield event


def read_claude(stdout: str, stderr: str = "", returncode: int | None = 0, trust_cost: bool = True) -> Outcome:
    """Claude Code's stream-json (or json) output. Field names checked against 2.1.329 on 20 Nov 2026."""
    out = Outcome(returncode=returncode)
    result, errors, seen = None, [], False
    for event in json_lines(stdout):
        seen = True
        kind = event.get("type")
        if kind == "assistant":
            content = (event.get("message") or {}).get("content") or []
            out.tool_calls = (out.tool_calls or 0) + sum(
                1 for block in content if isinstance(block, dict) and block.get("type") == "tool_use")
            if event.get("error"):
                errors.append(str(event["error"]))
        elif kind == "rate_limit_event" and isinstance(event.get("rate_limit_info"), dict):
            out.rate_limit = event["rate_limit_info"]
        elif kind == "result":
            result = event
    if seen and out.tool_calls is None:
        out.tool_calls = 0
    if result is not None:
        out.final_text = str(result.get("result") or "")
        out.turns = result.get("num_turns") if isinstance(result.get("num_turns"), int) else None
        if isinstance(result.get("api_error_status"), int):
            out.api_status = result["api_error_status"]
        usage = result.get("modelUsage") or {}
        models = list(usage.values()) if isinstance(usage, dict) else []
        bases = [m.get("costBasis") if isinstance(m, dict) else None for m in models]
        total = result.get("total_cost_usd")
        if trust_cost and type(total) in (int, float) and math.isfinite(total) and total >= 0:
            # Older versions give a total without a basis. A zero on a successful subscription turn
            # needs a known price basis before it can be reported as free.
            priced = all(basis in (None, "api", "list") for basis in bases)
            if priced and (total > 0 or result.get("is_error") or (bases and all(bases))):
                out.cost_usd = float(total)
        out.ok = not result.get("is_error") and returncode == 0
        if result.get("is_error"):
            subtype = str(result.get("subtype") or "")
            errors.append(f"{subtype if subtype.startswith('error') else ''} {out.final_text}")
    if not out.ok:
        said = " | ".join(e.strip() for e in errors if e.strip())
        out.error_text = said or stderr[-800:].strip() or ("" if seen else stdout[-800:].strip())
    return out


def read_codex(stdout: str, stderr: str = "", returncode: int | None = 0) -> Outcome:
    """`codex exec --json` events. Codex reports tokens, never a cost, so cost_usd stays empty."""
    out = Outcome(returncode=returncode)
    errors, completed, seen = [], False, False
    for event in json_lines(stdout):
        seen = True
        kind, item = event.get("type"), event.get("item") or {}
        if kind == "item.completed":
            if item.get("type") == "agent_message":
                out.final_text = str(item.get("text") or "")
                out.turns = (out.turns or 0) + 1
            elif item.get("type") == "error":
                errors.append(str(item.get("message") or ""))
            elif item.get("type") not in ("reasoning", "todo_list"):
                out.tool_calls = (out.tool_calls or 0) + 1
                out.turns = (out.turns or 0) + 1
        elif kind == "turn.completed":
            completed = True
        elif kind == "error":
            errors.append(str(event.get("message") or ""))
        elif kind == "turn.failed":
            errors.append(str((event.get("error") or {}).get("message") or event.get("error") or ""))
    if seen and out.tool_calls is None:
        out.tool_calls = 0
    out.ok = returncode == 0 and completed
    if not out.ok:
        out.error_text = " | ".join(dict.fromkeys(e.strip() for e in errors if e.strip())) or stderr[-800:].strip()
    return out


def read_kimi(stdout: str, stderr: str = "", returncode: int | None = 0) -> Outcome:
    """`kimi -p --output-format stream-json` messages. Kimi reports no cost."""
    out = Outcome(returncode=returncode)
    seen = False
    for event in json_lines(stdout):
        seen = True
        if event.get("role") == "assistant":
            out.turns = (out.turns or 0) + 1
            out.tool_calls = (out.tool_calls or 0) + len(event.get("tool_calls") or [])
            if isinstance(event.get("content"), str) and event["content"].strip():
                out.final_text = event["content"]
    if seen and out.tool_calls is None:
        out.tool_calls = 0
    out.ok = returncode == 0 and bool(out.final_text)
    if not out.ok:
        failures = [line for line in stderr.splitlines() if line.lower().startswith("error")]
        out.error_text = " | ".join(failures)[-800:] or stderr[-800:].strip()
    return out


def read_outcome(engine: Engine, stdout: str, stderr: str, returncode: int | None) -> Outcome:
    if engine.harness == "codex":
        return read_codex(stdout, stderr, returncode)
    if engine.harness == "kimi":
        return read_kimi(stdout, stderr, returncode)
    # Claude Code prices a model it does not know at a guess (costBasis "unknown"): never report that as a cost.
    return read_claude(stdout, stderr, returncode, trust_cost=engine.name == "claude")


# ------------------------------------------------------------------------------------- the fall-through rules

UNAVAILABLE = ("not_installed", "auth", "quota", "rate_limit", "overloaded", "quick_exit")
PATTERNS = (
    ("auth", r"\b40[13]\b|unauthori[sz]ed|authenticat|invalid (api|x-api)[ -]?key|token (is |has )?(invalid|expired)"
             r"|not logged in|log ?in required|login_required|/login|sign in again|refresh[_ ]token|forbidden"
             r"|no model configured|token_missing|provisioning_required"),
    ("quota", r"\b402\b|usage limit|limit reached|hit your .{0,20}limit|weekly limit|quota|insufficient[_ ]balance"
              r"|credit balance|out of credits?|payment required|billing|recharge|in arrears"),
    ("rate_limit", r"\b429\b|rate[_ -]?limit|too many requests"),
    ("overloaded", r"\b(500|502|503|504|529)\b|overloaded|service unavailable|server[_ ]error|at capacity"
                   r"|temporarily unavailable|internal server error"),
)


def classify_failure(outcome: Outcome, quick: int = QUICK_EXIT) -> tuple[str, str]:
    """Why an engine failed: one of UNAVAILABLE ("it cannot run now") or "other". With a short reason for the owner."""
    text = outcome.error_text.lower()
    said = " ".join(outcome.error_text.split())[:160]
    if outcome.returncode == 127:
        return "not_installed", "its CLI is not in this image"
    if outcome.api_status in (401, 403):
        return "auth", f"its token was refused (HTTP {outcome.api_status})"
    if weekly_reading(outcome.rate_limit)[1]:
        return "quota", "its usage limit is reached"
    for kind, pattern in PATTERNS:
        if re.search(pattern, text):
            lead = {"auth": "its sign-in was refused", "quota": "its usage limit or balance is spent",
                    "rate_limit": "it is rate limited", "overloaded": "its model is overloaded or erroring"}[kind]
            return kind, f"{lead} ({said})" if said else lead
    if outcome.api_status == 429:
        return "rate_limit", "it is rate limited (HTTP 429)"
    if outcome.api_status in (500, 502, 503, 504, 529):
        return "overloaded", f"its model is overloaded or erroring (HTTP {outcome.api_status})"
    if not outcome.timed_out and outcome.seconds < quick and not outcome.tool_calls:
        return "quick_exit", f"it stopped after {outcome.seconds:.0f}s without doing anything" + (
            f" ({said})" if said else "")
    return "other", said or f"it exited with code {outcome.returncode}"


def settle(outcome: Outcome) -> Outcome:
    """An engine that says it finished without running one command did not do the run (the first step of every
    run is a curl): that is a failure to start, whatever its exit code says."""
    if outcome.ok and outcome.tool_calls == 0:
        outcome.ok = False
        outcome.error_text = outcome.final_text.strip() or "it answered without running a single command"
    return outcome


def work_started(outcome: Outcome, actions_logged: int | None, run_closed: bool) -> str:
    """Why a second engine must not take this run over ('' when nothing shows the first one did any work)."""
    if run_closed:
        return "the engine closed the run"
    if actions_logged is None:
        return "the action log could not be read"
    if actions_logged > 0:
        return f"{actions_logged} action(s) are already logged"
    if outcome.timed_out:
        return "it ran until the time limit"
    if outcome.tool_calls:
        return f"it had already run {outcome.tool_calls} command(s)"
    return ""


def decide(outcome: Outcome, actions_logged: int | None, run_closed: bool, quick: int = QUICK_EXIT) -> tuple[str, str]:
    """After an engine stops: 'done' (it worked), 'stop' (it failed after starting: nobody repeats its work) or
    'next' (it could not run, and nothing was done: the next engine may take the run)."""
    if outcome.ok:
        return "done", ""
    started = work_started(outcome, actions_logged, run_closed)
    kind, why = classify_failure(outcome, quick)
    if started:
        return "stop", f"{why}; no other engine takes over because {started}"
    if kind in UNAVAILABLE:
        return "next", why
    if outcome.tool_calls == 0:
        return "next", f"it failed before running anything ({why})"
    return "stop", f"{why}; no other engine takes over because nobody can tell whether it had started"


def choose_engine(chain: list[str], start: int, readiness) -> tuple[int | None, list[tuple[str, str]]]:
    """The first engine from `start` that is ready. `readiness(name)` answers (state, why) with state one of
    'ready', 'no credential', 'unavailable'. Engines without a credential are passed over without a word; the
    others that cannot run are returned with the reason."""
    skipped: list[tuple[str, str]] = []
    for index in range(start, len(chain)):
        state, why = readiness(chain[index])
        if state == "ready":
            return index, skipped
        if state != "no credential":
            skipped.append((chain[index], why))
    return None, skipped


def weekly_reading(info: dict | None) -> tuple[int | None, bool]:
    """(percent of the week used, refused?) from Claude Code's rate_limit_event. None when it does not say."""
    info = info or {}
    window = (info.get("unifiedWindows") or {}).get("seven_day") or {}
    try:
        percent = round(float(window["utilization"]) * 100)
    except (KeyError, TypeError, ValueError):
        percent = None
    return percent, info.get("status") == "rejected" or window.get("status") == "rejected"


def over_cap(percent: int | None, refused: bool, cap: int = CLAUDE_WEEKLY_CAP) -> str:
    """Why the main account should not be used now ('' when it may be)."""
    if refused:
        return "the account's usage limit is reached"
    if percent is not None and percent >= cap:
        return f"weekly usage is {percent}%, at or over the {cap}% cap"
    return ""


SECRET_SHAPES = re.compile(r"sk-ant-[A-Za-z0-9_\-]{10,}|sk-[A-Za-z0-9_\-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}"
                           r"|github_pat_[A-Za-z0-9_]{20,}|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{6,}")


def redact(text: str, secrets: list[str] | tuple[str, ...] = ()) -> str:
    """Take anything that is, or looks like, a key or token out of text that is about to be logged or sent."""
    if TOKEN:
        text = text.replace(TOKEN, "[removed]")
    for secret in secrets:
        if secret and len(secret) >= 8:
            text = text.replace(secret, "[removed]")
    return SECRET_SHAPES.sub("[removed]", text)


# ---------------------------------------------------------------------------------- the owner's switches (a tripwire)

# The API enforces operator access. These patterns also report suspicious commands in the run summary.
# An agent-mail identity (the `amail` CLI, if an image adds one) sits in the home every engine shares, so any
# engine could message, share or join channels as Gaffer. The prompts forbid `amail`; the tripwire names every amail
# command that reaches out or reads Gaffer's messages (`amail whoami`, `health`, `doctor`, `groups` and the like are
# left alone). Again not a lock: the lock is amail in a container of its own.
AMAIL_REACHES_OUT = ("send", "share", "post", "ask", "task", "task-update", "group", "group-create", "topic",
                     "topic-create", "follow", "unfollow", "swarm", "grant", "spawn", "respond", "daemon", "join",
                     "enroll", "up", "agent", "redeem", "taxi", "vouch", "org", "device", "account", "watch", "inbox",
                     "fetch", "status set")
OWNER_ONLY = (
    ("approving or rejecting an action", re.compile(r"/api/actions/[^/\s\"']+/(?:approve|reject)\b")),
    ("setting a spend item live or resuming it", re.compile(r"/api/spend/[^/\s\"']+/(?:live|resume)\b")),
    ("setting a site's spend envelope", re.compile(r"/api/projects/[^/\s\"']+/spend/envelope\b")),
    ("setting the portfolio's spend caps", re.compile(r"/api/spend/settings\b")),
    ("pausing a spend item", re.compile(r"/api/spend/[^/\s\"']+/pause\b")),
    # Detect changes to delegated limits in engine command logs.
    (f"changing {OWNER_REF}'s delegated approval limits", re.compile(r"/api/spend/limits\b"),
     re.compile(r"(?i)(?:\b|-X)(?:PUT|DELETE)\b")),
    ("using Gaffer's agent-mail address (amail)",
     re.compile(r"(?<![\w.-])amail\s+(?:" + "|".join(re.escape(word).replace(r"\ ", r"\s+")
                                                      for word in sorted(AMAIL_REACHES_OUT, key=len, reverse=True))
                + r")(?![\w-])")),
)


def tool_inputs(harness: str, stdout: str) -> list[str]:
    """The text of every command or tool call an engine made, read from its output (never what came back)."""
    found: list[str] = []
    for event in json_lines(stdout):
        if harness == "claude-code" and event.get("type") == "assistant":
            for block in (event.get("message") or {}).get("content") or []:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    found.append(json.dumps(block.get("input"), ensure_ascii=False))
        elif harness == "codex" and event.get("type") in ("item.started", "item.completed"):
            item = event.get("item") or {}
            if item.get("type") not in ("agent_message", "reasoning", "todo_list", "error"):
                found.append(str(item.get("command") or json.dumps(
                    {k: v for k, v in item.items() if k not in ("aggregated_output", "output")}, ensure_ascii=False)))
        elif harness == "kimi" and event.get("role") == "assistant":
            for made in event.get("tool_calls") or []:
                found.append(json.dumps((made or {}).get("function") or made, ensure_ascii=False))
    return found


def owner_only_calls(commands: list[str]) -> list[str]:
    """Each distinct owner-only endpoint the commands named, as 'what it does (the path)'. An entry with a third
    pattern counts only in a command that also matches it (the method, where the path alone is allowed)."""
    seen: dict[str, str] = {}
    for text in commands:
        for what, pattern, *also in OWNER_ONLY:
            if also and not also[0].search(text):
                continue
            for match in pattern.finditer(text):
                seen.setdefault(match.group(0), what)
    return [f"{what} ({path})" for path, what in seen.items()]


def with_second_line(text: str, line: str) -> str:
    """`line` put straight after the summary's first line, where the owner sees it on their phone."""
    lines = text.splitlines() or [""]
    return "\n".join([lines[0], line] + lines[1:])


def chain_text(chain: list[str], specs: dict[str, Engine], has_credential) -> str:
    """The chain for the Agent page, for example 'Claude Code (opus, the main account), then Codex CLI (...)'."""
    ready, missing = [], []
    for name in chain:
        if name not in specs:
            continue
        if has_credential(name):
            ready.append(specs[name].label + ("" if mode_for(name) == "full" else " [audit and propose only]"))
        else:
            missing.append(name)
    text = ", then ".join(ready) or "No engine has a credential"
    return text + (f". Not set up: {', '.join(missing)}." if missing else "")


def engine_line(engine: Engine, mode: str, skipped: list[tuple[str, str]]) -> str:
    """One line for the run summary. Empty for an ordinary run on the first engine."""
    if mode == "full" and not skipped:
        return ""
    line = f"Engine: {engine.label}" + ("" if mode == "full" else ", audit and propose only") + "."
    for name, why in skipped:
        line += f" {name} was skipped: {why}."
    return line[:500]


def limits_text(budget: dict | None) -> str:
    """The limits for the Agent page, in one line (the site keeps at most 300 characters)."""
    full, owner, reduced = limits_for("full"), limits_for("full", "owner"), limits_for("reduced")
    text = (f"Portfolio pass: {full['turns']} steps, {TIMEOUT // 60} min, {full['projects']} projects, "
            f"{full['actions']} actions, {full['approvals']} approvals. Site owner: {owner['turns']} steps, "
            f"{owner['actions']} actions, {owner['approvals']} approvals, at most {OWNER_DAILY_MAX} runs a day.")
    budget = budget or {}
    weekly = budget.get("weekly_usd")
    per_run = run_budget({"per_run_usd": budget.get("per_run_usd")}, env_float("AGENT_RUN_BUDGET_USD"))
    if isinstance(weekly, (int, float)):
        text += f" Weekly budget ${weekly:g}" + (f", ${per_run:g} a run." if per_run is not None else ".")
    elif per_run is not None:
        text += f" No weekly budget; ${per_run:g} a run."
    else:
        text += " No budget set."
    return (text + f" Fallback engines audit and propose only ({reduced['turns']} steps).")[:300]


def schedule_text() -> str:
    """The schedule for the Agent page: AGENT_SCHEDULE when it is set, otherwise worked out from the settings."""
    return (SCHEDULE or f"A tick every hour on {HOST}: one site owner a tick (at most {OWNER_DAILY_MAX} a day), and "
                        f"the portfolio pass at the first tick from {PORTFOLIO_AT} UTC, while the budgets last.")[:300]


# -------------------------------------------------------------------------------------- the site and secrets

def say(text: str) -> None:
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {text}", flush=True)


def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(API + path, data=data, method=method,
                                     headers={"Content-Type": "application/json", "User-Agent": "sideprojects-agent/1.0",
                                              **({"Authorization": f"Bearer {TOKEN}"} if TOKEN else {})})
    try:
        with urllib.request.urlopen(request, timeout=60) as answer:
            return answer.status, json.loads(answer.read() or b"{}")
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read() or b"{}")
        except ValueError:
            return error.code, {}
        finally:
            error.close()
    except (OSError, http.client.HTTPException, ValueError) as error:
        return 0, {"detail": type(error).__name__}


def env_file(name: str) -> dict:
    """KEY=VALUE lines from a secrets file. Values are passed to the child process and never printed."""
    found = {}
    path = SECRETS / name
    if not path.is_file():
        return found
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            found[key.removeprefix("export ").strip()] = value.strip().strip("'\"")
    return found


def home() -> Path:
    return Path(os.environ.get("HOME") or STATE / "home")


def credential(engine: Engine) -> dict:
    """The engine's credential as environment values ({} when it has none). A sign-in the CLI keeps itself
    answers {"login": path}: the file stays where the CLI wrote it and is never read here."""
    if engine.secret_file:
        found = env_file(engine.secret_file)
        return {engine.secret_key: found[engine.secret_key]} if found.get(engine.secret_key) else {}
    path = home() / engine.login_file
    return {"login": str(path)} if path.is_file() and path.stat().st_size > 0 else {}


def deepseek_balance(key: str) -> tuple[float | None, str]:
    """(dollars left, '') or (None, why). One GET of the account's balance: no model runs."""
    request = urllib.request.Request(DEEPSEEK_URL + "/user/balance",
                                     headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=15) as answer:
            data = json.loads(answer.read() or b"{}")
    except urllib.error.HTTPError as error:
        return None, f"its key was refused (HTTP {error.code})" if error.code in (401, 403) else f"HTTP {error.code}"
    except (OSError, http.client.HTTPException, ValueError) as error:
        return None, f"its balance could not be read ({type(error).__name__})"
    for row in data.get("balance_infos") or []:
        if row.get("currency") == "USD":
            try:
                available = data.get("is_available", True)
                return float(row["total_balance"]), "" if available else "the account is not available"
            except (KeyError, TypeError, ValueError):
                break
    return None, "its balance is not in dollars"


def capabilities(github: dict, owner_level: int | None = None) -> str:
    """What the run can reach. `owner_level` is the site's level on an owner run (None on the portfolio pass): an
    owner is never told it may do more with GitHub than its level allows."""
    lines = [
        "- **The site's API**: read and write everything (tasks, ideas, notes, goals, experiments, pattern cells, "
        f"actions), except the endpoints that are {OWNER_REF}'s alone (see \"{OWNER_REF}'s switches\").",
        "- **The public internet**: fetch public pages and the public GitHub API (60 requests an hour without a token).",
        "- **A scratch folder** at /work for clones of public repositories. It is kept between runs.",
    ]
    author = (f"Your commits are authored as `{GIT_NAME} <{GIT_EMAIL}>` (the runner sets it in your environment): "
              f"never change git's author or committer, and never sign a commit as {OWNER_REF}.")
    if (github.get("GH_TOKEN") or github.get("GITHUB_TOKEN")) and owner_level is None:
        lines.append(f"- **GitHub as {OWNER_REF}** through `gh` and `git` (the token is in your environment): clone, branch, "
                     f"push, open and merge pull requests on their own repositories, edit repository settings. {author}")
    elif github.get("GH_TOKEN") or github.get("GITHUB_TOKEN"):
        merge = ("; merge one only to ship a change your level lets you ship (see \"Your level\")" if owner_level >= 2
                 else f". Never merge: at level 1 {OWNER_REF} merges")
        lines.append(f"- **GitHub as {OWNER_REF}** through `gh` and `git` (the token is in your environment): clone, branch, "
                     f"push and open pull requests on their own repositories{merge}. Repository settings are not "
                     f"yours to change. {author}")
    else:
        lines.append("- **No GitHub write access.** You cannot push, open a pull request or edit a repository. Write the "
                     "exact change as an action's `detail` (the diff or the file) so it can be applied later.")
    lines += [
        "- **No deploy access.** Railway, your servers, static hosts and AWS are not reachable from here, so nothing you do in this "
        "run changes a live site. A change that needs a deploy is recorded as an action with `status: proposed`.",
        "- **No logins.** Search Console, Bing Webmaster Tools, AdSense, Stripe, Product Hunt and every directory "
        f"that needs an account are out of reach: make a task for {OWNER_REF} with the exact clicks.",
        f"- **No email, no posting, no messages.** Anything said in {OWNER_REF}'s name is an approval action with the full "
        "draft. The `amail` (agent-mail) command, if this image has it, is not for this run: send or read nothing "
        "with it (the runner reports any use).",
    ]
    return "\n".join(lines)


REDUCED_RULES = f"""
## This is a fallback run: audit and propose only

The usual engine could not run, so you are standing in with fewer permissions than the rule book gives. Where
this section and the rule book differ, this section wins.

- Change nothing outside this site's API: no push, pull request, merge, deploy, repository setting, form
  submission, sitemap or IndexNow ping. You have no GitHub token.
- An action you log is either an `audit` with `status: done` (what you measured, its source and date) or a
  proposal with `status: proposed` and the complete draft, so the next full run or {OWNER_REF} can apply it. Never mark a
  change `running` or `done`, and leave approved actions for the next full run.
- Do not start, end or re-score experiments, do not set pattern states, and skip the details and inbox steps (no
  detail fills, no inbox filing). Tasks for {OWNER_REF} (at most 10), notes and new ideas are fine.
- Never call an endpoint that is {OWNER_REF}'s alone: `POST /api/actions/ID/approve` or `/reject`, `POST /api/spend/ID/live`
  or `/resume`, `PUT /api/projects/SLUG/spend/envelope`, `PUT /api/spend/settings`, `PUT /api/spend/limits`.
"""

OWNER_REDUCED_RULES = f"""
## This is a fallback run: audit and propose only

The usual engine could not run, so you are standing in with fewer permissions than your level gives. Where this
section and the rest of this prompt differ, this section wins.

- Change nothing outside the tracker's API: no push, pull request, merge, deploy, repository setting, form
  submission, sitemap or IndexNow ping. You have no GitHub token.
- An action you log is either an `audit` with `status: done` (what you measured, its source and date) or a
  proposal with `status: proposed` and the complete draft. Never mark a change `running` or `done`, and leave
  approved actions for the next full run.
- Do not start or read experiments and record no outcomes. Money: propose no spend, run no model panel, move no
  budget between variants and file no trial review (leave those to the next full run). Recording actuals and a
  live trial's daily reading, applying its stop rules, and stopping an item that must stop are still
  right. Drafting a missing charter, tasks for {OWNER_REF} (at most 5), notes and ideas are fine.
- Never call an endpoint that is {OWNER_REF}'s alone: `POST /api/actions/ID/approve` or `/reject`, `POST /api/spend/ID/live`
  or `/resume`, `PUT /api/projects/SLUG/spend/envelope`, `PUT /api/spend/settings`, `PUT /api/spend/limits`.
"""

# The stage playbooks and levels from the growth plan (docs/GROWTH.md).
# Used only when the owner brief does not carry its own text for the site's stage or level.
STAGES = {
    0: ("Launch kit", "The first two weeks. Make the site measured: page views, plus the funnel events (signup, "
                      "checkout, paid) sent with hl.track from the shared loader, once the site's privacy page "
                      "allows it. Make it findable: sitemap, Search Console, Bing, IndexNow. Prove the till works "
                      "without paying. List the site where its buyers look: directories, registries, app stores. "
                      f"Draft the launch posts for {OWNER_REF} (approval actions; you never post)."),
    1: ("Getting found", "Under 100 visitors a week. Work the one channel: ship pages built from data, submit "
                         f"listings, draft the outbound batch for {OWNER_REF}, find up to five threads where people ask for "
                         "what the site does. Track the trend week on week. Run no A/B tests: there is too little "
                         "traffic to tell a win from noise."),
    2: ("Search tests", "100 to 1,000 visitors a week, or 10,000+ search impressions a month. Run split tests on page "
                        "groups (titles, descriptions, internal links), read from Search Console. Impressions run 10 "
                        "to 100 times higher than visits, so these tests work early."),
    3: ("Conversion tests", "Over 1,000 visitors a week. Test the sign-up and checkout pages, and which promo-slot "
                            "offer to show on which pages, keeping what wins."),
    4: ("Revenue", "10 or more paying customers. Work on getting customers started, keeping them and getting "
                   f"referrals. Propose the \"very disappointed\" survey (a mailing: {OWNER_REF} approves it). Propose prices "
                   f"with the numbers behind them (prices always wait for {OWNER_REF})."),
}
LEVELS = {
    1: ("Propose", f"Read everything. Open pull requests for {OWNER_REF} to merge, and propose actions for them to approve. Never "
                   "merge your own pull request and never deploy. Three changes in a row merged with no harm moves the "
                   "site to level 2."),
    2: ("Ship within limits", "Ship these reversible changes on your own, each with an automatic undo if a number "
                              "drops: titles, descriptions and internal links; pages built from the site's data; "
                              "promo-slot offers; free directory listings; split tests. Everything else is a pull "
                              "request or a proposal, as at level 1. Any harm sends the site back to level 1."),
}


def pick(found: dict, *keys: str):
    """The first of `keys` that `found` has a value for (0 and False count; None, '' and empty ones do not)."""
    for key in keys:
        value = found.get(key) if isinstance(found, dict) else None
        if value is not None and value != "" and value != [] and value != {}:
            return value
    return None


def number_in(value, *keys: str) -> tuple[int | None, dict]:
    """(the number, the object around it) from a field that is either a number or an object holding one."""
    if isinstance(value, bool):
        return None, {}
    if isinstance(value, int):
        return value, {}
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip()), {}
    if isinstance(value, dict):
        for key in keys:
            if isinstance(value.get(key), int) and not isinstance(value.get(key), bool):
                return value[key], value
        return None, value
    return None, {}


def as_text(value) -> str:
    """Markdown from a string or a list of strings (shown as bullets)."""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "\n".join(f"- {str(item).strip()}" for item in value if str(item).strip())
    return ""


def money(value) -> str:
    return f"{value:,.2f}".replace(".00", "") if isinstance(value, (int, float)) and not isinstance(value, bool) else ""


def site_name(owner: dict, brief: dict, slug: str) -> str:
    project = brief.get("project") if isinstance(brief.get("project"), dict) else {}
    return str(pick(owner, "name") or pick(brief, "name") or pick(project, "name") or slug).strip()


CHARTER_TEXT_KEYS = ("charter_md", "markdown", "md", "text", "body")
HEADING = re.compile(r"^(#{1,6})(?=\s|$)")
FENCE = re.compile(r"^\s{0,3}(```|~~~)")


def charter_text(brief: dict) -> str:
    found = brief.get("charter")
    if isinstance(found, dict):
        found = pick(found, *CHARTER_TEXT_KEYS)
    if not isinstance(found, str) or not found.strip():
        found = pick(brief, "charter_md")
    return found.strip() if isinstance(found, str) else ""


def demote_headings(markdown: str, top: int = 3) -> str:
    """The charter's own headings moved down so its highest one is `top` (### under the prompt's "## Your charter"),
    keeping their order: its "## Never" must not read as a section of the prompt. Code blocks are left alone."""
    lines, fenced, levels = markdown.splitlines(), False, []
    for line in lines:
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced and HEADING.match(line):
            levels.append(len(HEADING.match(line).group(1)))
    shift = top - min(levels) if levels else 0
    if shift <= 0:
        return markdown
    out, fenced = [], False
    for line in lines:
        if FENCE.match(line):
            fenced = not fenced
        elif not fenced and HEADING.match(line):
            hashes = HEADING.match(line).group(1)
            line = "#" * min(6, len(hashes) + shift) + line[len(hashes):]
        out.append(line)
    return "\n".join(out)


def stage_text(brief: dict, owner: dict) -> str:
    number, about = number_in(brief.get("stage"), "stage", "number", "value", "current")
    if number is None:
        number, _ = number_in(owner.get("stage"), "stage", "number")
    if number is None:
        return ("The brief gives no stage. Work as stage 1 (getting found), and say in the summary that the stage is "
                "not known.\n\n" + STAGES[1][1])
    name = pick(about, "name", "label", "title") or STAGES.get(number, ("",))[0]
    playbook = as_text(pick(about, "playbook", "playbook_text", "playbook_md", "text", "work", "what")
                       or pick(brief, "stage_playbook", "playbook"))
    playbook = playbook or STAGES.get(number, ("", f"No playbook is known for this stage: report it to {OWNER_REF}."))[1]
    source = str(pick(about, "source", "stage_source") or pick(brief, "stage_source") or pick(owner, "stage_source")
                 or "")
    how = {"": "", "auto": " (classified from the site's own numbers)", "pinned": f" (pinned by {OWNER_REF})",
           "owner": f" (pinned by {OWNER_REF})"}.get(source.lower(), f" (source: {source})")
    text = f"**Stage {number}: {name}**{how}."
    for label, key in (("When", "when"), ("Why this stage", "why")):
        if isinstance(pick(about, key), str):
            text += f" {label}: {pick(about, key).strip().rstrip('.')}."
    text += f"\n\nThis stage's work:\n\n{playbook}"
    tests = as_text(pick(about, "tests"))
    always = as_text(pick(about, "always"))
    if tests:
        text += f"\n\nTests: {tests}" if "\n" not in tests else f"\n\nTests:\n\n{tests}"
    if always:
        text += f"\n\nAt every stage:\n\n{always}"
    return text


def level_text(brief: dict, owner: dict) -> tuple[int, str]:
    number, about = number_in(brief.get("level"), "level", "number", "value", "current")
    if number is None:
        number, _ = number_in(owner.get("level"), "level", "number")
    number = number if number in LEVELS else 1        # an unknown level is treated as the most careful one
    name = pick(about, "name", "label", "title") or LEVELS[number][0]
    may = as_text(pick(about, "may", "may_do", "may_now", "text", "can", "allowed") or pick(brief, "level_text"))
    text = f"**Level {number}: {name}**.\n\n{may or LEVELS[number][1]}"
    moves = pick(about, "moves")
    if isinstance(moves, str):
        text += f"\n\nHow it moves: {moves.strip()}"
    return number, text


def access_rule(github: dict, level: int) -> str:
    """What this run may do with GitHub, given the token (or none) and the site's level."""
    if not (github.get("GH_TOKEN") or github.get("GITHUB_TOKEN")):
        return ("**This run is propose-only, whatever your level.** There is no GitHub token, so you cannot push, open "
                "a pull request or merge. Write each change exactly (the diff, or the whole file, with its path and "
                f"repository) in the `detail` of an action with `status: proposed`, so {OWNER_REF} or a later run can apply it "
                "as it stands.")
    if level >= 2:
        return ("You may ship the reversible changes your level lists through the project's documented path, each with "
                "its automatic undo written down in the action before you ship it. Everything else is a pull request "
                f"for {OWNER_REF} to merge: merge only what ships one of those changes.")
    return f"Open pull requests for {OWNER_REF} to merge. Never merge your own pull request and never deploy."


def budget_text(owner: dict) -> str:
    weekly, spent = owner.get("weekly_budget_usd"), owner.get("spent_week_usd")
    left = owner.get("remaining_usd")
    if not money(weekly):
        return "The brief gives no weekly budget for this site's runs."
    text = f"${money(weekly)} a week for this site's runs"
    if money(spent):
        text += f"; ${money(spent)} spent since Monday"
    if money(left):
        text += f", ${money(left)} left"
    return text + "."


# A proposal that exceeds the available budget can be reviewed before any spending is approved.
SPEND_OFF_IDEA = (f"Nothing can be approved or spent until {OWNER_REF}'s figures cover it, but you may still propose one trial "
                  "with its full business case and model panel (see \"Proposing a trial\"): the tracker keeps it as "
                  f"`needs_budget`, with no approval and nothing spent, so {OWNER_REF} sees what this site would spend before "
                  "they choose figures. Only when paid promotion could clearly help this site.")


def gbp(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def spend_text(brief: dict) -> str:
    """The site's real-money envelope as the owner set it, in words, and whether spending is on. It is on only when the
    server says so (`spending_on`), or, from a server that does not say, when both of the owner's figures are above 0 and
    nothing is frozen. The server refuses any proposal that does not fit, whatever this text says."""
    spend = brief.get("spend")
    if not isinstance(spend, dict):
        return f"{OWNER_REF} has set no launch budget for this site. **Spending is off**: {SPEND_OFF_IDEA}"
    envelope = spend.get("envelope") if isinstance(spend.get("envelope"), dict) else spend
    launch, drawdown = gbp(pick(envelope, "launch_budget_gbp")), gbp(pick(envelope, "max_drawdown_gbp"))
    headroom = pick(spend, "headroom_gbp", "headroom")
    headroom = gbp(headroom if not isinstance(headroom, dict) else pick(headroom, "gbp"))
    why_not = pick(spend, "why_not") or pick(spend.get("headroom") if isinstance(spend.get("headroom"), dict) else {},
                                             "why")
    frozen = [why for flag, why in ((spend.get("frozen"), pick(spend, "frozen_why") or "this site's envelope"),
                                    (spend.get("portfolio_frozen"), "the portfolio's caps")) if flag is True]
    said = spend.get("spending_on")
    on = said is True or (said is None and (launch or 0) > 0 and (drawdown or 0) > 0)
    on = on and not frozen

    text = (f"{OWNER_REF}'s launch budget for this site is GBP {money(launch or 0) or '0'}, with a maximum drawdown of GBP "
            f"{money(drawdown or 0) or '0'}.")
    if frozen:
        text += (f" **Spending is frozen** ({'; '.join(str(why) for why in frozen)}): a cap was reached or an actual ran "
                 "over its approval. Propose nothing. Ask the operator to pause every live item first.")
    elif not on:
        reason = " ".join(str(why_not).split()).rstrip(".") if why_not else (
            "a launch budget or a maximum drawdown of GBP 0 means no spending" if not (launch and drawdown) else
            "the server does not say spending is on")
        lead = "spending is off"
        reason = reason[len(lead):] if reason.lower().startswith(lead) else f": {reason}"
        text += f" **Spending is off**{reason}. {SPEND_OFF_IDEA}"
    else:
        text += " **Spending is on**" + (f": headroom now GBP {money(headroom) or '0'}, the most a new proposal may "
                                         "be." if headroom is not None else ".")
    items = spend.get("items") if isinstance(spend.get("items"), list) else spend.get("live_items")
    stopping = [item.get("id") for item in items or [] if isinstance(item, dict)
                and item.get("status") == "stop_requested"]
    if stopping:
        text += (f" **{len(stopping)} item(s) marked stop_requested** ({', '.join(f'#{i}' for i in stopping)}): ask the operator to pause "
                 "them before anything else.")
    return text


BRIEF_CHARS = 12_000


def without_links(waiting: object) -> object:
    """`waiting_for_owner` without each item's `open_in_claude`: the owner's Claude Code link, of no use to Gaffer, and about
    250 characters an item of a brief that is cut at BRIEF_CHARS."""
    if not isinstance(waiting, dict):
        return waiting
    return {key: [{k: v for k, v in item.items() if k != "open_in_claude"} if isinstance(item, dict) else item
                  for item in value] if isinstance(value, list) else value
            for key, value in waiting.items()}


ASSIGNED_DETAIL_CHARS = 3_000
# What the owner works first and learns from, put at the top of the attached brief so the cut never takes it: the
# tasks given to it (Hand to <Site> on the Demand page), how many and the rule, and what earlier handed changes did.
FIRST_KEYS = ("assigned", "assigned_total", "assigned_rule", "radar_outcomes")


def assigned_tasks(value: object, slug: str) -> object:
    """The brief's `assigned` (open tasks given to the owner, such as a change the demand radar's brief handed it)
    without the owner's Open in Claude Code links, each detail cut so a few of them leave the rest of the brief its room."""
    if isinstance(value, dict) and isinstance(value.get("tasks"), list):
        return {**value, "tasks": assigned_tasks(value["tasks"], slug)}
    if not isinstance(value, list):
        return value
    out = []
    for task in value:
        if isinstance(task, dict):
            task = {k: v for k, v in task.items() if k != "open_in_claude"}
            detail = task.get("detail")
            if isinstance(detail, str) and len(detail) > ASSIGNED_DETAIL_CHARS:
                task["detail"] = (detail[:ASSIGNED_DETAIL_CHARS] + "\n... (cut here: the whole task is in "
                                  f"GET /api/tasks?project={slug})")
        out.append(task)
    return out


def brief_json(brief: dict, slug: str) -> str:
    """The owner brief as the server gave it, cut to a sensible size, without the charter's text wherever the brief
    repeats it (it is shown on its own above), and without the owner's Open in Claude Code links; the charter's other
    fields stay. `assigned` (the tasks given to the owner, worked first) and `radar_outcomes` go first, so the cut
    never takes them."""
    shown = {key: assigned_tasks(brief[key], slug) if key == "assigned" else brief[key] for key in FIRST_KEYS
             if key in brief}
    for key, value in brief.items():
        if key in FIRST_KEYS or key == "charter_md":
            continue
        if key == "charter":
            rest = {k: v for k, v in value.items() if k not in CHARTER_TEXT_KEYS} if isinstance(value, dict) else {}
            if rest:
                shown[key] = rest
            continue
        if key == "owner" and isinstance(value, dict):
            value = {k: v for k, v in value.items() if k not in ("charter_md", "charter")}
        if key == "waiting_for_owner":
            value = without_links(value)
        shown[key] = value
    text = json.dumps(shown, indent=1, ensure_ascii=False, default=str)
    if len(text) > BRIEF_CHARS:
        text = text[:BRIEF_CHARS] + f"\n... (cut here: read the rest with GET /api/projects/{slug}/owner)"
    return text


def build_owner_prompt(engine: Engine, mode: str, run_id: int, github: dict, line: str, budget_usd: float | None,
                       slug: str, owner: dict, brief: dict) -> str:
    """owner_prompt.md filled in for one site from its row in GET /api/agent/owners and GET /api/projects/{slug}/owner."""
    limits = limits_for(mode, "owner")
    github = github if mode == "full" else {}
    level, level_words = level_text(brief, owner)
    charter = charter_text(brief)
    settings = brief.get("owner") if isinstance(brief.get("owner"), dict) else {}     # the brief's copy of the row
    kill_on = pick(brief, "kill_on") or pick(owner, "kill_on") or pick(settings, "kill_on")
    return (HERE / "owner_prompt.md").read_text().format(
        owner_ref=OWNER_REF, owner_name=OWNER_NAME,
        api=API, site=SITE, run_id=run_id, engine=engine.label, slug=slug, name=site_name(owner, brief, slug),
        gaffer=GAFFER, panel=panel_command(),
        capabilities=capabilities(github, level), access_rule=access_rule(github, level),
        mode_rules="" if mode == "full" else OWNER_REDUCED_RULES,
        charter=demote_headings(charter) if charter else
        "**No charter yet.** Drafting it is this run's first job (see \"Working order\").",
        stage=stage_text(brief, owner).replace("{slug}", slug), level=level_words.replace("{slug}", slug),
        budget=budget_text(owner), spend=spend_text(brief),
        cadence=pick(owner, "cadence") or pick(brief, "cadence") or pick(settings, "cadence") or "not set",
        kill_on=kill_on or "not set", brief=brief_json(brief, slug),
        max_turns=limits["turns"], minutes=TIMEOUT // 60,
        budget_clause="" if budget_usd is None else f" or about ${budget_usd:g} of model spend",
        max_actions=limits["actions"], max_approvals=limits["approvals"],
        engine_line_rule=f' Make this the last line, word for word: "{line}"' if line else "")


def panel_command() -> str:
    """How an engine starts the model panel from its shell (the image keeps it beside this file, in /app)."""
    return f"python3 {HERE / 'panel.py'}"


def build_prompt(engine: Engine, mode: str, run_id: int, github: dict, line: str, budget_usd: float | None) -> str:
    limits = limits_for(mode)
    return (HERE / "prompt.md").read_text().format(
        owner_ref=OWNER_REF, owner_name=OWNER_NAME,
        api=API, site=SITE, run_id=run_id, engine=engine.label, gaffer=GAFFER,
        capabilities=capabilities(github if mode == "full" else {}),
        mode_rules="" if mode == "full" else REDUCED_RULES,
        max_turns=limits["turns"], minutes=TIMEOUT // 60, bookkeeping_after=int(limits["turns"] * 0.8),
        budget_clause="" if budget_usd is None else f" or about ${budget_usd:g} of model spend",
        max_projects=limits["projects"], max_actions=limits["actions"], max_approvals=limits["approvals"],
        max_fills=limits["fills"], max_inbox=limits["inbox"],
        engine_line_rule=f' Make this the last line, word for word: "{line}"' if line else "")


def close_stale() -> None:
    status, found = call("GET", "/api/agent/runs?limit=20")
    if status != 200:
        return
    now = time.time()
    for run in found.get("runs", []):
        if run.get("finished_at") or f"on {HOST}" not in str(run.get("engine", "")):
            continue
        try:
            started = calendar.timegm(time.strptime(run["started_at"], "%Y-%m-%dT%H:%M:%SZ"))
        except (KeyError, ValueError):
            continue
        if now - started > STALE_AFTER:
            call("PATCH", f"/api/agent/runs/{run['id']}",
                 {"ok": False, "summary": "This run stopped without closing itself (the runner closed it later)."})
            say(f"closed the abandoned run {run['id']}")


def weekly() -> int:
    status, answer = call("POST", "/api/review/weekly/send")
    say(f"weekly summary: HTTP {status}, sent={answer.get('sent')}, waiting={answer.get('waiting')}")
    return 0 if status == 200 and answer.get("sent") else 1


def read_budget(run_id: int | None = None, engine: Engine | None = None) -> dict | None:
    """Malformed and older responses carry no authority to run a model."""
    params = {"run_id": run_id} if run_id is not None else {}
    if run_id is not None and (limit := env_float("AGENT_RUN_BUDGET_USD")) is not None:
        params["run_limit_usd"] = limit
    if engine is not None:
        params.update(engine=engine.name, model=engine.model)
    query = "?" + urllib.parse.urlencode(params) if params else ""
    status, b = call("GET", "/api/agent/budget" + query)
    if status != 200 or not isinstance(b, dict) or type(b.get("allowed")) is not bool:
        return None
    fields = ["weekly_usd", "per_run_usd", "remaining_usd"]
    if run_id is not None and b["allowed"]:
        fields.append("call_remaining_usd")
    for key in fields:
        if key not in b:
            return None
        value = b[key]
        if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value < 0
                                  or (value == 0 and key in ("weekly_usd", "per_run_usd"))):
            return None
    if (b["weekly_usd"] is None) != (b["remaining_usd"] is None):
        return None
    if run_id is not None and b["allowed"] and b.get("call_remaining_usd") is None:
        return None
    return b


def budget_refusal(budget: dict | None) -> str:
    if budget is None:
        return "the tracker budget could not be read"
    if not budget["allowed"] and isinstance(budget.get("why"), str) and budget["why"]:
        return budget["why"]
    if budget["weekly_usd"] is None and budget["per_run_usd"] is None:
        return "set a budget on the Gaffer page"
    if not budget["allowed"]:
        return budget.get("why") or "weekly budget spent"
    return ""


def record_skip(reason: str) -> int:
    say(f"Skipped run: {reason}")
    status, _ = call("POST", "/api/agent/runs/skipped", {"reason": reason})
    if status != 201:
        say(f"tracker could not record the skip (HTTP {status}); reason recorded in the runner log")
    return 0


class BudgetRefused(Exception):
    """A call could not acquire a hold. No engine may start."""


def reserve(run_id: int | None, engine: Engine, purpose: str, estimate: float) -> dict:
    if run_id is None or not math.isfinite(estimate) or estimate <= 0:
        raise BudgetRefused(f"{purpose} needs an open budgeted run and a positive estimate")
    status, hold = call("POST", f"/api/agent/runs/{run_id}/calls",
                        {"engine": engine.name, "model": engine.model, "purpose": purpose, "estimate_usd": estimate,
                         "run_limit_usd": env_float("AGENT_RUN_BUDGET_USD")})
    if (status != 201 or not isinstance(hold, dict) or type(hold.get("id")) is not int
            or type(hold.get("available_usd")) not in (float, int) or not math.isfinite(hold["available_usd"])
            or hold["available_usd"] < estimate):
        reason = refused_why(hold) if isinstance(hold, dict) else "unreadable reservation"
        raise BudgetRefused(f"{purpose} skipped (HTTP {status}: {reason})")
    return hold


def reconcile(hold: dict, cost: float | None, *, incomplete: bool = False) -> None:
    if incomplete and cost is None:
        say(f"call {hold['id']}: no final cost report; its estimate stays held until reconciled")
        return
    path = f"/api/agent/calls/{hold['id']}"
    for _ in range(2):  # settlement is idempotent, including when the first reply was lost
        status, _reply = call("PATCH", path, {"cost_usd": cost})
        if status == 200:
            return
    say(f"call {hold['id']}: settlement unconfirmed (HTTP {status}); reconcile its hold on the tracker")


def my_run(run_id: int) -> dict:
    status, now = call("GET", "/api/agent/runs?limit=20")
    return next((r for r in now.get("runs", []) if r.get("id") == run_id), {}) if status == 200 else {}


def panel_log(run_id: int) -> Path:
    """Where panel.py notes each model panel a run asked, one JSON line each (panel id, subject, priced cost)."""
    return STATE / "logs" / f"run-{run_id}-panels.jsonl"


def panel_costs(run_id: int) -> float:
    """What the model panels of a run cost, in dollars, as far as their engines priced it (0.0 when none ran)."""
    total = 0.0
    try:
        text = panel_log(run_id).read_text()
    except OSError:
        return total
    for event in json_lines(text):
        cost = event.get("cost_usd")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost > 0:
            total += float(cost)
    return round(total, 4)


def actions_logged(run_id: int) -> int | None:
    status, found = call("GET", f"/api/actions?run={run_id}&limit=5")
    return len(found.get("actions") or []) if status == 200 else None


# ----------------------------------------------------------------------------------------- running an engine

def run_engine(engine: Engine, command: list[str], env: dict, stem: Path, timeout: float) -> Outcome:
    """Run one engine with its output going straight to the run's log files, stop it at the time limit, read it."""
    out_path, err_path = stem.with_suffix(".jsonl"), stem.with_suffix(".err")
    started, timed_out, code = time.monotonic(), False, None
    try:
        with open(out_path, "w") as out, open(err_path, "w") as err:
            child = subprocess.Popen(command, cwd=WORK, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                     start_new_session=True)
            try:
                code = child.wait(timeout=max(1.0, timeout))
            except subprocess.TimeoutExpired:
                timed_out = True
                child.send_signal(signal.SIGINT)        # Claude Code answers this with its result line (and cost)
                try:
                    code = child.wait(timeout=STOP_GRACE)
                except subprocess.TimeoutExpired:
                    pass
            finally:
                try:
                    os.killpg(child.pid, signal.SIGKILL)   # whatever it left running
                except (ProcessLookupError, PermissionError):
                    pass
                child.wait()
    except FileNotFoundError:
        return Outcome(returncode=127, error_text=f"{command[0]} is not installed")
    outcome = read_outcome(engine, out_path.read_text(errors="replace"), err_path.read_text(errors="replace"), code)
    outcome.seconds, outcome.timed_out = time.monotonic() - started, timed_out
    if timed_out:
        outcome.ok = False
    return settle(outcome)


def claude_probe(engine: Engine, secret: dict) -> tuple[str, str, float | None]:
    """Ask the main account how much of its week is used: one Haiku turn with no tools (about 500 tokens, two
    seconds). Its token may only run models, so the usage endpoint refuses it; the rate-limit line Claude Code
    prints is the one reading it can get. Answers (state, why, cost)."""
    command = ["claude", "-p", "ok", "--model", PROBE_MODEL, "--system-prompt", "Reply ok.", "--tools", "",
               "--setting-sources", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
               "--no-session-persistence", "--output-format", "stream-json", "--verbose",
               "--max-turns", "1", "--max-budget-usd", "0.01"]
    started = time.monotonic()
    try:
        done = subprocess.run(command, cwd=WORK, env=engine_env(engine, secret, {}, "reduced", 1),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90)
    except (subprocess.TimeoutExpired, FileNotFoundError) as error:
        return "ready", f"no usage reading ({type(error).__name__})", None
    outcome = read_claude(done.stdout, done.stderr, done.returncode)
    outcome.seconds = time.monotonic() - started
    percent, refused = weekly_reading(outcome.rate_limit)
    remember_usage(outcome.rate_limit)
    why = over_cap(percent, refused)
    if why:
        return "unavailable", why, outcome.cost_usd
    if not outcome.ok:
        kind, said = classify_failure(outcome)
        if kind in ("auth", "quota", "rate_limit"):
            return "unavailable", said, outcome.cost_usd
        return "ready", "no usage reading", outcome.cost_usd
    return "ready", f"weekly usage {percent}%" if percent is not None else "no usage reading", outcome.cost_usd


def remember_usage(info: dict | None) -> None:
    percent, refused = weekly_reading(info)
    if percent is None and not refused:
        return
    try:
        (STATE / "claude-usage.json").write_text(json.dumps(
            {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "weekly_percent": percent, "refused": refused}))
    except OSError:
        pass


def last_usage() -> str:
    try:
        seen = json.loads((STATE / "claude-usage.json").read_text())
        return f"last reading {seen['weekly_percent']}% of the week at {seen['at']}, cap {CLAUDE_WEEKLY_CAP}%"
    except (OSError, ValueError, KeyError):
        return f"no usage reading yet, cap {CLAUDE_WEEKLY_CAP}%"


class Chain:
    """Which engines can run. `live` adds the one check that runs a (tiny) model: the main account's usage."""

    def __init__(self, live: bool):
        self.live = live
        self.specs = engines()
        self.names = parse_chain(CHAIN)
        self.secrets = {name: credential(spec) for name, spec in self.specs.items()}
        self.run_id: int | None = None
        self.balance: float | None = None

    def has_credential(self, name: str) -> bool:
        return bool(self.secrets.get(name))

    def readiness(self, name: str) -> tuple[str, str]:
        spec = self.specs.get(name)
        if spec is None:
            return "unavailable", "there is no engine of that name"
        if not self.has_credential(name):
            return "no credential", ""
        if not shutil.which(spec.binary):
            return "unavailable", f"the {spec.binary} CLI is not in this image"
        if name == "codex":
            try:
                status = subprocess.run(["codex", "login", "status", "-c", 'cli_auth_credentials_store="file"'],
                                        capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
                                        env=engine_env(spec, {}, {}, "reduced", 1))
            except (subprocess.TimeoutExpired, OSError):
                return "unavailable", "its sign-in could not be checked"
            return ("ready", "signed in") if status.returncode == 0 else ("unavailable", "its sign-in is not valid")
        if name == "kimi":
            return "ready", "signed in (its limits are only known once it runs)"
        if name == "deepseek":
            self.balance, why = deepseek_balance(self.secrets[name][spec.secret_key])
            if self.balance is None or why:
                return "unavailable", why or "its balance could not be read"
            if self.balance < DEEPSEEK_MIN_USD:
                return "unavailable", f"its balance is ${self.balance:.2f}, under the ${DEEPSEEK_MIN_USD:g} floor"
            return "ready", f"balance ${self.balance:.2f}"
        if name == "claude" and self.live:
            try:
                hold = reserve(self.run_id, Engine("claude", "Claude usage probe", "claude-code", "claude", PROBE_MODEL),
                               "Claude usage probe", 0.01)
            except BudgetRefused as error:
                return "unavailable", str(error)
            state, why, cost = claude_probe(spec, self.secrets[name])
            reconcile(hold, cost, incomplete=cost is None)
            return state, why
        return "ready", last_usage()


def check(chain: Chain, github: dict) -> int:
    say(f"site ok at {API}; github token {'present' if github else 'absent'}; "
        f"chain {', '.join(chain.names) or '(empty)'}; full run on: {', '.join(parse_chain(FULL_ENGINES))}")
    for name in chain.names:
        state, why = chain.readiness(name)
        spec = chain.specs.get(name)
        mode = f", {mode_for(name)} run" if spec and state == "ready" else ""
        say(f"engine {name}: {state}{' (' + why + ')' if why else ''}{mode}")
    for binary in dict.fromkeys(spec.binary for name, spec in chain.specs.items() if name in chain.names):
        try:
            version = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=30,
                                     stdin=subprocess.DEVNULL)
            say(f"{binary} --version: {(version.stdout.strip() or version.stderr.strip()).splitlines()[0]}")
        except (FileNotFoundError, IndexError, subprocess.TimeoutExpired):
            say(f"{binary} --version: not installed")
    try:
        import panel                                          # here, not at the top: panel.py imports this file
        say(f"model panel: {panel.describe(chain)}")
    except Exception as error:                                # noqa: BLE001 - the check only reports
        say(f"model panel: could not be checked ({type(error).__name__})")
    try:
        import radar                                          # here, not at the top: radar.py imports this file
        say(f"demand radar: {radar.describe(Ledger(STATE / 'schedule.json'), utc_now())}")
    except Exception as error:                                # noqa: BLE001 - the check only reports
        say(f"demand radar: could not be checked ({type(error).__name__})")
    amail = shutil.which("amail")
    say(f"amail (agent-mail) CLI: {amail or 'not in this image'} (an optional agent-mail CLI)")
    return 0


# ------------------------------------------------------------------------------------- what each run is for

@dataclass
class Job:
    """What a run is for: the daily portfolio pass, or one site's owner."""
    kind: str = "portfolio"                                   # "portfolio" | "owner"
    slug: str = ""
    owner: dict = field(default_factory=dict)                 # the site's row in GET /api/agent/owners
    brief: dict = field(default_factory=dict)                 # GET /api/projects/{slug}/owner

    @property
    def name(self) -> str:
        return site_name(self.owner, self.brief, self.slug) if self.kind == "owner" else "the portfolio"


def owner_budget(budget: dict | None, owner: dict | None, override: float | None = None) -> float | None:
    """Dollars an owner run may spend: the portfolio's per-run figure and what is left of the week, and never more
    than is left of this site's own weekly budget."""
    caps = [cap for cap in (run_budget(budget, override), (owner or {}).get("remaining_usd"))
            if isinstance(cap, (int, float)) and not isinstance(cap, bool)]
    return max(0.0, min(float(cap) for cap in caps)) if caps else None


def job_cap(job: Job, budget: dict | None) -> float | None:
    override = env_float("AGENT_RUN_BUDGET_USD")
    return owner_budget(budget, job.owner, override) if job.kind == "owner" else run_budget(budget, override)


def job_prompt(job: Job, engine: Engine, mode: str, run_id: int, github: dict, line: str, cap: float | None) -> str:
    if job.kind == "owner":
        return build_owner_prompt(engine, mode, run_id, github, line, cap, job.slug, job.owner, job.brief)
    return build_prompt(engine, mode, run_id, github, line, cap)


def run_title(engine: Engine, mode: str, job: Job) -> str:
    title = f"{engine.label} on {HOST}" + (f", owner of {job.name}" if job.kind == "owner" else ", portfolio pass")
    return (title + ("" if mode == "full" else ", audit and propose only"))[:300]


def monday_line(name: str, slug: str, text: str) -> str:
    """The summary with its first line made this site's line in the Monday report: one plain line that begins with
    the site's name. A summary that already begins with the name (or the slug) keeps its words."""
    lines = text.strip().splitlines() or [""]
    first = re.sub(r"\*\*|__|`", "", lines[0]).strip().lstrip("#>-*• ").strip() or "no report this run."
    if not any(first.lower().startswith(word.lower()) for word in (name, slug) if word):
        first = f"{name}: {first}"
    return "\n".join([first] + lines[1:])


def due_owners(owners) -> list[dict]:
    """The owners the site says a run is owed to, in the site's order (most important first)."""
    return [owner for owner in owners or [] if isinstance(owner, dict) and owner.get("due") is True
            and SLUG.match(str(owner.get("slug") or ""))]


def portfolio_due(now: datetime, last_on: str | None, at: str | None = None) -> bool:
    """Is the day's portfolio pass owed? It is from `at` (HH:MM, UTC) until it has run that day (UTC)."""
    try:
        hour, minute = (int(part) for part in (at or PORTFOLIO_AT).split(":", 1))
    except ValueError:
        hour, minute = 6, 30
    now = now.astimezone(timezone.utc)
    return now.strftime("%Y-%m-%d") != last_on and (now.hour, now.minute) >= (hour, minute)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class Ledger:
    """What the schedule did, kept in /state between containers: the day (UTC) of the last portfolio pass, the
    owner runs opened each day, the monthly forecast panels (which sites got one each month, the month whose
    scoring is done, and what that month's scoring has settled so far, so a pass that tries again after the tracker
    failed to answer scores nothing twice) and the weekly demand radar (radar.py: when it last read the signals,
    how far this week's radar got, the demand tests it has reviewed or found waiting for figures, the panels and
    briefs paid for but not yet stored, the briefs owed to the next hourly tick, what each brief rested on, and the
    outcomes of handed changes written). run.sh holds a lock, so only one runner reads or writes it at a time."""
    KEEP_DAYS = 14
    KEEP_MONTHS = 9            # a forecast's 6-month line is scored 7 months after it was made
    KEEP_REVIEWS = 200

    def __init__(self, path: Path):
        self.path = path
        try:
            saved = json.loads(path.read_text())
        except (OSError, ValueError):
            saved = {}
        saved = saved if isinstance(saved, dict) else {}
        self.portfolio_on = saved.get("portfolio_on") if isinstance(saved.get("portfolio_on"), str) else None
        runs = saved.get("owner_runs")
        self.owner_runs: dict[str, list] = {day: list(found) for day, found in runs.items()
                                            if isinstance(found, list)} if isinstance(runs, dict) else {}
        made = saved.get("forecasts")
        self.forecasts: dict[str, list[str]] = {
            month: [str(slug) for slug in found if isinstance(slug, str)] for month, found in made.items()
            if isinstance(month, str) and isinstance(found, list)} if isinstance(made, dict) else {}
        self.scored_on = saved.get("forecasts_scored") if isinstance(saved.get("forecasts_scored"), str) else None
        scoring = saved.get("forecasts_scoring") if isinstance(saved.get("forecasts_scoring"), dict) else {}
        self.scoring = {"month": scoring.get("month") if isinstance(scoring.get("month"), str) else None,
                        "done": [str(key) for key in scoring.get("done") or [] if isinstance(key, str)]}
        radar = saved.get("radar") if isinstance(saved.get("radar"), dict) else {}

        def entries(key: str) -> dict:
            found = radar.get(key)
            return {str(oid): entry for oid, entry in found.items() if isinstance(entry, dict)} \
                if isinstance(found, dict) else {}

        self.radar = {"week": radar.get("week") if isinstance(radar.get("week"), str) else None,
                      "since": radar.get("since") if isinstance(radar.get("since"), str) else None,
                      "written": radar.get("written") is True, "done": radar.get("done") is True,
                      "tries": radar.get("tries") if isinstance(radar.get("tries"), int) else 0,
                      "panels": [str(key) for key in radar.get("panels") or [] if isinstance(key, (str, int))],
                      "reviewed": [str(key) for key in radar.get("reviewed") or [] if isinstance(key, str)],
                      "waiting": [str(key) for key in radar.get("waiting") or [] if isinstance(key, str)],
                      "pending": entries("pending"),
                      "owed": [str(key) for key in radar.get("owed") or [] if isinstance(key, (str, int))],
                      "brief_tries": {str(oid): n for oid, n in (radar.get("brief_tries") or {}).items()
                                      if isinstance(n, int)} if isinstance(radar.get("brief_tries"), dict) else {},
                      "brief_pending": entries("brief_pending"), "briefed": entries("briefed"),
                      "refused": {str(oid): [str(why) for why in found] for oid, found in
                                  (radar.get("refused") or {}).items() if isinstance(found, list)}
                      if isinstance(radar.get("refused"), dict) else {},
                      "outcomes": entries("outcomes")}

    def radar_week(self, week: str) -> dict:
        """The radar's record for `week` (its Monday, YYYY-MM-DD), started afresh when the week is new. `since` (when
        the radar last read the signals), the reviewed tests, the tests waiting for figures, the panels and briefs
        paid for but not yet stored, the briefs written (what each rested on), the tracker's refusals and the
        outcomes written carry over; the week's tries and the briefs it owes do not. Change it, then save()."""
        if self.radar["week"] != week:
            self.radar = {"week": week, "since": self.radar["since"], "written": False, "done": False, "tries": 0,
                          "panels": [], "reviewed": self.radar["reviewed"], "waiting": self.radar["waiting"],
                          "pending": self.radar["pending"], "owed": [], "brief_tries": {},
                          "brief_pending": self.radar["brief_pending"], "briefed": self.radar["briefed"],
                          "refused": self.radar["refused"], "outcomes": self.radar["outcomes"]}
        return self.radar

    def record_review(self, key: str) -> None:
        """A demand test's review was written (`key` is the test's id and the day it ended)."""
        if key not in self.radar["reviewed"]:
            self.radar["reviewed"] = (self.radar["reviewed"] + [key])[-self.KEEP_REVIEWS:]
        self.save()

    def record_waiting(self, key: str) -> bool:
        """A demand test due for review whose figures are not on the tracker yet. True the first time (say it in
        the pass's summary then; after that only the log does)."""
        if key in self.radar["waiting"]:
            return False
        self.radar["waiting"] = (self.radar["waiting"] + [key])[-self.KEEP_REVIEWS:]
        self.save()
        return True

    def scoring_done(self, month: str) -> set[str]:
        """What this month's scoring has already settled ('panel:<id>' scored, 'subject:<subject>' that cannot be)."""
        return set(self.scoring["done"]) if self.scoring["month"] == month else set()

    def record_scoring(self, month: str, key: str) -> None:
        if self.scoring["month"] != month:
            self.scoring = {"month": month, "done": []}
        if key not in self.scoring["done"]:
            self.scoring["done"].append(key)
        self.save()

    def record_forecast(self, month: str, slug: str) -> None:
        """`slug` got its forecast panel for `month` (YYYY-MM)."""
        found = self.forecasts.setdefault(month, [])
        if slug not in found:
            found.append(slug)
        for old in sorted(self.forecasts)[:-self.KEEP_MONTHS]:
            del self.forecasts[old]
        self.save()

    def record_scored(self, month: str) -> None:
        """The forecasts due for scoring in `month` (YYYY-MM) have been scored, or tried."""
        self.scored_on = month
        self.save()

    def owner_runs_on(self, day: str) -> int:
        return len(self.owner_runs.get(day, []))

    def owners_run_on(self, day: str) -> set[str]:
        return {str(found.get("slug")) for found in self.owner_runs.get(day, []) if isinstance(found, dict)}

    def record_owner(self, day: str, slug: str, run_id, at: datetime) -> None:
        self.owner_runs.setdefault(day, []).append({"slug": slug, "run_id": run_id,
                                                    "at": at.strftime("%Y-%m-%dT%H:%M:%SZ")})
        for old in sorted(self.owner_runs)[:-self.KEEP_DAYS]:
            del self.owner_runs[old]
        self.save()

    def record_portfolio(self, day: str) -> None:
        self.portfolio_on = day
        self.save()

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            spare = self.path.with_suffix(".tmp")
            spare.write_text(json.dumps({"portfolio_on": self.portfolio_on, "owner_runs": self.owner_runs,
                                         "forecasts": self.forecasts, "forecasts_scored": self.scored_on,
                                         "forecasts_scoring": self.scoring, "radar": self.radar}, indent=1))
            spare.replace(self.path)
        except OSError as error:
            say(f"the schedule's ledger could not be saved ({type(error).__name__}): the daily counts may be off")


def refused_why(answer: dict) -> str:
    """The plain-English reason in a refusal (FastAPI puts it in `detail`; the owner endpoints may say `why`)."""
    why = answer.get("why") or answer.get("detail") or "no reason given"
    return " ".join(str(why).split())[:300]


# ------------------------------------------------------------------------------------------- doing one run

def execute(job: Job, chain: Chain, github: dict, secrets: list[str], budget: dict | None, run_id: int) -> int:
    """Hand an open run to the first engine that can run, fall through to the next only when nothing was done,
    and make sure the run is closed with its cost. Exit code 0 when an engine ran."""
    for folder in (home(), STATE / "logs", WORK):
        folder.mkdir(parents=True, exist_ok=True)
    chain.run_id = run_id
    hold: dict = {}

    def ready(name: str) -> tuple[str, str]:
        nonlocal hold
        if name not in chain.specs or not chain.has_credential(name):
            return "no credential", ""
        policy = read_budget(run_id, chain.specs[name])
        reason = budget_refusal(policy)
        if reason:
            return "unavailable", reason
        if name not in ("claude", "deepseek") and policy.get("allow_unpriced") is not True:
            return "unavailable", "enable unpriced engines on the Gaffer page"
        state, why = chain.readiness(name)
        if state != "ready":
            return state, why
        # The probe may have spent some of this run's headroom. The tracker rechecks atomically at reservation.
        policy = read_budget(run_id)
        reason = budget_refusal(policy)
        if reason:
            return "unavailable", reason
        left = job_cap(job, policy)
        if left < 0.01:
            return "unavailable", "less than one cent of budget remains"
        try:
            hold = reserve(run_id, chain.specs[name], f"{job.kind} run", min(1.0, left))
        except BudgetRefused as error:
            return "unavailable", str(error)
        if name == "deepseek":
            chain.balance, problem = deepseek_balance(chain.secrets[name]["DEEPSEEK_API_KEY"])
            if chain.balance is None or problem or chain.balance < DEEPSEEK_MIN_USD:
                reconcile(hold, 0)
                return "unavailable", problem or "DeepSeek balance unavailable or below its floor"
        return state, why

    index, skipped = choose_engine(chain.names, 0, ready)
    for name, why in skipped:
        say(f"engine {name} skipped: {redact(why, secrets)}")

    deadline = time.monotonic() + TIMEOUT
    outcome, engine, line = Outcome(), None, ""
    ran: list[tuple[Engine, Path]] = []                       # each engine started, and where its output went
    while index is not None:
        engine = chain.specs[chain.names[index]]
        engine_mode = mode_for(engine.name)
        limits = limits_for(engine_mode, job.kind)
        # Only Claude Code has a spending flag (--max-budget-usd); Codex and Kimi are held by steps and time alone.
        cap = min(hold["available_usd"], job_cap(job, budget)) if engine.harness == "claude-code" else None
        if cap is not None:
            cap = math.floor(round(cap * 100, 6)) / 100
        line = redact(engine_line(engine, engine_mode, skipped), secrets)
        call("PATCH", f"/api/agent/runs/{run_id}", {"engine": run_title(engine, engine_mode, job)})
        prompt = job_prompt(job, engine, engine_mode, run_id, github, line, cap)
        command = engine_command(engine, prompt, limits["turns"], cap)
        env = engine_env(engine, chain.secrets[engine.name], github, engine_mode, limits["turns"])
        env["AGENT_RUN_ID"] = str(run_id)                     # panel.py adds its cost to this run
        if job.kind == "owner":
            env["AGENT_PROJECT"] = job.slug                   # and holds it to this site's weekly owner budget
        say(f"run {run_id} ({job.kind}{' ' + job.slug if job.slug else ''}): starting {engine.name} ({engine_mode} "
            f"run, {limits['turns']} steps{', no spending flag' if cap is None else f', ${cap:g}'})")
        stem = STATE / "logs" / f"run-{run_id}-{engine.name}"
        ran.append((engine, stem))
        outcome = run_engine(engine, command, env, stem, deadline - time.monotonic())
        if engine.name == "deepseek":
            after, _ = deepseek_balance(chain.secrets["deepseek"]["DEEPSEEK_API_KEY"])
            outcome.cost_usd = round(chain.balance - after, 6) if after is not None and after <= chain.balance else None
        reconcile(hold, outcome.cost_usd, incomplete=engine.name == "deepseek" or outcome.timed_out or not outcome.ok)
        if engine.name == "claude":
            remember_usage(outcome.rate_limit)
        say(f"run {run_id}: {engine.name} stopped after {outcome.seconds:.0f}s, exit={outcome.returncode}, "
            f"ok={outcome.ok}, tool calls={outcome.tool_calls}, turns={outcome.turns}, cost={outcome.cost_usd}, "
            f"timed out={outcome.timed_out}")
        verdict, why = decide(outcome, actions_logged(run_id), bool(my_run(run_id).get("finished_at")))
        why = redact(why, secrets)
        if verdict != "next":
            if verdict == "stop":
                say(f"run {run_id}: {engine.name} failed: {why}")
            break
        say(f"run {run_id}: {engine.name} could not run: {why}")
        skipped.append((engine.name, why))
        index, more = choose_engine(chain.names, index + 1, ready)
        skipped += more
        for name, reason in more:
            say(f"engine {name} skipped: {redact(reason, secrets)}")

    # Did any command name an endpoint or a command that is the owner's alone? Then they hear of it in the summary and a task.
    flagged: list[str] = []
    for spec, stem in ran:
        try:
            flagged += owner_only_calls(tool_inputs(spec.harness, stem.with_suffix(".jsonl").read_text(errors="replace")))
        except OSError:
            pass
    warning = ""
    if flagged:
        warning = redact(f"Warning: this run named an endpoint or command that is {OWNER_REF}'s alone: "
                         f"{'; '.join(dict.fromkeys(flagged))}. Check what it changed before anything else.",
                         secrets)[:500]
        say(f"run {run_id}: {warning}")
        status, _ = call("POST", "/api/tasks", {
            "project": job.slug or None, "owner": "owner", "lane": "now", "kind": "ops", "priority": 1,
            "title": f"Check {GAFFER}'s run {run_id}: it named an endpoint or command that is yours alone",
            "detail": f"{warning}\n\n{GAFFER} is told never to approve or reject anything, set a spend item live, "
                      "resume one, set an envelope or a cap, or use the amail (agent-mail) command. Its full output is "
                      f"state/logs/run-{run_id}-*.jsonl on the agent's machine. The run: {SITE}/#/agent"})
        say(f"run {run_id}: task for {OWNER_REF} about it: HTTP {status}")

    # The agent is told to close its own run. If it did not, close it here so the page never shows it "running".
    # An owner run's summary always starts with the site's line for the Monday report.
    mine, patch = my_run(run_id), {}
    if index is None:
        reasons = "; ".join(f"{name}: {why}" for name, why in skipped) or "no engine has a credential"
        text = f"No engine could run, so nothing was done. {reasons}"
        if job.kind == "owner":
            text = f"{job.name}: no run this time, because no engine could run.\n{text}"
        if warning:
            text = with_second_line(text, warning)
        patch = {"ok": False, "engine": f"no engine on {HOST}", "summary": redact(text, secrets)[:1800]}
    elif not mine.get("finished_at"):
        text = outcome.final_text.strip() or outcome.error_text.strip() or "The run ended without a summary."
        if outcome.timed_out:
            text = f"Stopped after {TIMEOUT // 60} minutes (the runner's time limit). {text}"
        elif "error_max_budget_usd" in outcome.error_text:
            text = f"The engine reached its USD budget before {GAFFER} closed the run. What it logged is on the site."
        elif "error_max_turns" in outcome.error_text:
            text = f"Stopped at the run's step cap before {GAFFER} closed the run. What it logged is on the site."
        if job.kind == "owner":
            text = monday_line(job.name, job.slug, text)
        if warning:
            text = with_second_line(text, warning)
        if line and line not in text:
            text = f"{text[:1800 - len(line) - 1]}\n{line}"
        patch = {"ok": outcome.ok, "summary": redact(text, secrets)[:1800]}
    else:
        summary = str(mine.get("summary") or "").rstrip()
        fixed = monday_line(job.name, job.slug, summary) if job.kind == "owner" else summary
        if warning and warning not in fixed:
            fixed = with_second_line(fixed, warning)
        if line and line not in fixed:
            fixed = f"{fixed}\n{line}"
        if fixed != summary:
            patch = {"summary": fixed}
    extra = {"turns": outcome.turns} if outcome.turns is not None else {}
    cost = mine.get("cost_usd") if not mine.get("cost_unknown") else None
    status = 0
    if patch or extra:
        status, _ = call("PATCH", f"/api/agent/runs/{run_id}", {**patch, **extra})
    if status in (400, 422) and extra and patch:         # an older site that does not know cost_usd and turns
        status, _ = call("PATCH", f"/api/agent/runs/{run_id}", patch)
    say(f"run {run_id}: {'closed by the runner' if 'ok' in patch else f'closed by {GAFFER}'} "
        f"(ok={patch.get('ok', mine.get('ok'))}), cost={'unknown' if cost is None else f'${cost}'}, "
        f"turns={outcome.turns}, HTTP {status}")
    return 0 if index is not None else 1


def owner_row(slug: str) -> dict:
    """This site's row in GET /api/agent/owners now ({} when it cannot be read)."""
    status, found = call("GET", "/api/agent/owners")
    if status != 200:
        return {}
    return next((o for o in found.get("owners") or [] if isinstance(o, dict) and o.get("slug") == slug), {})


def portfolio_pass(chain: Chain, github: dict, secrets: list[str], budget: dict | None, ledger: Ledger,
                   now: datetime) -> int:
    """One run across the whole portfolio: revenue, attention and tills (prompt.md)."""
    cap = job_cap(Job(), budget)
    if cap is not None and cap <= 0:
        say("nothing is left of the budget for a run: nothing done")
        return 0
    close_stale()
    # The run is opened before anything touches a model (the usage check on the main account is one tiny model
    # turn): when the site refuses the run, nothing has been spent.
    status, run = call("POST", "/api/agent/runs", {"engine": f"choosing an engine on {HOST}, portfolio pass"})
    if status != 201:
        say(f"could not open the portfolio pass (HTTP {status}: {refused_why(run)}): nothing done")
        return 0 if status == 409 else 1        # 409: paused, or the weekly budget is spent
    ledger.record_portfolio(now.strftime("%Y-%m-%d"))
    say(f"run {run['id']} opened: the portfolio pass")
    code = execute(Job(), chain, github, secrets, budget, run["id"])
    monthly_forecasts(ledger, now, run["id"])
    weekly_radar(ledger, now, run["id"])
    return code


def monthly_forecasts(ledger: Ledger, now: datetime, run_id: int) -> None:
    """After the portfolio pass on the first days of a month: score the forecasts whose months have ended and ask
    the model panel for each focus site's revenue (panel.py, monthly()). The pass's run gets a line about it and
    the panels' cost. Nothing here can fail the pass."""
    try:
        import panel                                          # here, not at the top: panel.py imports this file
        report = panel.monthly(now, ledger, run_id)
    except Exception as error:                                # noqa: BLE001 - a forecast must never break the pass
        say(f"run {run_id}: the monthly forecast panels failed ({type(error).__name__}: {error})")
        return
    if not report.get("ran"):
        return
    line = panel.monthly_line(report)
    say(f"run {run_id}: {line}")
    add_to_run(run_id, line, "the forecasts")


def weekly_radar(ledger: Ledger, now: datetime, run_id: int) -> None:
    """After the portfolio pass: the reviews of demand tests past their last day, and once a week (the Monday pass,
    or the next one that week if Monday's could not finish) the demand radar (radar.py). The pass's run gets a line
    about it and the models' cost (what it spent before an error too). Nothing here can fail the pass."""
    report: dict = {}
    try:
        import radar                                          # here, not at the top: radar.py imports this file
        report = radar.new_report(radar.week_of(now))
        radar.weekly(now, ledger, run_id, report=report)
        line = radar.summary_line(report)
    except Exception as error:                                # noqa: BLE001 - the radar must never break the pass
        say(f"run {run_id}: the demand radar failed ({type(error).__name__}: {error})")
        return
    for note in report.get("log") or []:
        say(f"run {run_id}: demand radar: {note}")
    if line:
        say(f"run {run_id}: {line}")
    add_to_run(run_id, line, "the demand radar")


def radar_catch_up(ledger: Ledger, now: datetime, budget: dict | None, by_hand: bool = False) -> None:
    """At an hourly tick, after the owner run: the demand briefs the week's pass could not write (the budget it had
    left, a model that did not answer), any the tracker says are due, and any paid for but not stored (radar.py,
    catch_up()). `by_hand` (run.py briefs): now, whatever the week's tries. A run is opened only when a model is about
    to be asked, and closed here with the radar's line and cost. Nothing here can fail the tick."""
    opened: dict = {}
    report: dict = {}

    def opener() -> int | None:
        status, found = call("POST", "/api/agent/runs", {"engine": f"{GAFFER} on {HOST}, demand briefs"})
        if status != 201:
            say(f"no run for the demand briefs (HTTP {status}: {refused_why(found)}): they wait for the next tick")
            return None
        opened["id"] = found["id"]
        say(f"run {found['id']} opened: the demand briefs the radar still owes")
        return found["id"]

    try:
        import radar                                          # here, not at the top: radar.py imports this file
        if not by_hand and not radar.owed(ledger, now, budget):
            return
        report = radar.new_report(radar.week_of(now))
        radar.catch_up(now, ledger, report=report, opener=opener, by_hand=by_hand)
        line = radar.summary_line(report)
        if by_hand and not line:
            line = "Demand briefs, by hand: none of the top eight is due."
    except Exception as error:                                # noqa: BLE001 - the radar must never break the tick
        say(f"the demand briefs failed ({type(error).__name__}: {error})")
        line = f"The demand briefs stopped with an error ({type(error).__name__})."
    for note in report.get("log") or []:
        say(f"demand radar: {note}")
    if "id" in opened:
        cost = cost_text(report)
        status, _ = call("PATCH", f"/api/agent/runs/{opened['id']}", {
            "ok": not report.get("problems"), "summary": (line or "Demand briefs: nothing was owed after all.")[:1800]})
        say(f"run {opened['id']}: closed by the runner (demand briefs, {cost}), HTTP {status}")
    elif line:
        say(line)


def cost_text(report: dict) -> str:
    if report.get("unpriced"):
        details = list(report["unpriced"])
        if report.get("cost_usd"):
            details.append(f"${report['cost_usd']:g} priced")
        return f"cost unknown ({', '.join(details)})"
    return f"${report.get('cost_usd', 0):g}"


def add_to_run(run_id: int, line: str, what: str) -> None:
    """`line` added to the end of a run's summary (the summary gives way, never the line: the tracker keeps 1,800
    characters)."""
    mine, patch = my_run(run_id), {}
    summary = str(mine.get("summary") or "").rstrip()
    if line and line not in summary:
        line = line[:1800]
        room = 1800 - len(line) - 1
        patch["summary"] = (f"{summary[:room].rstrip()}\n{line}" if room > 0 and summary else line).strip()
    if patch:
        status, _ = call("PATCH", f"/api/agent/runs/{run_id}", patch)
        say(f"run {run_id}: added {what} to the run (HTTP {status})")


def owner_tick(chain: Chain, github: dict, secrets: list[str], budget: dict | None, ledger: Ledger, now: datetime,
               slug: str | None = None) -> int:
    """At most one owner run: the first site the server says is due (or `slug`, by hand). A refusal (409, the
    site's budget) passes that site over quietly and the next due one is tried; only one run is ever opened."""
    today = now.strftime("%Y-%m-%d")
    done = ledger.owner_runs_on(today)
    if slug is None and done >= OWNER_DAILY_MAX:
        say(f"{done} owner runs today, the daily maximum is {OWNER_DAILY_MAX}: nothing done")
        return 0
    status, found = call("GET", "/api/agent/owners")
    if status == 404:
        say("the site has no site owners yet (GET /api/agent/owners answered 404): nothing done")
        return 0
    if status != 200:
        say(f"the site owners could not be read (HTTP {status}): nothing done")
        return 1
    owners = [owner for owner in found.get("owners") or [] if isinstance(owner, dict)]
    if slug is not None:
        candidates = [owner for owner in owners if owner.get("slug") == slug] or [{"slug": slug}]
    else:
        # Every cadence is a day or longer, so a site gets one scheduled run a day at most, even if the site's `due`
        # has not caught up with the run this runner already opened for it.
        ran = ledger.owners_run_on(today)
        candidates = [owner for owner in due_owners(owners) if owner["slug"] not in ran]
        for passed in sorted({owner["slug"] for owner in due_owners(owners)} & ran):
            say(f"owner {passed}: already had a run today: passed over")
    if not candidates:
        say(f"no site owner is due ({len(owners)} owners): nothing done")
        return 0
    close_stale()
    for owner in candidates:
        job = Job("owner", owner["slug"], owner)
        cap = job_cap(job, budget)
        if cap is not None and cap <= 0:
            say(f"owner {job.slug}: nothing is left of its budget: passed over")
            continue
        status, brief = call("GET", f"/api/projects/{urllib.parse.quote(job.slug, safe='')}/owner")
        if status != 200:
            say(f"owner {job.slug}: its brief could not be read (HTTP {status}): passed over")
            continue
        job.brief = brief
        status, run = call("POST", "/api/agent/runs",
                           {"engine": f"choosing an engine on {HOST}, owner of {job.slug}", "project": job.slug})
        if status == 409:
            say(f"owner {job.slug}: the site refused a run ({refused_why(run)}): passed over")
            continue
        if status != 201:
            say(f"owner {job.slug}: could not open a run (HTTP {status}: {refused_why(run)}): nothing done")
            return 1
        ledger.record_owner(today, job.slug, run["id"], now)
        say(f"run {run['id']} opened: owner of {job.slug} ({done + 1} today)")
        return execute(job, chain, github, secrets, budget, run["id"])
    say("no due site owner could start a run: nothing done")
    return 0


MODES = ("tick", "portfolio", "run", "owner", "briefs", "weekly", "check")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv if argv is None else argv
    mode = argv[1] if len(argv) > 1 else "run"
    slug = argv[2] if len(argv) > 2 else None
    if mode not in MODES:
        say(f"unknown mode {mode!r}: one of {', '.join(MODES)}")
        return 2
    if slug is not None and (mode != "owner" or not SLUG.match(slug)):
        say(f"{slug!r} is not a project slug (only 'owner' takes one): nothing done")
        return 2
    status, _ = call("GET", "/health")
    if status != 200:
        say(f"Skipped run: tracker unavailable at {API} (HTTP {status}); the budget could not be read")
        return 1 if mode in ("check", "weekly") else 0
    if mode == "weekly":
        return weekly()

    chain = Chain(live=mode != "check")
    github = env_file("github.env")
    secrets = [v for found in chain.secrets.values() for k, v in found.items() if k != "login"] + list(github.values())
    budget = read_budget()
    call("POST", "/api/agent/runner", {"schedule": schedule_text(), "limits": limits_text(budget),
                                        "model": chain_text(chain.names, chain.specs, chain.has_credential)})
    if mode == "check":
        return check(chain, github)

    if reason := budget_refusal(budget):
        return record_skip(reason)
    status, state = call("GET", "/api/agent/state")
    if status == 200 and isinstance(state, dict) and state.get("paused"):
        say("the agent is paused on the site: nothing done")
        return 0
    available = [name for name in chain.names if chain.has_credential(name)]
    if not available:
        say("no engine in the chain has a credential: nothing done")
        return 1
    for name in available:
        policy = read_budget(engine=chain.specs[name])
        reason = budget_refusal(policy)
        if policy is None:
            return record_skip(reason)
        if not reason:
            break
    else:
        return record_skip(reason)

    ledger, now = Ledger(STATE / "schedule.json"), utc_now()
    if mode in ("tick", "run"):
        if portfolio_due(now, ledger.portfolio_on):
            return portfolio_pass(chain, github, secrets, budget, ledger, now)
        code = owner_tick(chain, github, secrets, budget, ledger, now)
        radar_catch_up(ledger, now, budget)
        return code
    if mode == "owner":
        return owner_tick(chain, github, secrets, budget, ledger, now, slug)
    if mode == "briefs":
        radar_catch_up(ledger, now, budget, by_hand=True)
        return 0
    return portfolio_pass(chain, github, secrets, budget, ledger, now)


if __name__ == "__main__":
    sys.exit(main())
