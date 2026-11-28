"""probe: is each tracked host up, how fast, and how long has its certificate got.

One GET of https://<host>/ per host (redirects followed, 10 s timeout). Up means the final answer is
below 400. The certificate's expiry is read on its own short TLS connection, a few times a day rather
than on every run; when that fails the probe itself is still good and the last known expiry is kept.
"""
import socket
import ssl
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from .. import db
from ..logic import notify
from . import common, net

WORKERS = 8
KEEP_DAYS = 14
CERT_EVERY = 6 * 3600          # seconds between looks at a certificate
CERT_RETRY = 30 * 60           # seconds before trying again after a failed look
CERT_TIMEOUT = 5.0


def cert_expires_at(host: str, timeout: float = CERT_TIMEOUT) -> float | None:
    """When the certificate on host:443 expires (epoch seconds), or None if it could not be read.
    The connection goes to an address that was checked to be public (net.public_address), never to a name that
    points into the home network."""
    try:
        address = net.public_address(host)
        if address is None:
            return None
        ctx = ssl.create_default_context()
        with socket.create_connection((address, 443), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                cert = tls.getpeercert()
        return float(ssl.cert_time_to_seconds(cert["notAfter"]))
    except Exception:
        return None


def check(http, host: str, want_cert: bool) -> dict:
    """Probe one host. Network only, no database."""
    r = net.fetch(http, f"https://{host}/", max_bytes=0)
    up = not r.error and r.status is not None and r.status < 400
    if not up and not r.error and r.status in (404, 405):
        # An API often has nothing at "/": it is up if its health endpoint says so.
        health = net.fetch(http, f"https://{host}/health", max_bytes=0)
        if not health.error and health.status is not None and health.status < 300:
            r, up = health, True
    error = "" if up else (r.error or f"HTTP {r.status}")
    out = {"host": host, "checked_at": db.now(), "ok": 1 if up else 0, "status_code": r.status, "ms": r.ms,
           "error": common.clip(error, 200), "cert_tried": False, "cert_expires": None}
    if want_cert:
        out["cert_tried"] = True
        out["cert_expires"] = cert_expires_at(host)
    return out


def rollup(conn, since_day: str) -> int:
    """uptime_pct and the median response_ms per host per day, for every day from `since_day`."""
    groups: dict[tuple[str, str], list] = {}
    for r in conn.execute("SELECT host, substr(checked_at, 1, 10) AS day, ok, ms FROM probes WHERE checked_at >= ?",
                          (since_day,)):
        groups.setdefault((r["host"], r["day"]), []).append((r["ok"], r["ms"]))
    for (host, day), checks in groups.items():
        good = [ms for ok, ms in checks if ok and ms is not None]
        up = sum(1 for ok, _ in checks if ok)
        db.put_host_metric(conn, host, day, "uptime_pct", round(100.0 * up / len(checks), 2), "probe")
        if good:
            db.put_host_metric(conn, host, day, "response_ms", float(statistics.median(good)), "probe")
    return len(groups)


def alerts(conn, results: list[dict]) -> str | None:
    """The Discord message for this round of checks, or None when nothing changed.

    A host is reported down once it has failed two checks running (one failed check is often a blip), and
    reported back once when it answers again. `probe_alerted` remembers which hosts have been reported, so a
    site that stays down is said once, not every five minutes."""
    alerted = common.get_setting(conn, "probe_alerted", {}) or {}
    alerted = dict(alerted) if isinstance(alerted, dict) else {}
    names = {r["host"]: r["name"] for r in db.rows(
        conn, "SELECT ph.host, p.name FROM project_hosts ph JOIN projects p ON p.id = ph.project_id")}
    down, back = [], []
    for r in results:
        host = r["host"]
        if r["ok"]:
            if host in alerted:
                back.append(f"{host} ({names.get(host, host)}) is back, down since {alerted.pop(host)}")
            continue
        state = db.row(conn, "SELECT down_since FROM host_status WHERE host = ?", (host,))
        since = (state or {}).get("down_since")
        if host not in alerted and since and since < r["checked_at"]:
            alerted[host] = since
            why = r["error"] or (f"answered {r['status_code']}" if r["status_code"] else "no answer")
            down.append(f"{host} ({names.get(host, host)}): {why}")
    common.set_setting(conn, "probe_alerted", {h: s for h, s in alerted.items() if h in {r["host"] for r in results}})
    if not down and not back:
        return None
    lines = []
    if down:
        lines.append(f"**Down: {len(down)} host{'s' if len(down) != 1 else ''}**")
        lines += [f"• {line}" for line in down[:12]] + ([f"• and {len(down) - 12} more"] if len(down) > 12 else [])
    if back:
        lines.append(f"**Back up: {len(back)}**")
        lines += [f"• {line}" for line in back[:12]]
    lines.append(f"{notify.SITE_URL}/#/")
    return "\n".join(lines)


def collect(conn) -> str:
    hosts = [h["host"] for h in common.probe_hosts(conn) if net.trackable(h["host"])]
    certs = common.get_setting(conn, "cert_expiry", {}) or {}     # host -> {"expires": epoch, "checked": epoch}
    now = time.time()
    due = {h for h in hosts if now - float((certs.get(h) or {}).get("checked") or 0) >= CERT_EVERY}

    results = []
    if hosts:
        with net.client() as http, ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="probe") as pool:
            results = list(pool.map(lambda h: check(http, h, h in due), hosts))

    for r in results:
        host = r["host"]
        if r["cert_tried"]:
            known = certs.get(host) or {}
            if r["cert_expires"] is not None:
                certs[host] = {"expires": r["cert_expires"], "checked": now}
            else:   # keep what we knew and look again sooner than usual
                certs[host] = {"expires": known.get("expires"), "checked": now - CERT_EVERY + CERT_RETRY}
        expires = (certs.get(host) or {}).get("expires")
        # Whole days left, rounded down: 0 is "expires today" (still valid), negative is expired.
        cert_days = int((float(expires) - now) // 86400) if expires is not None else None
        conn.execute("INSERT INTO probes(host, checked_at, ok, status_code, ms, error) VALUES(?,?,?,?,?,?)",
                     (host, r["checked_at"], r["ok"], r["status_code"], r["ms"], r["error"]))
        conn.execute(
            "INSERT INTO host_status(host, checked_at, ok, status_code, ms, error, cert_days, down_since) "
            "VALUES(?,?,?,?,?,?,?,?) "
            "ON CONFLICT(host) DO UPDATE SET checked_at = excluded.checked_at, ok = excluded.ok, "
            "status_code = excluded.status_code, ms = excluded.ms, error = excluded.error, "
            "cert_days = excluded.cert_days, "
            "down_since = CASE WHEN excluded.ok = 1 THEN NULL "
            "ELSE COALESCE(host_status.down_since, excluded.checked_at) END",
            (host, r["checked_at"], r["ok"], r["status_code"], r["ms"], r["error"], cert_days,
             None if r["ok"] else r["checked_at"]),
        )
    common.set_setting(conn, "cert_expiry", {h: certs[h] for h in hosts if h in certs})
    message = alerts(conn, results)

    # Daily figures. Today's are refreshed on every run and yesterday's are closed off by the first run
    # after midnight, so a day is never left half counted.
    today = db.today()
    last = common.get_setting(conn, "probe_rollup_day", None)
    rollup(conn, last if isinstance(last, str) and last <= today else "0000-00-00")
    common.set_setting(conn, "probe_rollup_day", today)

    cutoff = (datetime.now(timezone.utc) - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute("DELETE FROM probes WHERE checked_at < ?", (cutoff,))
    conn.commit()
    if message:
        notify.post(message)               # after the commit: a slow or failing Discord never holds the database

    down = [r["host"] for r in results if not r["ok"]]
    if not results:
        return "no hosts to probe"
    summary = f"{len(results)} hosts: {len(results) - len(down)} up, {len(down)} down"
    return summary + (" (" + ", ".join(down[:8]) + ("…" if len(down) > 8 else "") + ")" if down else "")
