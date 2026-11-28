#!/bin/bash
# Print the crontab lines that run the growth agent: a tick every hour at :30 (the day's portfolio pass at
# AGENT_PORTFOLIO_AT, then the site owners that are due) and the weekly summary on Mondays at 08:00.
# Add them with `crontab -e` on the machine that runs the agent (or translate them to your scheduler).
# To stop the agent instead: pause it on the Gaffer page, or touch "$AGENT_ROOT/STOP".
set -euo pipefail
ROOT="${AGENT_ROOT:-$HOME/sideprojects-agent}"
echo "30 * * * * $ROOT/run.sh tick"
echo "0 8 * * 1 $ROOT/run.sh weekly"
