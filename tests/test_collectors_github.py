"""github: repo numbers for tracked projects and the inbox of untracked repos."""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent / "fixtures"))

import httpx  # noqa: E402
import pytest  # noqa: E402
from collectors_support import add_project, conn, no_network, serve, setting  # noqa: E402,F401

from app import config, db  # noqa: E402
from app.collectors import common, github  # noqa: E402


def repo(name, stars=0, forks=0, issues=0, fork=False, private=False, pushed="2026-11-18T10:00:00Z", **extra):
    return {"name": name, "full_name": f"example-user/{name}", "html_url": f"https://github.com/example-user/{name}",
            "description": f"About {name}", "fork": fork, "private": private, "stargazers_count": stars,
            "forks_count": forks, "open_issues_count": issues, "pushed_at": pushed, "language": "Python",
            "archived": False, "homepage": "", "topics": ["tools"], **extra}


def api(pages):
    """A fake api.github.com serving `pages` (lists of repos) by ?page=N."""
    def handler(request):
        page = int(request.url.params.get("page", "1"))
        batch = pages[page - 1] if page <= len(pages) else []
        return 200, {"content-type": "application/json"}, json.dumps(batch)
    return serve({("api.github.com", "/users/example-user/repos"): handler})


def metrics(conn, pid):
    return {r["metric"]: (r["value"], r["source"], r["day"])
            for r in db.rows(conn, "SELECT * FROM project_metrics WHERE project_id = ?", (pid,))}


def test_stars_forks_and_issues_are_written_for_matching_projects(conn):
    mcp = add_project(conn, "chat-ledger", repo="example-user/ChatLedgerMCP")
    by_url = add_project(conn, "snapjar", repo="https://github.com/example-user/snapjar")
    site = api([[repo("ChatLedgerMCP", stars=69, forks=7, issues=3), repo("snapjar", stars=32, forks=1)]])

    summary = github.collect(conn)

    today = db.today()
    assert metrics(conn, mcp) == {"stars": (69.0, "github", today), "forks": (7.0, "github", today),
                                  "open_issues": (3.0, "github", today)}
    assert metrics(conn, by_url)["stars"] == (32.0, "github", today)
    assert summary == "2 repos for example-user: 2 matched to projects, 0 in the inbox"
    assert site.requests[0].headers["user-agent"] == config.USER_AGENT
    assert "authorization" not in site.requests[0].headers


def test_last_push_is_kept_per_repo_under_both_spellings(conn):
    add_project(conn, "snapjar", repo="https://github.com/example-user/snapjar")
    api([[repo("snapjar", pushed="2026-11-19T08:30:00Z"), repo("tokentally", pushed="2026-10-01T00:00:00Z")]])

    github.collect(conn)

    pushed = setting(conn, "repo_pushed")
    assert pushed["example-user/snapjar"] == "2026-11-19T08:30:00Z"
    assert pushed["https://github.com/example-user/snapjar"] == "2026-11-19T08:30:00Z"     # as the project wrote it
    assert pushed["example-user/tokentally"] == "2026-10-01T00:00:00Z"


def test_untracked_repos_go_to_the_inbox_but_forks_and_private_ones_do_not(conn):
    add_project(conn, "snapjar", repo="example-user/snapjar")
    api([[repo("snapjar", stars=32), repo("rewindr", stars=16), repo("a-fork", fork=True),
          repo("hidden", private=True)]])

    github.collect(conn)

    found = {r["key"]: r for r in db.rows(conn, "SELECT * FROM discovered WHERE kind = 'repo'")}
    assert set(found) == {"example-user/rewindr"}
    detail = json.loads(found["example-user/rewindr"]["detail"])
    assert found["example-user/rewindr"]["label"] == "rewindr"
    assert (detail["stars"], detail["url"], detail["language"]) == (16, "https://github.com/example-user/rewindr", "Python")


def test_every_page_is_read(conn):
    first = [repo(f"r{i}") for i in range(100)]
    site = api([first, [repo("last-one", stars=5)]])

    summary = github.collect(conn)

    assert summary.startswith("101 repos")
    assert [r.url.params["page"] for r in site.requests] == ["1", "2"]
    assert db.row(conn, "SELECT count(*) n FROM discovered WHERE kind = 'repo'")["n"] == 101


def test_the_token_is_sent_when_there_is_one_and_never_stored(conn, monkeypatch):
    monkeypatch.setattr(config, "GITHUB_TOKEN", "test-token-value")
    site = api([[repo("snapjar")]])

    github.collect(conn)

    assert site.requests[0].headers["authorization"] == "Bearer test-token-value"
    dump = "\n".join(str(tuple(r)) for t in ("settings", "discovered", "project_metrics")
                     for r in conn.execute(f"SELECT * FROM {t}"))
    assert "test-token-value" not in dump


def test_a_repo_filed_under_a_project_since_last_time_leaves_the_inbox(conn):
    api([[repo("rewindr", stars=16)]])
    github.collect(conn)
    pid = add_project(conn, "rewindr", repo="rewindr")

    github.collect(conn)

    row = db.row(conn, "SELECT state, project_id FROM discovered WHERE key = 'example-user/rewindr'")
    assert row == {"state": "assigned", "project_id": pid}


@pytest.mark.parametrize("answer, message", [
    ((403, {"x-ratelimit-remaining": "0"}, "{}"), "GitHub: rate limit reached (no GITHUB_TOKEN set)"),
    ((500, {}, "oops"), "GitHub: HTTP 500 (no GITHUB_TOKEN set)"),
    (httpx.ConnectTimeout("slow"), "GitHub: timeout"),
    ((200, {"content-type": "application/json"}, "<html>captive portal</html>"), None),
    ((200, {"content-type": "application/json"}, '{"message": "not a list"}'), None),
])
def test_api_failures_fail_the_run_with_a_reason_and_write_nothing(conn, answer, message):
    add_project(conn, "snapjar", repo="example-user/snapjar")
    serve({"api.github.com": answer})

    with pytest.raises(common.CollectorError) as caught:
        github.collect(conn)

    assert message is None or str(caught.value) == message
    assert db.rows(conn, "SELECT * FROM project_metrics") == []


def test_a_strange_user_name_is_refused_before_any_request(conn, monkeypatch):
    monkeypatch.setattr(config, "GITHUB_USER", "../orgs/evil")
    site = serve({})

    with pytest.raises(common.CollectorError):
        github.collect(conn)

    assert site.requests == []
