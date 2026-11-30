"""Render the public snapshot and its monthly observations without client-side requests."""
import json
from datetime import date
from html import escape
from pathlib import Path
from string import Template
from urllib.parse import urlsplit

TEMPLATE = Path(__file__).with_name("page.html")
MISSING = '<span aria-hidden="true">—</span><span class="sr-only">Not recorded</span>'


def money(value, symbol):
    if value is None:
        return MISSING
    digits = f"{abs(value):,.2f}".removesuffix(".00")
    return f"{'−' if value < 0 else ''}{escape(symbol)}{digits}"


def percent(value):
    return MISSING if value is None else f"{value:g}%"


def meter(progress, symbol):
    target = progress["target"]
    if target is None:
        return '<p class="target">No monthly target set.</p>'
    pct = progress["pct_of_target"]
    width = min(100, max(0, pct or 0))
    projection = progress["projected_month"]
    projected_width = min(100, max(0, 100 * projection / target)) if projection is not None else 0
    label = "Progress toward" if pct is None else f"<strong>{percent(pct)}</strong> of"
    semantics = 'aria-hidden="true"' if pct is None else (
        f'role="progressbar" aria-label="Monthly target" aria-valuenow="{width}" '
        f'aria-valuetext="{percent(pct)} of the monthly target"')
    return f"""
    <p class="target">{label} a {money(target, symbol)} monthly target</p>
    <div class="meter" {semantics} style="--forecast-width:{projected_width}%; --actual-width:{width}%"></div>"""


def comparison(progress, symbol):
    now, before = progress["last_30d"], progress["previous_30d"]
    if now is None or before is None:
        return ""
    delta = round(now - before, 2)
    if delta == 0:
        return "<p class=\"comparison\">Level with the previous 30 days</p>"
    direction = "Up" if delta > 0 else "Down"
    return f'<p class="comparison">{direction} {money(abs(delta), symbol)} over the previous period</p>'


def history_chart(history, symbol):
    amounts = [entry["month_to_date"] for entry in history if entry["month_to_date"] is not None]
    low, high = min([0, *amounts]), max([0, *amounts])
    span = high - low or 1
    zero = -low / span * 100
    rows = []
    for entry in reversed(history):
        amount = entry["month_to_date"]
        label = date.fromisoformat(entry["updated"]).strftime("%b %Y")
        length = abs(amount or 0) / span * 100
        x = zero - length if amount is not None and amount < 0 else zero
        bar = f'<rect x="{x:.4f}%" y="4" width="{length:.4f}%" height="12" rx="2"/>'
        rows.append(f"""
          <tr><th scope="row"><time datetime="{entry["month"]}">{label}</time></th>
          <td class="plot"><svg width="100%" height="20" aria-hidden="true">
            <line x1="0" x2="100%" y1="10" y2="10"/>
            {bar}<line class="zero" x1="{zero:.4f}%" x2="{zero:.4f}%" y1="2" y2="18"/>
          </svg></td><td>{money(amount, symbol)}</td></tr>""")
    return "".join(rows)


def project_table(progress, symbol):
    rows = list(progress["projects"])
    if "other_projects" in progress:
        rows.append({"name": "Other projects", **progress["other_projects"]})
    if not rows:
        return '<p class="muted">Only portfolio totals are shared.</p>'
    body = []
    for row in rows:
        name = escape(row["name"])
        if "link" in row:
            name = f'<a href="{escape(row["link"], quote=True)}">{name}</a>'
        details = []
        if "visitors_30d" in row:
            visitors = row["visitors_30d"]
            details.append(f'{visitors:,.0f} visitors in 30 days' if visitors is not None
                           else "Visitors not recorded")
        if "monthly_cost" in row:
            details.append(f'Monthly cost {money(row["monthly_cost"], symbol)}')
        extra = "".join(f"<small>{detail}</small>" for detail in details)
        body.append(f"""
        <tr><th scope="row">{name}{extra}</th>
          <td data-label="This month">{money(row["month_to_date"], symbol)}</td>
          <td data-label="Last 30 days">{money(row["last_30d"], symbol)}</td>
          <td data-label="Month share">{percent(row["share_pct"])}</td></tr>""")
    return f"""
      <table class="projects">
        <caption class="sr-only">Project revenue and share of portfolio revenue this month</caption>
        <thead><tr><th scope="col">Project</th><th scope="col">This month</th>
          <th scope="col">Last 30 days</th><th scope="col">Month share</th></tr></thead>
        <tbody>{''.join(body)}</tbody>
      </table>"""


def display_address(url):
    """What a reader will recognise in the link text: the host without www, plus any path."""
    parts = urlsplit(url)
    return (parts.hostname.removeprefix("www.") + parts.path).rstrip("/")


def showcase_card(project):
    name = escape(project["name"])
    if "url" in project:
        href = escape(project["url"], quote=True)
        title = f'<a href="{href}">{name}</a>'
        links = [f'<a class="try" href="{href}">Try {name}<span class="where"> at '
                 f'{escape(display_address(project["url"]))}</span></a>']
    else:
        title = name
        links = ['<span class="no-site">No public site yet</span>']
    if "repo" in project:
        links.append(f'<a class="repo" href="{escape(project["repo"], quote=True)}">{name} source code</a>')
    return f"""
      <li><h4>{title}</h4><p>{escape(project["description"])}</p>
        <p class="links">{" ".join(links)}</p></li>"""


def showcase_section(cfg):
    projects = cfg["showcase"]
    if not projects:
        return ""
    groups = {}
    for project in projects:
        groups.setdefault(project.get("category"), []).append(project)
    body = []
    for category, members in groups.items():
        heading = f'<h3>{escape(category)}</h3>' if category else ""
        body.append(f'{heading}<ul class="showcase">{"".join(map(showcase_card, members))}</ul>')
    intro = f'<p class="caption">{escape(cfg["showcase_intro"])}</p>' if cfg["showcase_intro"] else ""
    return f"""
<section aria-labelledby="projects" class="directory">
  <h2 id="projects">{escape(cfg["showcase_title"])}</h2>{intro}
  {"".join(body)}
</section>"""


def structured_data(cfg, progress):
    """JSON-LD for search engines: the page, and the showcase as an ItemList of applications and sites."""
    site = cfg["site_url"]
    page = {"@type": "WebPage", "@id": site, "url": site, "name": cfg["page_title"],
            "dateModified": progress["updated"], "inLanguage": "en"}
    description = cfg["description"] or cfg["subtitle"]
    if description:
        page["description"] = description
    if cfg["owner"]:
        page["author"] = {"@type": "Person", "name": cfg["owner"]}
    graph = [page]
    if cfg["showcase"]:
        items = []
        for position, project in enumerate(cfg["showcase"], 1):
            item = {"@type": project["type"], "name": project["name"], "description": project["description"]}
            if "url" in project:
                item["url"] = project["url"]
            if "repo" in project:
                item["sameAs"] = project["repo"]
            if "category" in project and project["type"] != "WebSite":
                item["applicationCategory"] = project["category"]
            if project["type"] == "WebApplication":
                item["operatingSystem"] = "Any (web browser)"
            if cfg["owner"]:
                item["creator"] = {"@type": "Person", "name": cfg["owner"]}
            items.append({"@type": "ListItem", "position": position, "item": item})
        graph.append({"@type": "ItemList", "@id": site + "#projects", "name": cfg["showcase_title"],
                      "numberOfItems": len(items), "itemListElement": items})
        page["mainEntity"] = {"@id": site + "#projects"}
    text = json.dumps({"@context": "https://schema.org", "@graph": graph}, ensure_ascii=False, indent=1)
    # Inside <script>, only these characters could end the element or start markup.
    for char, code in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026")):
        text = text.replace(char, code)
    return f'<script type="application/ld+json">\n{text}\n</script>'


def head_tags(cfg, progress):
    """Description, canonical URL, Open Graph and Twitter card, and JSON-LD when the public URL is known."""
    description = cfg["description"] or cfg["subtitle"]
    tags = []
    if description:
        tags.append(f'<meta name="description" content="{escape(description, quote=True)}">')
    title = escape(cfg["page_title"], quote=True)
    tags += ['<meta property="og:type" content="website">', f'<meta property="og:title" content="{title}">',
             '<meta name="twitter:card" content="summary">', f'<meta name="twitter:title" content="{title}">']
    if description:
        tags += [f'<meta property="og:description" content="{escape(description, quote=True)}">',
                 f'<meta name="twitter:description" content="{escape(description, quote=True)}">']
    if cfg.get("site_url"):
        site = escape(cfg["site_url"], quote=True)
        tags += [f'<link rel="canonical" href="{site}">', f'<meta property="og:url" content="{site}">',
                 structured_data(cfg, progress)]
    return "\n".join(tags)


def robots_txt(site_url):
    return f"User-agent: *\nAllow: /\n\nSitemap: {site_url}sitemap.xml\n"


def sitemap_xml(site_url, updated):
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            f'  <url><loc>{escape(site_url)}</loc><lastmod>{updated}</lastmod><changefreq>daily</changefreq></url>\n'
            '</urlset>\n')


def render(cfg, progress, history):
    day = date.fromisoformat(progress["updated"])
    symbol = cfg["currency_symbol"]
    return Template(TEMPLATE.read_text(encoding="utf-8")).substitute(
        title=escape(cfg["title"]), page_title=escape(cfg["page_title"]), head=head_tags(cfg, progress),
        showcase=showcase_section(cfg),
        subtitle=f'<p class="subtitle">{escape(cfg["subtitle"])}</p>' if cfg["subtitle"] else "",
        byline=f'<span class="byline">By {escape(cfg["owner"])}</span>' if cfg["owner"] else "",
        updated=day.isoformat(), date_label=f"{day.day} {day:%b %Y}", month=day.strftime("%B %Y"),
        current=money(progress["month_to_date"], symbol), meter=meter(progress, symbol),
        projected=money(progress["projected_month"], symbol),
        last=money(progress["last_30d"], symbol), previous=money(progress["previous_30d"], symbol),
        comparison=comparison(progress, symbol), history=history_chart(history, symbol),
        projects=project_table(progress, symbol), note=escape(cfg["measurement_note"]),
        analytics=cfg["analytics_snippet"],
    )
