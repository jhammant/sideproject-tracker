# The growth agent's runner (see README.md here). One short-lived container per run, started by run.sh.
FROM node:22-bookworm-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends git python3 python3-venv python3-pip ca-certificates curl tini tzdata procps \
 && apt-get clean

ENV DISABLE_AUTOUPDATER=1
RUN npm install -g --prefix /usr/local --no-audit --no-fund --allow-scripts=@anthropic-ai/claude-code \
        @anthropic-ai/claude-code@2.1.326 \
 && claude --version

RUN apt-get update && apt-get install -y --no-install-recommends jq gh && apt-get clean

# The fallback engines (run.py, AGENT_ENGINES), pinned. Neither
# needs an install script: Codex ships its binary as an optional package, and Kimi's only tidies up an older CLI.
# DeepSeek needs nothing here: it is Claude Code pointed at DeepSeek's Anthropic-compatible endpoint.
RUN npm install -g --prefix /usr/local --no-audit --no-fund --ignore-scripts \
        @openai/codex@0.166.0 \
        @moonshot-ai/kimi-code@2.3.3 \
 && npm cache clean --force \
 && codex --version && kimi --version

WORKDIR /app
COPY run.py panel.py radar.py prompt.md owner_prompt.md ./

# Defaults live here; override any with AGENT_ENV_FILE (run.sh). Volumes, all under AGENT_ROOT on the host:
#   /state  state/   the engines' home (Claude's settings, the Codex and Kimi sign-ins), the run logs
#   /work   work/    clones the agent makes
#   /run/agent-secrets (ro)  secrets/   claude.env (the Claude Code token, mode 0600) and, optionally,
#                                       deepseek.env (DEEPSEEK_API_KEY=...) and github.env (GH_TOKEN=...)
ENV TZ=UTC \
    PYTHONUNBUFFERED=1 \
    HOME=/state/home \
    SP_API=http://sideprojects:8080 \
    SP_SITE_URL=http://127.0.0.1:8765 \
    AGENT_ENGINES=claude,codex,kimi,deepseek \
    AGENT_FULL_ENGINES=claude \
    AGENT_CLAUDE_WEEKLY_CAP=85 \
    AGENT_DEEPSEEK_MIN_USD=5 \
    AGENT_MODEL=opus \
    AGENT_CODEX_MODEL=gpt-6-astra \
    AGENT_KIMI_MODEL=kimi-code/k3.1-pro \
    AGENT_DEEPSEEK_MODEL=deepseek-v4-pro \
    AGENT_MAX_TURNS=150 \
    AGENT_REDUCED_MAX_TURNS=80 \
    AGENT_TIMEOUT_MINUTES=45 \
    AGENT_MAX_PROJECTS=6 \
    AGENT_MAX_ACTIONS=30 \
    AGENT_MAX_APPROVALS=8 \
    AGENT_MAX_FILLS=5 \
    AGENT_MAX_INBOX=10 \
    AGENT_OWNER_DAILY_MAX=8 \
    AGENT_OWNER_MAX_TURNS=100 \
    AGENT_OWNER_MAX_ACTIONS=15 \
    AGENT_OWNER_MAX_APPROVALS=5 \
    AGENT_PORTFOLIO_AT=06:30 \
    AGENT_PANEL_TIMEOUT_SECONDS=300 \
    AGENT_PANEL_VIEW_BUDGET_USD=1 \
    AGENT_PANEL_SECOND_CLAUDE_MODEL=sonnet \
    AGENT_PANEL_MAX_SITES=5 \
    AGENT_FORECAST_DAYS=3 \
    AGENT_RADAR_CLUSTER_BUDGET_USD=1 \
    AGENT_RADAR_TIMEOUT_SECONDS=600 \
    AGENT_RADAR_TRIES=3 \
    AGENT_RADAR_MAX_OPPORTUNITIES=12 \
    AGENT_RADAR_PACK_CHARS=18000 \
    AGENT_RADAR_MIN_VISITS=100 \
    AGENT_GIT_NAME="Gaffer (growth agent)" \
    AGENT_GIT_EMAIL=gaffer@noreply.example.com \
    AGENT_SECRETS=/run/agent-secrets

# Claude Code refuses bypassPermissions as root; run.sh passes --user (AGENT_USER) to match AGENT_ROOT's owner.
RUN mkdir -p /state/home /work && chown -R 1000:1000 /state /work
USER 1000:1000
ENTRYPOINT ["tini", "--", "python3", "/app/run.py"]
