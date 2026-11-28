"""Render the public snapshot and its monthly observations without client-side requests."""
from datetime import date
from html import escape
from pathlib import Path
from string import Template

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
            name = f'<a href="{escape(row["link"], quote=True)}" rel="noreferrer">{name}</a>'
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


def render(cfg, progress, history):
    day = date.fromisoformat(progress["updated"])
    symbol = cfg["currency_symbol"]
    return Template(TEMPLATE.read_text(encoding="utf-8")).substitute(
        title=escape(cfg["title"]),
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
