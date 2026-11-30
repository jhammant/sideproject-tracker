"""Exercise the static publisher against an in-memory HTTP endpoint. All figures are invented."""
import importlib.util
import json
import re
import subprocess
import sys
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from urllib.request import HTTPHandler
from urllib.response import addinfourl

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "public-progress"
SP = ROOT / "skills" / "sideproject" / "scripts" / "sp.py"
PUBLIC_LINK = "https://public.example/book"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Ledger:
    """The legacy revenue response includes private values even for the published project."""
    def __init__(self, tmp_path):
        self.path = tmp_path / "public-progress.json"
        self.out = tmp_path / "site"
        self.config = {"projects": [{"slug": "allowed", "name": "Book sale", "link": PUBLIC_LINK}],
                       "output_dir": "site"}
        self.requests = []
        self.status = 200
        self.headers = {}
        self.revenue = {
            "today": "2026-10-31", "to": "2026-10-30", "month": "2026-10", "month_to_date": 200,
            "last_30d": 310, "previous_30d": 231, "projected_month": 206.67,
            "target_gbp": 1000, "pct_of_target": 31, "monthly_cost": 9876.54,
            "sources": [{"source": "stripe:secret-account", "gbp": 124}],
            "not_connected": ["missing-feed"], "failing": ["broken-collector"],
            "categories": [{"category": "private-family", "month_to_date": 200}],
            "unattributed": [{"label": "unknown-payment", "gbp": 80}],
            "recurring": {"accounts": {"secret-account": 80}}, "paid": {"funnel": [{"name": "Secret funnel"}]},
            "series": {"dates": ["2026-09-25"], "gbp": [9999]},
            "projects": [
                {"slug": "allowed", "name": "Internal name", "primary_host": "private-one.example",
                 "month_to_date": 100, "last_30d": 140, "previous_30d": 120,
                 "visitors_30d": 876543, "monthly_cost": 7654.32, "share_pct": 99.9},
                {"slug": "secret-slug", "name": "Hidden Brand", "primary_host": "private-two.example",
                 "month_to_date": 23.20, "last_30d": 50, "visitors_30d": 654321, "monthly_cost": 1234.56},
                {"slug": "second-secret", "name": "Hidden Two", "primary_host": "private-three.example",
                 "month_to_date": -3.20, "last_30d": 40, "visitors_30d": 345678, "monthly_cost": 6543.21},
            ],
        }

    def response(self, request):
        self.requests.append(request)
        body = BytesIO(json.dumps(self.revenue).encode())
        result = addinfourl(body, self.headers, request.full_url, self.status)
        result.msg = "fake tracker"
        return result

    def publish(self):
        self.path.write_text(json.dumps(self.config), encoding="utf-8")
        self.exporter.export(self.path)
        return read_json(self.out / "progress.json")

    def files(self):
        return {file.name: file.read_text(encoding="utf-8") for file in self.out.iterdir()}


@pytest.fixture
def ledger(monkeypatch, tmp_path):
    fake = Ledger(tmp_path)
    monkeypatch.syspath_prepend(str(TOOL))
    fake.exporter = load_module("public_export", TOOL / "export.py")
    monkeypatch.setenv("SP_URL", "http://tracker.private.example/mount/")
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setattr(HTTPHandler, "http_open", lambda handler, request: fake.response(request))
    return fake


def test_all_three_files_have_only_public_fields(ledger):
    snapshot = ledger.publish()

    assert snapshot == {
        "updated": "2026-10-31", "target": 1000, "month_to_date": 200, "projected_month": 206.67,
        "last_30d": 310, "previous_30d": 231, "pct_of_target": 20,
        "projects": [{"name": "Book sale", "link": PUBLIC_LINK, "month_to_date": 100, "last_30d": 140,
                      "share_pct": 50}],
        "other_projects": {"month_to_date": 20, "last_30d": 90, "share_pct": 10},
    }
    assert read_json(ledger.out / "history.json") == [
        {"month": "2026-10", "updated": "2026-10-31", "month_to_date": 200, "projects": {"Book sale": 100}}
    ]
    files = ledger.files()
    assert files.keys() == {"progress.json", "history.json", "index.html"}
    for content in files.values():
        for private in ("Internal name", "secret-slug", "Hidden Brand", "second-secret", "Hidden Two",
                        "private-one.example", "private-two.example", "private-three.example", "tracker.private",
                        "876543", "7654.32", "654321", "1234.56", "345678", "6543.21", "9876.54",
                        "missing-feed", "broken-collector", "stripe", "secret-account", "private-family",
                        "unknown-payment", "Secret funnel", "9999", "monthly_cost", "visitors_30d"):
            assert private not in content
    assert len(ledger.requests) == 1
    req = ledger.requests[0]
    assert (req.get_method(), req.full_url) == ("GET", "http://tracker.private.example/mount/api/revenue")


@pytest.mark.parametrize("agent,operator,expected", [
    ("worker-token", "owner-token", "Bearer worker-token"),
    ("", "owner-token", "Bearer owner-token"),
    ("", "", None),
])
def test_bearer_header(ledger, monkeypatch, agent, operator, expected):
    monkeypatch.setenv("SP_AGENT_TOKEN", agent)
    monkeypatch.setenv("SP_ACCESS_TOKEN", operator)
    ledger.publish()
    assert ledger.requests[0].get_header("Authorization") == expected
    assert all("worker-token" not in text and "owner-token" not in text for text in ledger.files().values())


def test_redirect_does_not_forward_token_or_replace_previous_export(ledger, monkeypatch):
    ledger.publish()
    before = ledger.files()
    ledger.requests.clear()
    monkeypatch.setenv("SP_AGENT_TOKEN", "agent-test")
    ledger.status = 302
    ledger.headers["location"] = "http://unrelated.example/"
    with pytest.raises(ValueError, match="HTTP 302"):
        ledger.publish()
    assert len(ledger.requests) == 1
    assert ledger.files() == before


def test_optional_metrics_are_per_project_and_current_only(ledger):
    ledger.config["projects"][0].update(show_visitors=True, show_costs=True)
    ledger.config["projects"].append("second-secret")
    ledger.config["show_other"] = False
    data = ledger.publish()
    assert data["projects"][0]["visitors_30d"] == 876543
    assert data["projects"][0]["monthly_cost"] == 7654.32
    assert data["projects"][1] == {"name": "Hidden Two", "month_to_date": -3.2, "last_30d": 40, "share_pct": -1.6}
    assert "other_projects" not in data
    html = (ledger.out / "index.html").read_text()
    assert "Other projects" not in html
    assert "876,543 visitors in 30 days" in html and "Monthly cost £7,654.32" in html
    assert "7654.32" not in (ledger.out / "history.json").read_text()
    assert len(ledger.requests) == 1


def test_project_named_after_a_host_uses_its_configured_slug(ledger):
    ledger.config["projects"] = ["allowed"]
    ledger.revenue["projects"][0]["name"] = "Book sale (private-one.example)"
    data = ledger.publish()
    assert data["projects"][0]["name"] == "allowed"
    assert all("private-one.example" not in text for text in ledger.files().values())


def test_override_monthly_target_and_labels(ledger):
    ledger.config.update(target=400, currency_symbol="GBP ", title="Open books", owner="Sam",
                         subtitle="A public record", measurement_note="Cash received in pounds.")
    data = ledger.publish()
    assert (data["target"], data["pct_of_target"]) == (400, 50)
    html = (ledger.out / "index.html").read_text()
    for text in ("50%", "GBP 400 monthly target", "Open books", "By Sam", "A public record",
                 "Cash received in pounds.", "Up GBP 79 over the previous period"):
        assert text in html


def test_no_target_unknown_revenue_and_zero_differ(ledger):
    ledger.revenue.update(target_gbp=None, month_to_date=None, last_30d=None, previous_30d=0, projected_month=None)
    for row in ledger.revenue["projects"]:
        row.update(month_to_date=None, last_30d=0)
    data = ledger.publish()
    assert data["target"] is data["pct_of_target"] is data["month_to_date"] is None
    assert data["other_projects"] == {"month_to_date": None, "last_30d": 0, "share_pct": None}
    html = (ledger.out / "index.html").read_text()
    assert "No monthly target set." in html
    assert '<dt>Previous 30 days</dt><dd>£0</dd>' in html
    assert 'class="meter"' not in html
    assert "Not recorded" in html


def test_one_observation_per_month_and_no_backfill(ledger):
    ledger.publish()
    ledger.revenue["month_to_date"] = 210  # a corrected reading on the same day
    ledger.revenue["projects"][0]["month_to_date"] = 110
    ledger.publish()
    october, = read_json(ledger.out / "history.json")
    assert (october["month_to_date"], october["projects"]) == (210, {"Book sale": 110})

    ledger.revenue.update(month="2026-12", today="2026-12-01", month_to_date=0)
    ledger.publish()
    ledger.revenue.update(today="2026-12-03", month_to_date=12)
    ledger.publish()
    entries = read_json(ledger.out / "history.json")
    assert [entry["month"] for entry in entries] == ["2026-10", "2026-12"]
    assert entries[0] == october
    assert entries[1]["month_to_date"] == 12

    before = ledger.files()
    ledger.revenue.update(month="2026-10", today="2026-10-31")
    with pytest.raises(ValueError, match="older"):
        ledger.publish()
    assert ledger.files() == before


def test_immutable_history_cannot_republish_a_withdrawn_name(ledger):
    ledger.publish()
    before = ledger.files()
    ledger.config["projects"] = []
    ledger.revenue.update(month="2026-11", today="2026-11-01")
    with pytest.raises(ValueError, match="outside the current config"):
        ledger.publish()
    assert ledger.files() == before


class PageElements(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.elements = []
        self.text = []
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))

    def handle_data(self, text):
        self.text.append(text)


def test_single_month_page_is_self_contained_and_chart_has_text(ledger):
    ledger.publish()
    html = (ledger.out / "index.html").read_text()
    page = PageElements(html)
    assert set(re.findall(r'https?://[^\s"<>]+', html)) == {PUBLIC_LINK}
    assert not any(tag in ("script", "iframe", "img") or "src" in attrs for tag, attrs in page.elements)
    assert [a["href"] for tag, a in page.elements if tag == "a"] == [PUBLIC_LINK]
    assert "document.cookie" not in html and "@import" not in html
    assert len([tag for tag, _ in page.elements if tag == "svg"]) == 1
    assert any(tag == "rect" and float(attrs["width"].strip("%")) > 0 for tag, attrs in page.elements)
    assert "Oct 2026" in page.text and "£200" in page.text
    assert "How this is measured" in page.text


def test_only_analytics_snippet_is_raw_html(ledger):
    ledger.config.update(title="<script>title</script>", analytics_snippet="<script>/* opted in */</script>")
    ledger.config["projects"][0]["name"] = '<img src=x onerror="window.close()">'
    ledger.publish()
    html = (ledger.out / "index.html").read_text()
    page = PageElements(html)
    assert len([tag for tag, _ in page.elements if tag == "script"]) == 1
    assert not any(tag == "img" for tag, _ in page.elements)
    assert ledger.config["analytics_snippet"] in html


@pytest.mark.parametrize("unsafe", [{"show_costs": "false"}, {"link": "javascript:alert(1)"},
                                    {"link": "https://user:password@public.example"}])
def test_invalid_privacy_settings_fail_before_fetch(ledger, unsafe):
    ledger.config["projects"][0].update(unsafe)
    with pytest.raises(ValueError):
        ledger.publish()
    assert not ledger.requests and not ledger.out.exists()


def test_malformed_response_preserves_previous_files(ledger):
    ledger.publish()
    before = ledger.files()
    ledger.revenue["projects"][0]["month_to_date"] = "private-account"
    with pytest.raises(ValueError, match="finite number"):
        ledger.publish()
    assert ledger.files() == before


def test_cli_delegates_to_exporter_without_flushing_writes(ledger, monkeypatch):
    sp = load_module("progress_sp_cli", SP)
    monkeypatch.setattr(sp, "flush", lambda **kwargs: pytest.fail("export sent queued tracker writes"))
    call = []
    def run(command):
        call.append(command)
        return subprocess.CompletedProcess(command, ledger.exporter.main(command[2:]))
    monkeypatch.setattr(sp.subprocess, "run", run)
    ledger.path.write_text(json.dumps(ledger.config))
    assert sp.main(["progress-export", "--url", "http://override.example", "--config", str(ledger.path)]) == 0
    assert call[0][:2] == [sys.executable, str(TOOL / "export.py")]
    assert ledger.requests[0].full_url == "http://override.example/api/revenue"
    assert (ledger.out / "index.html").is_file()


SITE = "https://ledger.example/progress"
SHOWCASE = [
    {"name": "Folio Press", "url": "https://www.folio.example/", "repo": "https://github.com/someone/folio",
     "description": "Print-ready zines from a Markdown folder, for small publishers.", "category": "Publishing"},
    {"name": "Tide Table", "url": "https://tides.example/uk/", "type": "WebSite",
     "description": "Tide times for UK beaches.", "category": "Publishing"},
    {"name": "Stitchbook", "description": "A pattern notebook for knitters.", "category": "Apps"},
]


def json_ld(html):
    block, = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    return json.loads(block)


def test_site_url_adds_search_metadata_sitemap_and_robots(ledger):
    ledger.config.update(site_url=SITE, page_title="Open books: side projects and revenue", owner="Sam",
                         description="Live side projects and what they earn.", showcase=SHOWCASE)
    ledger.publish()
    files = ledger.files()
    assert files.keys() == {"progress.json", "history.json", "index.html", "robots.txt", "sitemap.xml"}
    html = files["index.html"]
    for tag in ('<title>Open books: side projects and revenue</title>',
                '<meta name="description" content="Live side projects and what they earn.">',
                f'<link rel="canonical" href="{SITE}/">', f'<meta property="og:url" content="{SITE}/">',
                '<meta property="og:title" content="Open books: side projects and revenue">',
                '<meta name="twitter:card" content="summary">'):
        assert tag in html
    assert files["robots.txt"] == f"User-agent: *\nAllow: /\n\nSitemap: {SITE}/sitemap.xml\n"
    assert f"<loc>{SITE}/</loc><lastmod>2026-10-31</lastmod>" in files["sitemap.xml"]

    page, items = json_ld(html)["@graph"]
    assert (page["@type"], page["url"], page["dateModified"]) == ("WebPage", f"{SITE}/", "2026-10-31")
    assert page["mainEntity"] == {"@id": f"{SITE}/#projects"}
    assert items["@type"] == "ItemList" and items["numberOfItems"] == 3
    first, second, third = (entry["item"] for entry in items["itemListElement"])
    assert first == {"@type": "WebApplication", "name": "Folio Press", "url": "https://www.folio.example/",
                     "description": SHOWCASE[0]["description"], "sameAs": "https://github.com/someone/folio",
                     "applicationCategory": "Publishing", "operatingSystem": "Any (web browser)",
                     "creator": {"@type": "Person", "name": "Sam"}}
    assert second["@type"] == "WebSite" and "applicationCategory" not in second
    assert third["@type"] == "SoftwareApplication" and "url" not in third


def test_showcase_links_every_project_with_descriptive_text(ledger):
    ledger.config.update(showcase=SHOWCASE, showcase_title="Try the projects", showcase_intro="Free to use.")
    ledger.publish()
    html = (ledger.out / "index.html").read_text()
    page = PageElements(html)
    anchors = [(attrs.get("class"), attrs["href"]) for tag, attrs in page.elements if tag == "a"]
    assert ("try", "https://www.folio.example/") in anchors and ("try", "https://tides.example/uk/") in anchors
    assert ("repo", "https://github.com/someone/folio") in anchors
    assert "Try Folio Press<span class=\"where\"> at folio.example</span>" in html
    assert "Try Tide Table<span class=\"where\"> at tides.example/uk</span>" in html
    assert "Folio Press source code" in html
    assert "No public site yet" in html and "Stitchbook" in html
    assert [heading for heading in re.findall(r"<h3>(.*?)</h3>", html)] == ["Publishing", "Apps"]
    assert "Try the projects" in page.text and "Free to use." in page.text
    assert "noreferrer" not in html and 'content="strict-origin-when-cross-origin"' in html
    # Without a public URL there is nothing to canonicalise, so no JSON-LD or sitemap either.
    assert "ld+json" not in html and not (ledger.out / "sitemap.xml").exists()


def test_showcase_text_is_escaped_in_html_and_json_ld(ledger):
    ledger.config.update(site_url=SITE, showcase=[{
        "name": '<img src=x onerror="alert(1)">', "url": "https://x.example/?a=1&b=<2>",
        "description": "</script><script>alert(1)</script> & more"}])
    ledger.publish()
    html = (ledger.out / "index.html").read_text()
    page = PageElements(html)
    assert not any(tag == "img" for tag, _ in page.elements)
    assert len([tag for tag, _ in page.elements if tag == "script"]) == 1  # the JSON-LD block only
    item = json_ld(html)["@graph"][1]["itemListElement"][0]["item"]
    assert item["description"] == "</script><script>alert(1)</script> & more"
    assert item["url"] == "https://x.example/?a=1&b=<2>"


@pytest.mark.parametrize("unsafe", [
    {"showcase": [{"name": "A", "description": "d", "url": "javascript:alert(1)"}]},
    {"showcase": [{"name": "A", "description": "d", "repo": "https://u:p@github.com/x"}]},
    {"showcase": [{"name": "A", "description": "d", "primary_host": "private.example"}]},
    {"showcase": [{"name": "A", "description": "d", "type": "Organization"}]},
    {"showcase": [{"name": "A", "description": "d"}, {"name": "A", "description": "e"}]},
    {"showcase": [{"name": "A"}]},
    {"site_url": "ftp://ledger.example/"},
    {"site_url": "https://ledger.example/?utm_source=x"},
])
def test_invalid_showcase_or_site_url_fails_before_fetch(ledger, unsafe):
    ledger.config.update(unsafe)
    with pytest.raises(ValueError):
        ledger.publish()
    assert not ledger.requests and not ledger.out.exists()
