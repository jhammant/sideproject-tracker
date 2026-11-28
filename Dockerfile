# Side Project Tracker: FastAPI + SQLite, static console, background collectors. Settings come from the environment
# (see .env.example; pass them with --env-file). Publish the port only to a private network. One process, one worker
# (the collectors' scheduler is a thread inside it, so a second worker would run everything twice).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8080 \
    SP_DB=/data/sideprojects.db \
    SP_SEED_DIR=/app/seed \
    SP_COLLECT=0

# A fixed uid so the host can own the data directory: chown 10001:10001 the folder mounted at /data.
RUN useradd --uid 10001 --user-group --no-create-home --home-dir /app --shell /usr/sbin/nologin app \
 && mkdir -p /app /data && chown app:app /data

WORKDIR /app
COPY requirements.txt ./
# requirements.txt also pins pytest for development; the image runs without it.
RUN grep -v '^pytest' requirements.txt > runtime.txt \
 && pip install --no-cache-dir -r runtime.txt

COPY app ./app
COPY static ./static
COPY seed/playbooks.json ./seed/
COPY demo ./demo
COPY config/*.example* ./config/
# The agent's rule book: GET /api/agent/rules and the brief serve it whole.
COPY docs/GROWTH.md ./docs/GROWTH.md

USER app
VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:%s/health' % os.environ['PORT'], headers={'Authorization': 'Bearer ' + os.environ['SP_ACCESS_TOKEN']}), timeout=4)" || exit 1

CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
