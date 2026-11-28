#!/bin/bash
# Start the growth agent: one short-lived container per run. Schedule it with cron, a systemd timer or anything else
# (hourly "tick", and "weekly" on Monday mornings for the summary). Safe to run by hand:
#   ./run.sh tick | portfolio | run | owner [SLUG] | briefs | weekly | check   (see run.py for what each does)
# Stop the agent for good: touch "$AGENT_ROOT/STOP"  (or pause it on the console's Gaffer page).
#
# Settings (environment, or agent/agent.env next to this script):
#   AGENT_ROOT     the agent's folder on this machine: state/, work/ and secrets/ live here (default: ~/sideprojects-agent)
#   AGENT_NETWORK  the docker network the tracker is on, so SP_API can reach it (default: sideprojects_default)
#   AGENT_USER     uid:gid the container runs as; it must own AGENT_ROOT (default: your own)
#   AGENT_ENV_FILE a file of extra settings passed to the container (SP_API, SP_SITE_URL, SP_AGENT_TOKEN, AGENT_*)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
[ -f "$HERE/agent.env" ] && . "$HERE/agent.env"
ROOT="${AGENT_ROOT:-$HOME/sideprojects-agent}"
NETWORK="${AGENT_NETWORK:-sideprojects_default}"
RUN_AS="${AGENT_USER:-$(id -u):$(id -g)}"
MODE="${1:-run}"
SLUG="${2:-}"
mkdir -p "$ROOT/state/logs" "$ROOT/work" "$ROOT/secrets"
LOG="$ROOT/state/logs/runner.log"

case "$MODE" in
  tick|portfolio|run|owner|briefs|weekly|check) ;;
  *) echo "$(date -u +%FT%TZ) unknown mode '$MODE': nothing done" >> "$LOG"; exit 2 ;;
esac

if [ -e "$ROOT/STOP" ]; then echo "$(date -u +%FT%TZ) STOP file present: nothing done" >> "$LOG"; exit 0; fi

# One engine run at a time. The weekly summary and the check start no model, so they do not wait for the lock: a
# long owner run on a Monday morning must not cost you the summary.
case "$MODE" in
  weekly|check) ;;
  *)
    command -v flock >/dev/null || { echo "flock is required for scheduled runs" >&2; exit 1; }
    exec 9>"$ROOT/state/run.lock"
    if ! flock -n 9; then echo "$(date -u +%FT%TZ) a run is already going: nothing done ($MODE)" >> "$LOG"; exit 0; fi
    ;;
esac

# The secrets folder is mounted whole and read-only (a single-file mount makes docker create a folder when the
# file is missing). It holds claude.env (the Claude Code token) and, optionally, deepseek.env and github.env.
# The Codex and Kimi sign-ins renew themselves, so they live in state/home (see README.md, "Engines").
MOUNTS=(-v "$ROOT/state:/state" -v "$ROOT/work:/work" -v "$ROOT/secrets:/run/agent-secrets:ro")
EXTRA=()
[ -n "${AGENT_ENV_FILE:-}" ] && EXTRA=(--env-file "$AGENT_ENV_FILE")

[ -n "${SP_AGENT_TOKEN:-}" ] && export SP_AGENT_TOKEN && EXTRA+=(--env SP_AGENT_TOKEN)
[ -n "${SP_OWNER_NAME:-}" ] && EXTRA+=(--env "SP_OWNER_NAME=$SP_OWNER_NAME")

# One container per run, removed afterwards. It shares one docker network with the tracker, and nothing else:
# no docker socket, no host folders beyond its own state and work. run.py checks the slug before using it.
docker run --rm --name "sideprojects-agent-$MODE" --network "$NETWORK" --user "$RUN_AS" \
  --memory 3g --cpus 2 --pids-limit 512 "${MOUNTS[@]}" ${EXTRA[@]+"${EXTRA[@]}"} \
  --env SP_ACCESS_TOKEN= --env SP_OWNER_KEY= sideprojects-agent:latest "$MODE" ${SLUG:+"$SLUG"} >> "$LOG" 2>&1
