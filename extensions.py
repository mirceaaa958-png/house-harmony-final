"""Shared helpers, decorators and cross-cutting functions used by all blueprints."""
import os
import time
import threading
from collections import defaultdict, deque
from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo
from functools import wraps

from flask import session, redirect, url_for, abort, request, jsonify, render_template

import config
from database import get_db
from scheduler.trash_rotation import get_trash_tenant
from scheduler.cleaning_rotation import get_cleaning_assignments

APP_TZ = ZoneInfo(config.APP_TIMEZONE)


# ── Rate limiting (dependency-free, in-memory sliding window) ──
# Keyed by client IP + endpoint. Fine for single/few-process deployments; swap
# the store for Redis if you ever scale to many workers.
_rl_lock = threading.Lock()
_rl_hits = defaultdict(deque)


def _client_ip():
    # Honour the first proxy hop if present (behind nginx/Cloudflare), else remote_addr.
    fwd = request.headers.get("X-Forwarded-For", "")
    return fwd.split(",")[0].strip() if fwd else (request.remote_addr or "unknown")


def rate_limit(max_calls, per_seconds):
    """Allow at most `max_calls` per `per_seconds` window, per IP+endpoint.
    On limit, returns 429 (JSON for API-ish paths, an error page otherwise)."""
    def decorator(f):
        @wraps(f)
        def wrapped(*args, **kwargs):
            key = f"{_client_ip()}:{request.endpoint}"
            now = time.time()
            with _rl_lock:
                dq = _rl_hits[key]
                while dq and dq[0] <= now - per_seconds:
                    dq.popleft()
                if len(dq) >= max_calls:
                    retry = int(per_seconds - (now - dq[0])) + 1
                    if request.accept_mimetypes.best == "application/json" or request.is_json:
                        resp = jsonify({"ok": False, "error": "Too many attempts. Please wait."})
                        resp.status_code = 429
                        resp.headers["Retry-After"] = str(retry)
                        return resp
                    return render_template("error.html", code=429,
                        title="Too many attempts",
                        message=f"You've made too many requests. Please wait about {retry} seconds and try again."), 429
                dq.append(now)
            return f(*args, **kwargs)
        return wrapped
    return decorator


def today_local() -> date:
    """Current date in the house's timezone (config.APP_TIMEZONE), independent of the server OS timezone."""
    return datetime.now(APP_TZ).date()


def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in config.ALLOWED_EXTENSIONS


def _safe_send(fn, *args, **kwargs):
    """Send an email without ever letting SMTP errors break the request."""
    try:
        fn(*args, **kwargs)
    except Exception as e:
        print(f"[Mailer] {getattr(fn, '__name__', fn)} failed: {e}")


def _generate_tasks_for_house(conn, house_id, today):
    """Create today's trash task + this week's cleaning tasks if missing. Idempotent.

    The existence check is scoped per (house, type, date) — not per tenant — so a
    day/week's rotation is generated exactly once, for whoever the active tenants were
    at that moment. Tenants who join afterwards are not retroactively assigned tasks
    for dates that already passed, and two tenants can never end up assigned to the
    same day's chore (both bugs that existed when the check was scoped per-tenant).
    """
    tenants = get_house_tenants(house_id)
    if not tenants:
        return 0
    generated = 0

    trash_tenant = get_trash_tenant(tenants, today)
    if trash_tenant:
        existing = conn.execute(
            "SELECT id FROM tasks WHERE house_id=? AND type='trash' AND due_date=?",
            (house_id, today.isoformat())
        ).fetchone()
        if not existing:
            conn.execute("""
                INSERT INTO tasks (house_id, tenant_id, type, description, due_date)
                VALUES (?, ?, 'trash', 'Take out trash', ?)
            """, (house_id, trash_tenant["id"], today.isoformat()))
            generated += 1

    zones = [dict(z) for z in conn.execute(
        "SELECT name FROM zones WHERE house_id=? AND is_active=1 ORDER BY position", (house_id,)
    ).fetchall()]
    assignments = get_cleaning_assignments(tenants, today, zones if zones else None)
    week_start  = today - timedelta(days=today.weekday())
    house       = conn.execute("SELECT cleaning_day FROM houses WHERE id=?", (house_id,)).fetchone()
    clean_day   = house["cleaning_day"] if house else 6
    clean_due   = week_start + timedelta(days=clean_day)

    existing_week = conn.execute(
        "SELECT id FROM tasks WHERE house_id=? AND type='cleaning' AND due_date=?",
        (house_id, clean_due.isoformat())
    ).fetchone()
    if not existing_week:
        for a in assignments:
            conn.execute("""
                INSERT INTO tasks (house_id, tenant_id, type, description, due_date)
                VALUES (?, ?, 'cleaning', ?, ?)
            """, (house_id, a["tenant"]["id"], a["task"], clean_due.isoformat()))
            generated += 1

    return generated


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "tenant_id" not in session:
            return redirect(url_for("auth.login"))
        return f(*args, **kwargs)
    return decorated


def owner_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "owner_id" not in session:
            return redirect(url_for("auth.owner_login"))
        return f(*args, **kwargs)
    return decorated


def get_owned_house(conn, house_id, owner_id):
    """Returns the house row if it exists and belongs to this owner, else None.
    Never trust session["house_id"] for multi-house owners — always verify against the DB."""
    if not house_id:
        return None
    return conn.execute("SELECT * FROM houses WHERE id=? AND owner_id=?", (house_id, owner_id)).fetchone()


def get_tenant_rent(conn, tenant_id):
    """The tenant's individual monthly rent, from their most recent contract.
    Rent is NOT split across the house anymore — the owner sets it per tenant
    when creating the contract. Returns None if the tenant has no contract."""
    row = conn.execute(
        "SELECT rent_amount FROM contracts WHERE tenant_id=? ORDER BY start_date DESC, id DESC LIMIT 1",
        (tenant_id,)
    ).fetchone()
    return row["rent_amount"] if row else None


def get_house_tenants(house_id):
    conn = get_db()
    tenants = conn.execute(
        "SELECT * FROM tenants WHERE house_id=? ORDER BY joined_at", (house_id,)
    ).fetchall()
    conn.close()
    return [dict(t) for t in tenants]


def _apply_penalties_all_houses():
    """Apply -20 XP to all missed tasks across all houses. Called by APScheduler at midnight."""
    yesterday = (today_local() - timedelta(days=1)).isoformat()
    conn = get_db()
    late_tasks = conn.execute("""
        SELECT * FROM tasks WHERE is_locked=0 AND xp_applied=0 AND due_date<=?
    """, (yesterday,)).fetchall()
    for task in late_tasks:
        conn.execute("UPDATE tenants SET xp = xp - 20 WHERE id=?", (task["tenant_id"],))
        conn.execute("UPDATE tasks SET xp_applied=1 WHERE id=?", (task["id"],))
    conn.commit()
    conn.close()
    print(f"[Scheduler] Midnight penalties applied: {len(late_tasks)} tasks penalized.")

