import os
import secrets
import hashlib
import json
from datetime import datetime, timedelta, date

from flask import (Blueprint, render_template, request, redirect,
                   url_for, session, jsonify, send_file, abort, current_app)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

import config
from database import get_db
from translations import get_t
from extensions import (today_local, allowed_file, _safe_send, login_required,
                        owner_required, get_house_tenants, _generate_tasks_for_house,
                        _apply_penalties_all_houses)
from scheduler.trash_rotation import get_trash_tenant, get_upcoming_trash
from scheduler.cleaning_rotation import get_cleaning_assignments, get_week_number, get_cleaning_deadline
from mailer_service.mailer import (send_bulk_complaint_email, send_rent_update_email,
    send_task_reminder_email, send_task_missed_email,
    send_weekly_summary_email, send_xp_penalty_email, send_welcome_email)
from mailer_service.invite_mailer import send_invite_email
from mailer_service.push_service import send_push_to_tenant, send_push_to_house
from gdpr.data_deletion import delete_tenant_data
from gdpr.data_export import export_tenant_data
from gdpr.consent_log import log_consent

owner_bp = Blueprint("owner", __name__)


def _initials(name):
    p = (name or "?").split()
    return ((p[0][0] + (p[1][0] if len(p) > 1 else p[0][-1])) if p else "?").upper()


def _owner_house_cards(conn, house_ids):
    """Statistici rapide pentru fiecare casa (folosit in sidebar + portofoliu)."""
    cards = []
    for hid in house_ids:
        h = conn.execute("SELECT * FROM houses WHERE id=?", (hid,)).fetchone()
        if not h:
            continue
        tenants_n = conn.execute(
            "SELECT COUNT(*) FROM tenants WHERE house_id=?", (hid,)
        ).fetchone()[0]
        done  = conn.execute("SELECT COUNT(*) FROM tasks WHERE house_id=? AND is_locked=1", (hid,)).fetchone()[0]
        total = conn.execute("SELECT COUNT(*) FROM tasks WHERE house_id=?", (hid,)).fetchone()[0]
        open_c = conn.execute(
            "SELECT COUNT(*) FROM complaints WHERE house_id=? AND status='open'", (hid,)
        ).fetchone()[0]
        cards.append({
            "id": h["id"], "name": h["name"], "address": h["address"] or "",
            "tenants": tenants_n,
            "rate": round(done / total * 100) if total else 0,
            "complaints": open_c,
        })
    return cards



def _owner_ctx(active_page=None):
    """Context comun pentru toate paginile Owner Console (sidebar + identitate)."""
    conn = get_db()
    houses = _owner_house_cards(conn, [session["house_id"]])
    conn.close()
    today = today_local()
    return {
        "houses": houses,
        "owner_name": session.get("name", ""),
        "active_house": None,
        "active_page": active_page,
        "current_month_index": today.month - 1,  # 0-based, pentru JS
        "current_year": today.year,
    }



@owner_bp.route("/owner")
@owner_required
def owner_console():
    """Acasa: portofoliul + panoul 'necesita atentia ta'."""
    return render_template("owner_dashboard.html", **_owner_ctx("home"))


# Paginile de administrare — VIZUALE deocamdata (date exemplu).
# Structura DB exista deja (join_requests, rooms, contracts,
# maintenance_tickets); conectarea se face pe loturi.

@owner_bp.route("/owner/rents")
@owner_required
def owner_rents():
    house_id = session["house_id"]
    today = today_local()
    year  = request.args.get("y", type=int) or today.year
    mnum  = request.args.get("m", type=int) or today.month
    month_str = f"{year:04d}-{mnum:02d}"
    MONTHS = ['Ianuarie','Februarie','Martie','Aprilie','Mai','Iunie','Iulie',
              'August','Septembrie','Octombrie','Noiembrie','Decembrie']

    conn = get_db()
    bconfig = conn.execute("SELECT * FROM bills_config WHERE house_id=?", (house_id,)).fetchone()
    rent_amount = bconfig["rent_amount"] if bconfig else 0

    tenants = [dict(t) for t in conn.execute(
        "SELECT * FROM tenants WHERE house_id=? ORDER BY name", (house_id,)
    ).fetchall()]
    n = max(len(tenants), 1)
    per_person = round(rent_amount / n, 2) if rent_amount else 0

    payments = {p["tenant_id"]: dict(p) for p in conn.execute(
        "SELECT * FROM rent_payments WHERE house_id=? AND month=?", (house_id, month_str)
    ).fetchall()}

    house = conn.execute("SELECT address FROM houses WHERE id=?", (house_id,)).fetchone()
    conn.close()

    rows = []
    for t in tenants:
        p = payments.get(t["id"])
        paid = bool(p and p["status"] == "paid")
        rows.append({
            "id": t["id"], "name": t["name"], "initials": _initials(t["name"]),
            "amount": p["amount"] if p else per_person,
            "paid": paid,
        })

    collected  = round(sum(r["amount"] for r in rows if r["paid"]), 2)
    late_rows  = [r for r in rows if not r["paid"]]
    pending    = round(sum(r["amount"] for r in late_rows), 2)

    prev_m, prev_y = (12, year - 1) if mnum == 1  else (mnum - 1, year)
    next_m, next_y = (1,  year + 1) if mnum == 12 else (mnum + 1, year)

    return render_template("owner_rents.html", **_owner_ctx("rents"),
        rows=rows, collected=collected, pending=pending, late_count=len(late_rows),
        rent_amount=rent_amount, per_person=per_person,
        house_address=house["address"] if house else "",
        month_label=f"{MONTHS[mnum-1]} {year}", month_str=month_str,
        prev_m=prev_m, prev_y=prev_y, next_m=next_m, next_y=next_y,
    )


@owner_bp.route("/owner/rents/mark", methods=["POST"])
@owner_required
def owner_rents_mark():
    house_id  = session["house_id"]
    data      = request.get_json() or {}
    tenant_id = data.get("tenant_id")
    month     = data.get("month")
    amount    = float(data.get("amount", 0))
    paid      = bool(data.get("paid"))
    if not tenant_id or not month:
        return jsonify({"ok": False}), 400

    status  = "paid" if paid else "unpaid"
    paid_at = datetime.utcnow() if paid else None
    conn = get_db()
    existing = conn.execute(
        "SELECT id FROM rent_payments WHERE tenant_id=? AND month=?", (tenant_id, month)
    ).fetchone()
    if existing:
        conn.execute("UPDATE rent_payments SET status=?, amount=?, paid_at=? WHERE id=?",
                     (status, amount, paid_at, existing["id"]))
    else:
        conn.execute("""
            INSERT INTO rent_payments (house_id, tenant_id, month, amount, status, paid_at)
            VALUES (?,?,?,?,?,?)
        """, (house_id, tenant_id, month, amount, status, paid_at))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/rents/remind", methods=["POST"])
@owner_required
def owner_rents_remind():
    house_id = session["house_id"]
    month    = (request.get_json() or {}).get("month")
    conn = get_db()
    tenants  = conn.execute("SELECT id, name FROM tenants WHERE house_id=?", (house_id,)).fetchall()
    paid_ids = {p["tenant_id"] for p in conn.execute(
        "SELECT tenant_id FROM rent_payments WHERE house_id=? AND month=? AND status='paid'",
        (house_id, month)
    ).fetchall()}
    sent = 0
    for t in tenants:
        if t["id"] not in paid_ids:
            send_push_to_tenant(conn, t["id"], "Reminder chirie 🏠",
                                 "Chiria ta e restantă. Te rugăm să o achiți cât mai curând.", url="/bills")
            sent += 1
    conn.close()
    return jsonify({"ok": True, "sent": sent})


@owner_bp.route("/owner/rooms")
@owner_required
def owner_rooms():
    return render_template("owner_rooms.html", **_owner_ctx("rooms"))


@owner_bp.route("/owner/contracts")
@owner_required
def owner_contracts():
    return render_template("owner_contracts.html", **_owner_ctx("contracts"))


@owner_bp.route("/owner/maintenance")
@owner_required
def owner_maintenance():
    return render_template("owner_maintenance.html", **_owner_ctx("maintenance"))


@owner_bp.route("/owner/finance")
@owner_required
def owner_finance():
    return render_template("owner_finance.html", **_owner_ctx("finance"))


@owner_bp.route("/owner/reports")
@owner_required
def owner_reports():
    return render_template("owner_reports.html", **_owner_ctx("reports"))


@owner_bp.route("/owner/settings")
@owner_required
def owner_settings():
    return render_template("owner_settings.html", **_owner_ctx("settings"))



def _ini(name):
    p = (name or "?").split()
    return ((p[0][0] + (p[1][0] if len(p) > 1 else p[0][-1])) if p else "?").upper()


def _house_page_ctx(hid):
    """Common validation + header data shared by the hub and every house sub-page."""
    if hid != session["house_id"]:
        abort(403)
    conn = get_db()
    houses = _owner_house_cards(conn, [session["house_id"]])
    house  = conn.execute("SELECT * FROM houses WHERE id=?", (hid,)).fetchone()

    if house and not house["code"]:
        from blueprints.auth import _generate_house_code
        code = _generate_house_code(conn)
        conn.execute("UPDATE houses SET code=? WHERE id=?", (code, hid))
        conn.commit()
        house = conn.execute("SELECT * FROM houses WHERE id=?", (hid,)).fetchone()

    return conn, dict(house) if house else {}, houses


@owner_bp.route("/owner/house/<int:hid>")
@owner_required
def owner_house(hid):
    """Hub: statistici casa + carduri catre fiecare sectiune dedicata."""
    conn, house, houses = _house_page_ctx(hid)

    tenants_n = conn.execute("SELECT COUNT(*) FROM tenants WHERE house_id=?", (hid,)).fetchone()[0]
    complaints_n = conn.execute("SELECT COUNT(*) FROM complaints WHERE house_id=? AND status='open'", (hid,)).fetchone()[0]
    done_all  = conn.execute("SELECT COUNT(*) FROM tasks WHERE house_id=? AND is_locked=1", (hid,)).fetchone()[0]
    total_all = conn.execute("SELECT COUNT(*) FROM tasks WHERE house_id=?", (hid,)).fetchone()[0]
    rules_n = conn.execute("SELECT COUNT(*) FROM house_rules WHERE house_id=?", (hid,)).fetchone()[0]
    zones_n = conn.execute("SELECT COUNT(*) FROM zones WHERE house_id=? AND is_active=1", (hid,)).fetchone()[0]
    bconfig = conn.execute("SELECT rent_amount FROM bills_config WHERE house_id=?", (hid,)).fetchone()
    rent_set = bool(bconfig and bconfig["rent_amount"])
    week_ago = (today_local() - timedelta(days=7)).isoformat()
    photos_n = conn.execute(
        "SELECT COUNT(*) FROM tasks WHERE house_id=? AND photo_path IS NOT NULL AND due_date>=?", (hid, week_ago)
    ).fetchone()[0]

    ov = {
        "done": done_all,
        "pending": total_all - done_all,
        "complaints": complaints_n,
        "tenants": tenants_n,
        "rate": round(done_all / total_all * 100) if total_all else 0,
    }
    conn.close()
    return render_template("owner_house.html",
        houses=houses, owner_name=session.get("name", ""),
        active_house=hid, house=house, ov=ov,
        rules_n=rules_n, zones_n=zones_n, rent_set=rent_set, photos_n=photos_n)


@owner_bp.route("/owner/house/<int:hid>/tenants")
@owner_required
def owner_house_tenants(hid):
    conn, house, houses = _house_page_ctx(hid)
    tenants = []
    for t in conn.execute("SELECT * FROM tenants WHERE house_id=? ORDER BY xp DESC", (hid,)).fetchall():
        d = dict(t); d["initials"] = _ini(d["name"]); tenants.append(d)
    conn.close()
    return render_template("owner_house_tenants.html",
        houses=houses, owner_name=session.get("name", ""),
        active_house=hid, house=house, tenants=tenants)


@owner_bp.route("/owner/house/<int:hid>/complaints")
@owner_required
def owner_house_complaints(hid):
    conn, house, houses = _house_page_ctx(hid)
    complaints = [dict(c) for c in conn.execute(
        "SELECT * FROM complaints WHERE house_id=? AND status='open' ORDER BY created_at DESC", (hid,)
    ).fetchall()]
    tenants = [dict(t) for t in conn.execute("SELECT id, name FROM tenants WHERE house_id=? ORDER BY name", (hid,)).fetchall()]
    conn.close()
    return render_template("owner_house_complaints.html",
        houses=houses, owner_name=session.get("name", ""),
        active_house=hid, house=house, complaints=complaints, tenants=tenants)


@owner_bp.route("/owner/house/<int:hid>/tasks")
@owner_required
def owner_house_tasks(hid):
    conn, house, houses = _house_page_ctx(hid)
    tasks = [dict(t) for t in conn.execute("""
        SELECT tk.*, tn.name AS tenant_name FROM tasks tk
        JOIN tenants tn ON tn.id = tk.tenant_id
        WHERE tk.house_id=? ORDER BY tk.due_date DESC LIMIT 60
    """, (hid,)).fetchall()]
    conn.close()
    return render_template("owner_house_tasks.html",
        houses=houses, owner_name=session.get("name", ""),
        active_house=hid, house=house, tasks=tasks,
        today_iso=today_local().isoformat())


@owner_bp.route("/owner/house/<int:hid>/photos")
@owner_required
def owner_house_photos(hid):
    conn, house, houses = _house_page_ctx(hid)
    conn.close()
    return render_template("owner_house_photos.html",
        houses=houses, owner_name=session.get("name", ""),
        active_house=hid, house=house)


@owner_bp.route("/owner/house/<int:hid>/rules")
@owner_required
def owner_house_rules(hid):
    conn, house, houses = _house_page_ctx(hid)
    rules = [dict(r) for r in conn.execute(
        "SELECT * FROM house_rules WHERE house_id=? ORDER BY position ASC, id ASC", (hid,)
    ).fetchall()]
    conn.close()
    return render_template("owner_house_rules.html",
        houses=houses, owner_name=session.get("name", ""),
        active_house=hid, house=house, rules=rules)


@owner_bp.route("/owner/house/<int:hid>/zones")
@owner_required
def owner_house_zones(hid):
    conn, house, houses = _house_page_ctx(hid)
    zones = [dict(z) for z in conn.execute(
        "SELECT id, name, position FROM zones WHERE house_id=? AND is_active=1 ORDER BY position ASC", (hid,)
    ).fetchall()]
    conn.close()
    return render_template("owner_house_zones.html",
        houses=houses, owner_name=session.get("name", ""),
        active_house=hid, house=house, zones=zones)


@owner_bp.route("/owner/house/<int:hid>/bills")
@owner_required
def owner_house_bills(hid):
    conn, house, houses = _house_page_ctx(hid)
    tenants_n = conn.execute("SELECT COUNT(*) FROM tenants WHERE house_id=?", (hid,)).fetchone()[0]
    month = today_local().strftime("%Y-%m")
    bconfig = conn.execute("SELECT * FROM bills_config WHERE house_id=?", (hid,)).fetchone()
    utilities = [dict(u) for u in conn.execute(
        "SELECT * FROM utilities WHERE house_id=? AND month=? ORDER BY name", (hid, month)
    ).fetchall()]
    n_tenants     = max(tenants_n, 1)
    rent_amount   = bconfig["rent_amount"]   if bconfig else 0
    rent_due_date = bconfig["rent_due_date"] if bconfig else None
    common_budget = bconfig["common_budget"] if bconfig else 0
    rent_per      = round(rent_amount / n_tenants, 2) if rent_amount else 0
    bills = {
        "rent_amount": rent_amount, "rent_due_date": rent_due_date, "rent_per": rent_per,
        "common_budget": common_budget, "utilities": utilities, "n": n_tenants,
    }
    conn.close()
    return render_template("owner_house_bills.html",
        houses=houses, owner_name=session.get("name", ""),
        active_house=hid, house=house, bills=bills)


@owner_bp.route("/owner/house/<int:hid>/settings")
@owner_required
def owner_house_settings(hid):
    conn, house, houses = _house_page_ctx(hid)
    conn.close()
    return render_template("owner_house_settings.html",
        houses=houses, owner_name=session.get("name", ""),
        active_house=hid, house=house)


# ── ACȚIUNI DE ADMINISTRARE (mutate din fostul dashboard /admin) ──────

@owner_bp.route("/owner/invite", methods=["POST"])
@owner_required
def owner_invite():
    house_id = session["house_id"]
    name     = request.form.get("name", "").strip()
    email    = request.form.get("email", "").strip().lower()

    token      = secrets.token_urlsafe(32)
    expires_at = datetime.utcnow() + timedelta(hours=72)

    conn = get_db()
    conn.execute("""
        INSERT INTO invites (house_id, email, name, token, expires_at)
        VALUES (?, ?, ?, ?, ?)
    """, (house_id, email, name, token, expires_at))
    conn.commit()
    house = conn.execute("SELECT name FROM houses WHERE id=?", (house_id,)).fetchone()
    conn.close()

    _safe_send(send_invite_email, email, name, house["name"], token,
               request.host_url.rstrip("/"))

    return jsonify({"ok": True, "token": token})


@owner_bp.route("/owner/complaint/validate", methods=["POST"])
@owner_required
def owner_complaint_validate():
    data         = request.get_json()
    complaint_id = data.get("complaint_id")
    target_id    = data.get("target_tenant_id")

    conn = get_db()
    conn.execute("UPDATE complaints SET status='resolved', xp_target_id=? WHERE id=?",
                 (target_id, complaint_id))
    if target_id:
        conn.execute("UPDATE tenants SET xp = xp - 5 WHERE id=?", (target_id,))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/complaint/dismiss", methods=["POST"])
@owner_required
def owner_complaint_dismiss():
    data         = request.get_json()
    complaint_id = data.get("complaint_id")
    conn = get_db()
    conn.execute("UPDATE complaints SET status='resolved' WHERE id=?", (complaint_id,))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/tenant/<int:tenant_id>/remove", methods=["POST"])
@owner_required
def owner_remove_tenant(tenant_id):
    house_id = session["house_id"]
    conn = get_db()
    tenant = conn.execute(
        "SELECT * FROM tenants WHERE id=? AND house_id=?", (tenant_id, house_id)
    ).fetchone()
    conn.close()
    if not tenant:
        return jsonify({"ok": False, "error": "Cannot remove"}), 400
    delete_tenant_data(tenant_id)
    return jsonify({"ok": True})


@owner_bp.route("/owner/house/update", methods=["POST"])
@owner_required
def owner_house_update():
    house_id = session["house_id"]
    conn = get_db()
    conn.execute("""
        UPDATE houses SET cleaning_day=?, trash_freq=?, photo_required=?, split_type=?
        WHERE id=?
    """, (
        int(request.form.get("cleaning_day", 6)),
        request.form.get("trash_freq", "daily"),
        1 if request.form.get("photo_required") == "yes" else 0,
        request.form.get("split_type", "zones"),
        house_id
    ))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/house/code/regenerate", methods=["POST"])
@owner_required
def owner_house_code_regenerate():
    from blueprints.auth import _generate_house_code
    house_id = session["house_id"]
    conn = get_db()
    code = _generate_house_code(conn)
    conn.execute("UPDATE houses SET code=? WHERE id=?", (code, house_id))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "code": code})


@owner_bp.route("/owner/zones")
@owner_required
def owner_zones_get():
    house_id = session["house_id"]
    conn = get_db()
    zones = [dict(z) for z in conn.execute(
        "SELECT id, name, position FROM zones WHERE house_id=? AND is_active=1 ORDER BY position ASC",
        (house_id,)
    ).fetchall()]
    conn.close()
    return jsonify(zones)


@owner_bp.route("/owner/zones/add", methods=["POST"])
@owner_required
def owner_zones_add():
    house_id = session["house_id"]
    data = request.get_json() or {}
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"ok": False, "error": "Name required"}), 400
    conn = get_db()
    max_pos = conn.execute(
        "SELECT COALESCE(MAX(position),0) FROM zones WHERE house_id=? AND is_active=1", (house_id,)
    ).fetchone()[0]
    conn.execute("INSERT INTO zones (house_id, name, position) VALUES (?,?,?)", (house_id, name, max_pos + 1))
    conn.commit()
    zone_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.close()
    return jsonify({"ok": True, "zone": {"id": zone_id, "name": name, "position": max_pos + 1}})


@owner_bp.route("/owner/zones/delete", methods=["POST"])
@owner_required
def owner_zones_delete():
    house_id = session["house_id"]
    data = request.get_json() or {}
    zone_id = data.get("id")
    conn = get_db()
    conn.execute("UPDATE zones SET is_active=0 WHERE id=? AND house_id=?", (zone_id, house_id))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/zones/reorder", methods=["POST"])
@owner_required
def owner_zones_reorder():
    house_id = session["house_id"]
    data = request.get_json() or {}
    ordered_ids = data.get("ids", [])
    conn = get_db()
    for i, zone_id in enumerate(ordered_ids):
        conn.execute("UPDATE zones SET position=? WHERE id=? AND house_id=?", (i, zone_id, house_id))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/apply-penalties", methods=["POST"])
@owner_required
def owner_apply_penalties():
    """Manual trigger from the Owner Console — same logic as the nightly job but scoped to this house."""
    house_id  = session["house_id"]
    yesterday = (today_local() - timedelta(days=1)).isoformat()
    conn = get_db()
    late_tasks = conn.execute("""
        SELECT * FROM tasks
        WHERE house_id=? AND is_locked=0 AND xp_applied=0 AND due_date<=?
    """, (house_id, yesterday)).fetchall()

    penalized = 0
    for task in late_tasks:
        conn.execute("UPDATE tenants SET xp = xp - 20 WHERE id=?", (task["tenant_id"],))
        conn.execute("UPDATE tasks SET xp_applied=1 WHERE id=?", (task["id"],))
        penalized += 1

    conn.commit()
    conn.close()
    return jsonify({"ok": True, "penalized": penalized})


@owner_bp.route("/owner/vacation/set", methods=["POST"])
@owner_required
def owner_vacation_set():
    data      = request.get_json() or {}
    tenant_id = data.get("tenant_id")
    active    = data.get("active", False)
    until     = data.get("until")
    if not tenant_id:
        return jsonify({"ok": False}), 400
    db = get_db()
    if active:
        db.execute("UPDATE tenants SET on_vacation=0, vacation_until=NULL WHERE id=? AND house_id=?",
                   (tenant_id, session["house_id"]))
    else:
        db.execute("UPDATE tenants SET on_vacation=1, vacation_until=? WHERE id=? AND house_id=?",
                   (until, tenant_id, session["house_id"]))
    db.commit()
    db.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/rules/add", methods=["POST"])
@owner_required
def owner_rules_add():
    house_id = session["house_id"]
    body = (request.get_json() or {}).get("body", "").strip()
    if not body:
        return jsonify({"ok": False, "error": "Empty rule"}), 400
    db = get_db()
    pos = (db.execute("SELECT COUNT(*) FROM house_rules WHERE house_id=?", (house_id,)).fetchone()[0])
    db.execute("INSERT INTO house_rules (house_id, body, position) VALUES (?,?,?)", (house_id, body, pos))
    db.commit()
    row = db.execute("SELECT * FROM house_rules WHERE house_id=? ORDER BY id DESC LIMIT 1", (house_id,)).fetchone()
    send_push_to_house(db, house_id, "Regulile casei s-au schimbat", f"O regulă nouă a fost adăugată: {body}")
    db.close()
    return jsonify({"ok": True, "rule": {"id": row["id"], "body": row["body"]}})


@owner_bp.route("/owner/rules/delete", methods=["POST"])
@owner_required
def owner_rules_delete():
    house_id = session["house_id"]
    rule_id  = (request.get_json() or {}).get("id")
    if not rule_id:
        return jsonify({"ok": False}), 400
    db = get_db()
    db.execute("DELETE FROM house_rules WHERE id=? AND house_id=?", (rule_id, house_id))
    db.commit()
    send_push_to_house(db, house_id, "Regulile casei s-au schimbat", "O regulă a fost eliminată din regulament.")
    db.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/photos")
@owner_required
def owner_photos():
    house_id = session["house_id"]
    cutoff = (datetime.utcnow() - timedelta(days=7)).date().isoformat()
    conn = get_db()
    tenants = [dict(t) for t in conn.execute(
        "SELECT id, name FROM tenants WHERE house_id=?", (house_id,)
    ).fetchall()]
    for t in tenants:
        photos = conn.execute("""
            SELECT id, description, due_date, photo_path, locked_at
            FROM tasks
            WHERE tenant_id=? AND photo_path IS NOT NULL AND due_date >= ?
            ORDER BY locked_at DESC
        """, (t["id"], cutoff)).fetchall()
        t["photos"] = [dict(p) for p in photos]
    conn.close()
    return jsonify(tenants)

