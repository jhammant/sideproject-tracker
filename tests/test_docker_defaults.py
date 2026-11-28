"""The two Docker build contexts and the default Compose deployment."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def rules(path):
    return {line for line in path.read_text().splitlines() if line and not line.startswith("#")}


def test_web_context_only_allows_distribution_files():
    assert (ROOT / ".dockerignore").read_text().splitlines()[0] == "**"
    assert rules(ROOT / ".dockerignore") == {
        "**", "!requirements.txt", "!app/*.py", "!app/api/*.py", "!app/logic/*.py", "!app/collectors/*.py", "!app/schema.sql",
        "!static/index.html", "!static/favicon.svg", "!static/css/*.css", "!static/js/*.js", "!static/js/pages/*.js",
        "!seed/playbooks.json", "!demo/load.py", "!demo/projects.json", "!demo/growth.json",
        "!config/*.example*", "!docs/GROWTH.md",
    }


def test_worker_context_excludes_runtime_state_and_credentials():
    assert (ROOT / "agent/.dockerignore").read_text().splitlines()[0] == "**"
    assert rules(ROOT / "agent/.dockerignore") == {
        "**", "!run.py", "!panel.py", "!radar.py", "!prompt.md", "!owner_prompt.md",
    }
    assert {"agent.env", "agent/secrets/", "agent/state/", "agent/work/"} <= rules(ROOT / ".gitignore")


def test_web_image_copies_generic_inputs_and_defaults_to_passive():
    dockerfile = (ROOT / "Dockerfile").read_text()
    copies = {line for line in dockerfile.splitlines() if line.startswith("COPY ")}
    assert copies == {"COPY requirements.txt ./", "COPY app ./app", "COPY static ./static",
                      "COPY seed/playbooks.json ./seed/", "COPY demo ./demo",
                      "COPY config/*.example* ./config/", "COPY docs/GROWTH.md ./docs/GROWTH.md"}
    assert "SP_COLLECT=0" in dockerfile
    assert "SP_COLLECT=1" not in dockerfile


def test_compose_publishes_only_loopback_and_separates_worker_credentials():
    web, worker = (ROOT / "docker-compose.yml").read_text().split("  gaffer:\n")
    assert web.count("ports:") == 1 and 'ports:\n      - "127.0.0.1:8765:8080"' in web
    assert "tracker-data:/data" in web and "SP_ACCESS_TOKEN:" in web and "SP_AGENT_TOKEN:" in web
    assert 'profiles: ["gaffer"]' in worker and "SP_API: http://web:8080" in worker
    assert "SP_AGENT_TOKEN:" in worker and "condition: service_healthy" in worker
    assert all(key not in worker for key in ("ports:", "SP_ACCESS_TOKEN", "SP_OWNER_KEY", "env_file:", "tracker-data:/"))
