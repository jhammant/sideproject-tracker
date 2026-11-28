#!/bin/bash
# Build the agent image and check it, on the machine that will run it (here, or over ssh: AGENT_SSH=user@host).
# It does not schedule anything and does not touch any secret: see README.md, "Schedule".
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="${AGENT_ROOT:-\$HOME/sideprojects-agent}"
FILES=("$HERE/.dockerignore" "$HERE/Dockerfile" "$HERE/run.py" "$HERE/panel.py" "$HERE/radar.py" "$HERE/prompt.md" "$HERE/owner_prompt.md")

if [ -z "${AGENT_SSH:-}" ]; then
  ROOT="${AGENT_ROOT:-$HOME/sideprojects-agent}"
  mkdir -p "$ROOT/src" "$ROOT/state/logs" "$ROOT/work" "$ROOT/secrets" && chmod 700 "$ROOT/secrets"
  cp "${FILES[@]}" "$ROOT/src/" && cp "$HERE/run.sh" "$ROOT/run.sh" && chmod 755 "$ROOT/run.sh"
  (cd "$ROOT/src" && docker build -q -t sideprojects-agent:latest .)
  AGENT_ROOT="$ROOT" "$ROOT/run.sh" check && tail -n 3 "$ROOT/state/logs/runner.log"
else
  ssh "$AGENT_SSH" "mkdir -p $ROOT/src $ROOT/state/logs $ROOT/work $ROOT/secrets && chmod 700 $ROOT/secrets"
  rsync -a "${FILES[@]}" "$AGENT_SSH:$ROOT/src/"
  rsync -a "$HERE/run.sh" "$AGENT_SSH:$ROOT/run.sh"
  ssh "$AGENT_SSH" "chmod 755 $ROOT/run.sh && cd $ROOT/src && docker build -q -t sideprojects-agent:latest . && AGENT_ROOT=$ROOT $ROOT/run.sh check && tail -n 3 $ROOT/state/logs/runner.log"
fi
