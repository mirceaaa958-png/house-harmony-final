import os
import secrets
from datetime import datetime, timedelta, date

from flask import (Blueprint, render_template, request, redirect,
                   url_for, session, jsonify, abort, current_app)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

import config
from database import get_db
from extensions import (today_local, allowed_file, _safe_send, login_required,
                        owner_required, get_house_tenants, _generate_tasks_for_house,
                        _apply_penalties_all_houses, get_owned_house)
from scheduler.trash_rotation import get_trash_tenant, get_upcoming_trash
from scheduler.cleaning_rotation import get_cleaning_assignments, get_week_number, get_cleaning_deadline
from mailer_service.mailer import (send_bulk_complaint_email, send_rent_update_email,
    send_task_reminder_email, send_task_missed_email,
    send_weekly_summary_email, send_xp_penalty_email, send_welcome_email)
from mailer_service.invite_mailer import send_invite_email
from mailer_service.push_service import send_push_to_tenant, send_push_to_house
from gdpr.data_deletion import delete_tenant_data, delete_house_data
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



def _owner_house_ids(conn):
    """Toate casele acestui owner (nu doar cea din sesiune) — suporta oricate case per owner."""
    return [h["id"] for h in conn.execute(
        "SELECT id FROM houses WHERE owner_id=? ORDER BY created_at", (session["owner_id"],)
    ).fetchall()]


def _owner_attention_items(conn, house_ids):
    """Alerte reale, agregate pe toate casele: chirii restante, reclamatii deschise,
    sesizari de mentenanta deschise, contracte care expira curand. Nimic de exemplu."""
    items = []
    today = today_local()
    month_str = today.strftime("%Y-%m")
    soon = (today + timedelta(days=14)).isoformat()
    today_iso = today.isoformat()

    for hid in house_ids:
        h = conn.execute("SELECT name FROM houses WHERE id=?", (hid,)).fetchone()

        bconfig = conn.execute("SELECT rent_amount FROM bills_config WHERE house_id=?", (hid,)).fetchone()
        if bconfig and bconfig["rent_amount"]:
            n_tenants = conn.execute("SELECT COUNT(*) FROM tenants WHERE house_id=?", (hid,)).fetchone()[0]
            paid = conn.execute(
                "SELECT COUNT(*) FROM rent_payments WHERE house_id=? AND month=? AND status='paid'", (hid, month_str)
            ).fetchone()[0]
            late = n_tenants - paid
            if late > 0:
                items.append({"icon": "ti-cash", "priority": 0,
                    "title": f"{late} {'tenant is' if late == 1 else 'tenants are'} late on rent",
                    "sub": h["name"], "url": f"/owner/house/{hid}/rents"})

        open_c = conn.execute("SELECT COUNT(*) FROM complaints WHERE house_id=? AND status='open'", (hid,)).fetchone()[0]
        if open_c > 0:
            items.append({"icon": "ti-message-report", "priority": 1,
                "title": f"{open_c} open {'complaint' if open_c == 1 else 'complaints'}",
                "sub": h["name"], "url": f"/owner/house/{hid}/complaints"})

        open_m = conn.execute(
            "SELECT COUNT(*) FROM maintenance_tickets WHERE house_id=? AND status='open'", (hid,)
        ).fetchone()[0]
        if open_m > 0:
            items.append({"icon": "ti-tool", "priority": 2,
                "title": f"{open_m} open maintenance {'issue' if open_m == 1 else 'issues'}",
                "sub": h["name"], "url": "/owner/maintenance"})

        expiring = conn.execute(
            "SELECT COUNT(*) FROM contracts WHERE house_id=? AND end_date IS NOT NULL AND end_date>=? AND end_date<=?",
            (hid, today_iso, soon)
        ).fetchone()[0]
        if expiring > 0:
            items.append({"icon": "ti-file-text", "priority": 3,
                "title": f"{expiring} {'contract is' if expiring == 1 else 'contracts are'} expiring soon",
                "sub": h["name"], "url": f"/owner/house/{hid}/contracts"})

    items.sort(key=lambda i: i["priority"])
    return items[:6]


def _owner_ctx(active_page=None):
    """Context comun pentru toate paginile Owner Console (sidebar + identitate)."""
    conn = get_db()
    houses = _owner_house_cards(conn, _owner_house_ids(conn))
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
    """Acasa: portofoliul, panoul 'necesita atentia ta' (100% date reale) si progresul de configurare."""
    ctx = _owner_ctx("home")
    conn = get_db()
    house_ids = _owner_house_ids(conn)

    attention = _owner_attention_items(conn, house_ids)

    total_tenants = sum(h["tenants"] for h in ctx["houses"])
    avg_rate = round(sum(h["rate"] for h in ctx["houses"]) / len(ctx["houses"])) if ctx["houses"] else 0

    setup_flags = {}
    for hid in house_ids:
        rent_set = bool(conn.execute(
            "SELECT rent_amount FROM bills_config WHERE house_id=? AND rent_amount>0", (hid,)
        ).fetchone())
        tenants_n = conn.execute("SELECT COUNT(*) FROM tenants WHERE house_id=?", (hid,)).fetchone()[0]
        rules_n   = conn.execute("SELECT COUNT(*) FROM house_rules WHERE house_id=?", (hid,)).fetchone()[0]
        zones_n   = conn.execute("SELECT COUNT(*) FROM zones WHERE house_id=? AND is_active=1", (hid,)).fetchone()[0]
        setup_flags[hid] = not (rent_set and tenants_n > 0 and rules_n > 0 and zones_n > 0)

    conn.close()
    return render_template("owner_dashboard.html",
        attention=attention, total_tenants=total_tenants, avg_rate=avg_rate,
        setup_incomplete=setup_flags, **ctx)


@owner_bp.route("/owner/house/add", methods=["POST"])
@owner_required
def owner_house_add():
    """Owner-ul poate detine oricate case — fiecare cu propriul cod, chiriasi si setari."""
    from blueprints.auth import _generate_house_code
    data    = request.get_json() or {}
    name    = (data.get("name") or "").strip()
    address = (data.get("address") or "").strip() or None
    if not name:
        return jsonify({"ok": False, "error": "House name is required"}), 400

    conn = get_db()
    code = _generate_house_code(conn)
    conn.execute(
        "INSERT INTO houses (name, address, owner_id, code) VALUES (?, ?, ?, ?)",
        (name, address, session["owner_id"], code)
    )
    conn.commit()
    hid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.close()
    return jsonify({"ok": True, "house_id": hid})


@owner_bp.route("/owner/house/<int:hid>/rents")
@owner_required
def owner_rents(hid):
    conn, house, houses = _house_page_ctx(hid)
    today = today_local()
    year  = request.args.get("y", type=int) or today.year
    mnum  = request.args.get("m", type=int) or today.month
    month_str = f"{year:04d}-{mnum:02d}"
    MONTHS = ['Ianuarie','Februarie','Martie','Aprilie','Mai','Iunie','Iulie',
              'August','Septembrie','Octombrie','Noiembrie','Decembrie']

    bconfig = conn.execute("SELECT * FROM bills_config WHERE house_id=?", (hid,)).fetchone()
    rent_amount = bconfig["rent_amount"] if bconfig else 0

    tenants = [dict(t) for t in conn.execute(
        "SELECT * FROM tenants WHERE house_id=? ORDER BY name", (hid,)
    ).fetchall()]
    n = max(len(tenants), 1)
    per_person = round(rent_amount / n, 2) if rent_amount else 0

    payments = {p["tenant_id"]: dict(p) for p in conn.execute(
        "SELECT * FROM rent_payments WHERE house_id=? AND month=?", (hid, month_str)
    ).fetchall()}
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

    return render_template("owner_house_rents.html",
        houses=houses, owner_name=session.get("name", ""),
        active_house=hid, house=house,
        rows=rows, collected=collected, pending=pending, late_count=len(late_rows),
        rent_amount=rent_amount, per_person=per_person,
        month_label=f"{MONTHS[mnum-1]} {year}", month_str=month_str,
        prev_m=prev_m, prev_y=prev_y, next_m=next_m, next_y=next_y,
    )


@owner_bp.route("/owner/house/<int:hid>/rents/mark", methods=["POST"])
@owner_required
def owner_rents_mark(hid):
    conn = get_db()
    _require_owned_house(conn, hid)
    data      = request.get_json() or {}
    tenant_id = data.get("tenant_id")
    month     = data.get("month")
    amount    = float(data.get("amount", 0))
    paid      = bool(data.get("paid"))
    if not tenant_id or not month:
        conn.close()
        return jsonify({"ok": False}), 400

    status  = "paid" if paid else "unpaid"
    paid_at = datetime.utcnow() if paid else None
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
        """, (hid, tenant_id, month, amount, status, paid_at))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/house/<int:hid>/rents/remind", methods=["POST"])
@owner_required
def owner_rents_remind(hid):
    conn = get_db()
    _require_owned_house(conn, hid)
    month = (request.get_json() or {}).get("month")
    tenants  = conn.execute("SELECT id, name FROM tenants WHERE house_id=?", (hid,)).fetchall()
    paid_ids = {p["tenant_id"] for p in conn.execute(
        "SELECT tenant_id FROM rent_payments WHERE house_id=? AND month=? AND status='paid'",
        (hid, month)
    ).fetchall()}
    sent = 0
    for t in tenants:
        if t["id"] not in paid_ids:
            send_push_to_tenant(conn, t["id"], "Reminder chirie 🏠",
                                 "Chiria ta e restantă. Te rugăm să o achiți cât mai curând.", url="/bills")
            sent += 1
    conn.close()
    return jsonify({"ok": True, "sent": sent})


@owner_bp.route("/owner/maintenance")
@owner_required
def owner_maintenance():
    """Vedere informativa: sesizarile tehnice raportate de chiriasi (functia 'mentenanta' e a lor,
    aici owner-ul doar vede si actualizeaza statusul/costul — nu creeaza sesizari."""
    conn = get_db()
    house_ids = _owner_house_ids(conn)
    if not house_ids:
        conn.close()
        return render_template("owner_maintenance.html", tickets=[], counts={"open": 0, "in_progress": 0, "resolved": 0}, **_owner_ctx("maintenance"))

    placeholders = ",".join("?" * len(house_ids))
    rows = [dict(r) for r in conn.execute(f"""
        SELECT m.*, h.name AS house_name, t.name AS reporter
        FROM maintenance_tickets m
        JOIN houses h ON h.id = m.house_id
        LEFT JOIN tenants t ON t.id = m.tenant_id
        WHERE m.house_id IN ({placeholders})
        ORDER BY CASE m.status WHEN 'open' THEN 0 WHEN 'in_progress' THEN 1 ELSE 2 END, m.created_at DESC
    """, house_ids).fetchall()]

    counts = {"open": 0, "in_progress": 0, "resolved": 0}
    total_cost = 0
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
        total_cost += r["cost"] or 0
    conn.close()
    return render_template("owner_maintenance.html", tickets=rows, counts=counts, total_cost=total_cost, **_owner_ctx("maintenance"))


@owner_bp.route("/owner/maintenance/<int:ticket_id>/status", methods=["POST"])
@owner_required
def owner_maintenance_status(ticket_id):
    conn = get_db()
    house_ids = _owner_house_ids(conn)
    ticket = conn.execute("SELECT * FROM maintenance_tickets WHERE id=?", (ticket_id,)).fetchone()
    if not ticket or ticket["house_id"] not in house_ids:
        conn.close()
        return jsonify({"ok": False, "error": "Forbidden"}), 403
    status = (request.get_json() or {}).get("status")
    if status not in ("open", "in_progress", "resolved"):
        conn.close()
        return jsonify({"ok": False, "error": "Invalid status"}), 400
    resolved_at = datetime.utcnow() if status == "resolved" else None
    conn.execute("UPDATE maintenance_tickets SET status=?, resolved_at=? WHERE id=?",
                 (status, resolved_at, ticket_id))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/maintenance/<int:ticket_id>/cost", methods=["POST"])
@owner_required
def owner_maintenance_cost(ticket_id):
    conn = get_db()
    house_ids = _owner_house_ids(conn)
    ticket = conn.execute("SELECT * FROM maintenance_tickets WHERE id=?", (ticket_id,)).fetchone()
    if not ticket or ticket["house_id"] not in house_ids:
        conn.close()
        return jsonify({"ok": False, "error": "Forbidden"}), 403
    cost = float((request.get_json() or {}).get("cost", 0) or 0)
    conn.execute("UPDATE maintenance_tickets SET cost=? WHERE id=?", (cost, ticket_id))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


def _owner_finance_data(conn, house_ids, month_str):
    """Venituri/cheltuieli reale per casa pentru o luna data. Refolosit de pagina Financiar si de exportul CSV."""
    per_house = []
    total_income = total_expense = 0.0
    for hid in house_ids:
        h = conn.execute("SELECT * FROM houses WHERE id=?", (hid,)).fetchone()
        income = conn.execute(
            "SELECT COALESCE(SUM(amount),0) FROM rent_payments WHERE house_id=? AND month=? AND status='paid'",
            (hid, month_str)
        ).fetchone()[0]
        utils_cost = conn.execute(
            "SELECT COALESCE(SUM(amount),0) FROM utilities WHERE house_id=? AND month=?", (hid, month_str)
        ).fetchone()[0]
        maint_cost = conn.execute("""
            SELECT COALESCE(SUM(cost),0) FROM maintenance_tickets
            WHERE house_id=? AND strftime('%Y-%m', created_at)=?
        """, (hid, month_str)).fetchone()[0]
        expense = utils_cost + maint_cost
        total_income  += income
        total_expense += expense
        per_house.append({
            "name": h["name"], "income": round(income, 2), "expense": round(expense, 2),
            "utils_cost": round(utils_cost, 2), "maint_cost": round(maint_cost, 2),
            "profit": round(income - expense, 2),
        })
    return per_house, round(total_income, 2), round(total_expense, 2)


@owner_bp.route("/owner/finance")
@owner_required
def owner_finance():
    """Financiar — calculat automat din chirii + utilitati + mentenanta reale, per casa."""
    conn = get_db()
    today = today_local()
    year  = request.args.get("y", type=int) or today.year
    mnum  = request.args.get("m", type=int) or today.month
    month_str = f"{year:04d}-{mnum:02d}"
    MONTHS = ['Ianuarie','Februarie','Martie','Aprilie','Mai','Iunie','Iulie',
              'August','Septembrie','Octombrie','Noiembrie','Decembrie']

    house_ids = _owner_house_ids(conn)
    per_house, total_income, total_expense = _owner_finance_data(conn, house_ids, month_str)
    conn.close()

    prev_m, prev_y = (12, year - 1) if mnum == 1  else (mnum - 1, year)
    next_m, next_y = (1,  year + 1) if mnum == 12 else (mnum + 1, year)

    return render_template("owner_finance.html",
        per_house=per_house, total_income=total_income, total_expense=total_expense,
        total_profit=round(total_income - total_expense, 2),
        month_label=f"{MONTHS[mnum-1]} {year}", year=year, mnum=mnum, prev_m=prev_m, prev_y=prev_y, next_m=next_m, next_y=next_y,
        **_owner_ctx("finance"))


@owner_bp.route("/owner/finance/export.csv")
@owner_required
def owner_finance_export():
    import csv, io
    conn = get_db()
    today = today_local()
    year  = request.args.get("y", type=int) or today.year
    mnum  = request.args.get("m", type=int) or today.month
    month_str = f"{year:04d}-{mnum:02d}"

    house_ids = _owner_house_ids(conn)
    per_house, total_income, total_expense = _owner_finance_data(conn, house_ids, month_str)
    conn.close()

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["House", "Income (EUR)", "Utilities (EUR)", "Maintenance (EUR)", "Total expenses (EUR)", "Net profit (EUR)"])
    for h in per_house:
        writer.writerow([h["name"], h["income"], h["utils_cost"], h["maint_cost"], h["expense"], h["profit"]])
    writer.writerow([])
    writer.writerow(["TOTAL", total_income, "", "", total_expense, round(total_income - total_expense, 2)])

    resp = current_app.response_class(buf.getvalue(), mimetype="text/csv")
    resp.headers["Content-Disposition"] = f"attachment; filename=financiar_{month_str}.csv"
    return resp


@owner_bp.route("/owner/reports")
@owner_required
def owner_reports():
    """Rapoarte — KPI reale agregate pe toate casele owner-ului."""
    conn = get_db()
    house_ids = _owner_house_ids(conn)
    houses_cards = _owner_house_cards(conn, house_ids)

    avg_rate = round(sum(h["rate"] for h in houses_cards) / len(houses_cards)) if houses_cards else 0
    open_complaints = sum(h["complaints"] for h in houses_cards)

    today = today_local()
    month_str = today.strftime("%Y-%m")
    maint_cost_month = 0.0
    rent_paid = rent_total = 0
    for hid in house_ids:
        maint_cost_month += conn.execute("""
            SELECT COALESCE(SUM(cost),0) FROM maintenance_tickets
            WHERE house_id=? AND strftime('%Y-%m', created_at)=?
        """, (hid, month_str)).fetchone()[0]
        n_tenants = conn.execute("SELECT COUNT(*) FROM tenants WHERE house_id=?", (hid,)).fetchone()[0]
        bconfig = conn.execute("SELECT rent_amount FROM bills_config WHERE house_id=?", (hid,)).fetchone()
        if bconfig and bconfig["rent_amount"]:
            paid = conn.execute(
                "SELECT COUNT(*) FROM rent_payments WHERE house_id=? AND month=? AND status='paid'", (hid, month_str)
            ).fetchone()[0]
            rent_paid  += paid
            rent_total += n_tenants

    rent_rate = round(rent_paid / rent_total * 100) if rent_total else 0

    # rata de completare pe ultimele 4 saptamani, agregat pe toate casele
    weekly = []
    for i in range(3, -1, -1):
        w_end   = today - timedelta(days=today.weekday() + 7 * i)
        w_start = w_end - timedelta(days=6)
        if not house_ids:
            weekly.append((f"S{w_start.isocalendar()[1]}", 0))
            continue
        placeholders = ",".join("?" * len(house_ids))
        done  = conn.execute(f"""
            SELECT COUNT(*) FROM tasks WHERE house_id IN ({placeholders}) AND is_locked=1
            AND due_date BETWEEN ? AND ?
        """, (*house_ids, w_start.isoformat(), w_end.isoformat())).fetchone()[0]
        total = conn.execute(f"""
            SELECT COUNT(*) FROM tasks WHERE house_id IN ({placeholders})
            AND due_date BETWEEN ? AND ?
        """, (*house_ids, w_start.isoformat(), w_end.isoformat())).fetchone()[0]
        weekly.append((f"S{w_start.isocalendar()[1]}", round(done / total * 100) if total else 0))

    top_tenant = bottom_tenant = None
    if house_ids:
        placeholders = ",".join("?" * len(house_ids))
        top_tenant = conn.execute(f"""
            SELECT name, xp FROM tenants WHERE house_id IN ({placeholders}) ORDER BY xp DESC LIMIT 1
        """, house_ids).fetchone()
        bottom_tenant = conn.execute(f"""
            SELECT name, xp FROM tenants WHERE house_id IN ({placeholders}) ORDER BY xp ASC LIMIT 1
        """, house_ids).fetchone()

    conn.close()
    return render_template("owner_reports.html",
        avg_rate=avg_rate, open_complaints=open_complaints, rent_rate=rent_rate,
        maint_cost_month=round(maint_cost_month, 2), weekly=weekly,
        top_tenant=dict(top_tenant) if top_tenant else None,
        bottom_tenant=dict(bottom_tenant) if bottom_tenant and (not top_tenant or bottom_tenant["name"] != top_tenant["name"]) else None,
        **_owner_ctx("reports"))


@owner_bp.route("/owner/settings")
@owner_required
def owner_settings():
    conn = get_db()
    owner = conn.execute("SELECT * FROM owners WHERE id=?", (session["owner_id"],)).fetchone()
    conn.close()
    return render_template("owner_settings.html", owner=dict(owner), **_owner_ctx("settings"))


@owner_bp.route("/owner/settings/notify", methods=["POST"])
@owner_required
def owner_settings_notify():
    data = request.get_json() or {}
    key  = data.get("key")
    if key not in ("notify_complaint", "notify_rent", "notify_maintenance"):
        return jsonify({"ok": False, "error": "Invalid key"}), 400
    conn = get_db()
    conn.execute(f"UPDATE owners SET {key}=? WHERE id=?", (1 if data.get("value") else 0, session["owner_id"]))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/settings/password", methods=["POST"])
@owner_required
def owner_settings_password():
    data     = request.get_json() or {}
    current  = data.get("current", "")
    new_pass = data.get("new_password", "")
    if len(new_pass) < 8:
        return jsonify({"ok": False, "error": "New password must be at least 8 characters"}), 400
    conn = get_db()
    owner = conn.execute("SELECT * FROM owners WHERE id=?", (session["owner_id"],)).fetchone()
    if not owner or not check_password_hash(owner["password_hash"], current):
        conn.close()
        return jsonify({"ok": False, "error": "Current password is incorrect"}), 400
    conn.execute("UPDATE owners SET password_hash=? WHERE id=?",
                 (generate_password_hash(new_pass), session["owner_id"]))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/announcements")
@owner_required
def owner_announcements():
    return render_template("owner_announcements.html", **_owner_ctx("announcements"))


@owner_bp.route("/owner/announcements/send", methods=["POST"])
@owner_required
def owner_announcements_send():
    data    = request.get_json() or {}
    hid     = data.get("house_id")
    title   = (data.get("title") or "").strip()
    message = (data.get("message") or "").strip()
    if not title or not message:
        return jsonify({"ok": False, "error": "Title and message are required"}), 400
    conn = get_db()
    house = get_owned_house(conn, hid, session["owner_id"])
    if not house:
        conn.close()
        return jsonify({"ok": False, "error": "Forbidden"}), 403
    n_tenants = conn.execute("SELECT COUNT(*) FROM tenants WHERE house_id=?", (hid,)).fetchone()[0]
    send_push_to_house(conn, hid, title, message)
    conn.close()
    return jsonify({"ok": True, "sent": n_tenants})



def _house_page_ctx(hid):
    """Common validation + header data shared by the hub and every house sub-page.
    Ownership is verified against the DB (owner_id), never against session["house_id"] —
    an owner can have several houses, so the session can't be trusted to name "the" house."""
    conn = get_db()
    house = get_owned_house(conn, hid, session["owner_id"])
    if not house:
        conn.close()
        abort(403)
    house = dict(house)

    if not house["code"]:
        from blueprints.auth import _generate_house_code
        code = _generate_house_code(conn)
        conn.execute("UPDATE houses SET code=? WHERE id=?", (code, hid))
        conn.commit()
        house["code"] = code

    houses = _owner_house_cards(conn, _owner_house_ids(conn))
    return conn, house, houses


@owner_bp.route("/owner/house/<int:hid>")
@owner_required
def owner_house(hid):
    """Hub: real-time house status (not just links the sidebar already has)."""
    conn, house, houses = _house_page_ctx(hid)

    tenants_n = conn.execute("SELECT COUNT(*) FROM tenants WHERE house_id=?", (hid,)).fetchone()[0]
    complaints_n = conn.execute("SELECT COUNT(*) FROM complaints WHERE house_id=? AND status='open'", (hid,)).fetchone()[0]
    done_all  = conn.execute("SELECT COUNT(*) FROM tasks WHERE house_id=? AND is_locked=1", (hid,)).fetchone()[0]
    total_all = conn.execute("SELECT COUNT(*) FROM tasks WHERE house_id=?", (hid,)).fetchone()[0]
    ov = {
        "done": done_all,
        "pending": total_all - done_all,
        "complaints": complaints_n,
        "tenants": tenants_n,
        "rate": round(done_all / total_all * 100) if total_all else 0,
    }

    tenants = get_house_tenants(hid)
    today = today_local()
    trash_today = get_trash_tenant(tenants, today) if tenants else None

    zones = [dict(z) for z in conn.execute(
        "SELECT id, name, position FROM zones WHERE house_id=? AND is_active=1 ORDER BY position ASC", (hid,)
    ).fetchall()]
    cleaning_this_week = get_cleaning_assignments(tenants, today, zones) if tenants else []

    activity_rows = conn.execute("""
        SELECT tk.type, tk.is_locked, tk.locked_at, tk.due_date, tn.name AS tenant_name
        FROM tasks tk
        JOIN tenants tn ON tk.tenant_id = tn.id
        WHERE tk.house_id=? AND tk.xp_applied=1
        ORDER BY COALESCE(tk.locked_at, tk.due_date) DESC
        LIMIT 8
    """, (hid,)).fetchall()
    activity = []
    for r in activity_rows:
        if r["is_locked"]:
            action, xp_str, icon = f"completed {r['type']}", "+10 XP", "ti-circle-check"
        else:
            action, xp_str, icon = f"missed {r['type']} deadline", "-20 XP", "ti-x"
        activity.append({
            "initials": _initials(r["tenant_name"]), "name": r["tenant_name"],
            "action": action, "xp": xp_str, "icon": icon,
            "positive": bool(r["is_locked"]), "time": r["locked_at"] or r["due_date"],
        })

    conn.close()
    return render_template("owner_house.html",
        houses=houses, owner_name=session.get("name", ""),
        active_house=hid, house=house, ov=ov,
        trash_today=trash_today, cleaning_this_week=cleaning_this_week, activity=activity)


@owner_bp.route("/owner/house/<int:hid>/tenants")
@owner_required
def owner_house_tenants(hid):
    conn, house, houses = _house_page_ctx(hid)
    tenants = []
    for t in conn.execute("SELECT * FROM tenants WHERE house_id=? ORDER BY xp DESC", (hid,)).fetchall():
        d = dict(t); d["initials"] = _initials(d["name"]); tenants.append(d)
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


@owner_bp.route("/owner/house/<int:hid>/rooms")
@owner_required
def owner_house_rooms(hid):
    conn, house, houses = _house_page_ctx(hid)
    rooms = [dict(r) for r in conn.execute(
        "SELECT * FROM rooms WHERE house_id=? ORDER BY name", (hid,)
    ).fetchall()]
    tenants = [dict(t) for t in conn.execute(
        "SELECT id, name, room_id FROM tenants WHERE house_id=? ORDER BY name", (hid,)
    ).fetchall()]
    for r in rooms:
        r["occupants"] = [t for t in tenants if t["room_id"] == r["id"]]
    unassigned = [t for t in tenants if not t["room_id"]]
    conn.close()
    return render_template("owner_house_rooms.html",
        houses=houses, owner_name=session.get("name", ""),
        active_house=hid, house=house, rooms=rooms, unassigned=unassigned)


@owner_bp.route("/owner/house/<int:hid>/rooms/add", methods=["POST"])
@owner_required
def owner_rooms_add(hid):
    conn = get_db()
    _require_owned_house(conn, hid)
    data = request.get_json() or {}
    name = (data.get("name") or "").strip()
    capacity = int(data.get("capacity") or 1)
    if not name or capacity not in (1, 2):
        conn.close()
        return jsonify({"ok": False, "error": "Invalid data"}), 400
    conn.execute("INSERT INTO rooms (house_id, name, capacity) VALUES (?,?,?)", (hid, name, capacity))
    conn.commit()
    room_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.close()
    return jsonify({"ok": True, "room": {"id": room_id, "name": name, "capacity": capacity}})


@owner_bp.route("/owner/house/<int:hid>/rooms/delete", methods=["POST"])
@owner_required
def owner_rooms_delete(hid):
    conn = get_db()
    _require_owned_house(conn, hid)
    room_id = (request.get_json() or {}).get("room_id")
    conn.execute("UPDATE tenants SET room_id=NULL WHERE room_id=? AND house_id=?", (room_id, hid))
    conn.execute("DELETE FROM rooms WHERE id=? AND house_id=?", (room_id, hid))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/house/<int:hid>/rooms/assign", methods=["POST"])
@owner_required
def owner_rooms_assign(hid):
    conn = get_db()
    _require_owned_house(conn, hid)
    data      = request.get_json() or {}
    tenant_id = data.get("tenant_id")
    room_id   = data.get("room_id")  # None = unassign

    tenant = conn.execute("SELECT * FROM tenants WHERE id=? AND house_id=?", (tenant_id, hid)).fetchone()
    if not tenant:
        conn.close()
        return jsonify({"ok": False, "error": "Tenant not found"}), 400

    if room_id:
        room = conn.execute("SELECT * FROM rooms WHERE id=? AND house_id=?", (room_id, hid)).fetchone()
        if not room:
            conn.close()
            return jsonify({"ok": False, "error": "Room not found"}), 400
        occ = conn.execute("SELECT COUNT(*) FROM tenants WHERE room_id=?", (room_id,)).fetchone()[0]
        if occ >= room["capacity"]:
            conn.close()
            return jsonify({"ok": False, "error": "Room is already fully occupied"}), 400

    conn.execute("UPDATE tenants SET room_id=? WHERE id=?", (room_id, tenant_id))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/house/<int:hid>/contracts")
@owner_required
def owner_house_contracts(hid):
    conn, house, houses = _house_page_ctx(hid)
    today = today_local().isoformat()
    soon  = (today_local() + timedelta(days=30)).isoformat()
    rows = [dict(c) for c in conn.execute("""
        SELECT c.*, t.name AS tenant_name FROM contracts c
        JOIN tenants t ON t.id = c.tenant_id
        WHERE c.house_id=? ORDER BY c.end_date IS NULL, c.end_date ASC
    """, (hid,)).fetchall()]
    for c in rows:
        c["initials"] = _initials(c["tenant_name"])
        if not c["end_date"]:
            c["status"] = "active"
        elif c["end_date"] < today:
            c["status"] = "expired"
        elif c["end_date"] <= soon:
            c["status"] = "expiring"
        else:
            c["status"] = "active"
    tenants = [dict(t) for t in conn.execute("SELECT id, name FROM tenants WHERE house_id=? ORDER BY name", (hid,)).fetchall()]
    conn.close()
    return render_template("owner_house_contracts.html",
        houses=houses, owner_name=session.get("name", ""),
        active_house=hid, house=house, contracts=rows, tenants=tenants)


_CONTRACT_FILE_EXTENSIONS = {"pdf", "png", "jpg", "jpeg", "webp"}

def _save_contract_file(file_storage):
    """Saves an uploaded contract document under static/contract_files/, returns its relative path or None."""
    if not file_storage or not file_storage.filename:
        return None
    ext = file_storage.filename.rsplit(".", 1)[-1].lower() if "." in file_storage.filename else ""
    if ext not in _CONTRACT_FILE_EXTENSIONS:
        return None
    upload_dir = os.path.join(current_app.root_path, "static", "contract_files")
    os.makedirs(upload_dir, exist_ok=True)
    filename = secrets.token_hex(16) + "." + ext
    file_storage.save(os.path.join(upload_dir, filename))
    return f"contract_files/{filename}"


@owner_bp.route("/owner/house/<int:hid>/contracts/add", methods=["POST"])
@owner_required
def owner_contracts_add(hid):
    conn = get_db()
    _require_owned_house(conn, hid)
    tenant_id = request.form.get("tenant_id", type=int)
    start_date = request.form.get("start_date")
    tenant = conn.execute("SELECT id FROM tenants WHERE id=? AND house_id=?", (tenant_id, hid)).fetchone()
    if not tenant or not start_date:
        conn.close()
        return jsonify({"ok": False, "error": "Invalid data"}), 400
    file_path = _save_contract_file(request.files.get("file"))
    conn.execute("""
        INSERT INTO contracts (house_id, tenant_id, start_date, end_date, rent_amount, notes, file_path)
        VALUES (?,?,?,?,?,?,?)
    """, (hid, tenant_id, start_date, request.form.get("end_date") or None,
          float(request.form.get("rent_amount") or 0), (request.form.get("notes") or "").strip() or None, file_path))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/house/<int:hid>/contracts/update", methods=["POST"])
@owner_required
def owner_contracts_update(hid):
    conn = get_db()
    _require_owned_house(conn, hid)
    cid = request.form.get("id", type=int)
    new_file_path = _save_contract_file(request.files.get("file"))
    if new_file_path:
        conn.execute("""
            UPDATE contracts SET start_date=?, end_date=?, rent_amount=?, notes=?, file_path=?
            WHERE id=? AND house_id=?
        """, (request.form.get("start_date"), request.form.get("end_date") or None,
              float(request.form.get("rent_amount") or 0), (request.form.get("notes") or "").strip() or None,
              new_file_path, cid, hid))
    else:
        conn.execute("""
            UPDATE contracts SET start_date=?, end_date=?, rent_amount=?, notes=?
            WHERE id=? AND house_id=?
        """, (request.form.get("start_date"), request.form.get("end_date") or None,
              float(request.form.get("rent_amount") or 0), (request.form.get("notes") or "").strip() or None,
              cid, hid))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/house/<int:hid>/contracts/delete", methods=["POST"])
@owner_required
def owner_contracts_delete(hid):
    conn = get_db()
    _require_owned_house(conn, hid)
    cid = (request.get_json() or {}).get("id")
    row = conn.execute("SELECT file_path FROM contracts WHERE id=? AND house_id=?", (cid, hid)).fetchone()
    if row and row["file_path"]:
        full = os.path.join(current_app.root_path, "static", row["file_path"])
        if os.path.exists(full):
            os.remove(full)
    conn.execute("DELETE FROM contracts WHERE id=? AND house_id=?", (cid, hid))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/house/<int:hid>/settings")
@owner_required
def owner_house_settings(hid):
    conn, house, houses = _house_page_ctx(hid)
    conn.close()
    return render_template("owner_house_settings.html",
        houses=houses, owner_name=session.get("name", ""),
        active_house=hid, house=house)


@owner_bp.route("/owner/house/<int:hid>/delete", methods=["POST"])
@owner_required
def owner_house_delete(hid):
    conn = get_db()
    house = get_owned_house(conn, hid, session["owner_id"])
    if not house:
        conn.close()
        return jsonify({"ok": False, "error": "Forbidden"}), 403
    conn.close()

    ok = delete_house_data(hid)
    if not ok:
        return jsonify({"ok": False, "error": "Deletion failed"}), 500

    conn = get_db()
    remaining = _owner_house_ids(conn)
    conn.close()
    next_url = url_for("owner.owner_house", hid=remaining[0]) if remaining else url_for("owner.owner_console")
    return jsonify({"ok": True, "redirect": next_url})


# ── ACȚIUNI DE ADMINISTRARE (mutate din fostul dashboard /admin) ──────
# Toate sunt scopate explicit pe <hid> din URL si verificate contra owner_id din DB —
# niciodata pe baza session["house_id"], care nu poate identifica "casa" unui owner cu mai multe case.

def _require_owned_house(conn, hid):
    """Returns the house row or aborts 403 if this owner doesn't own it."""
    house = get_owned_house(conn, hid, session["owner_id"])
    if not house:
        conn.close()
        abort(403)
    return house


@owner_bp.route("/owner/house/<int:hid>/invite", methods=["POST"])
@owner_required
def owner_invite(hid):
    conn = get_db()
    house = _require_owned_house(conn, hid)
    name  = request.form.get("name", "").strip()
    email = request.form.get("email", "").strip().lower()

    token      = secrets.token_urlsafe(32)
    expires_at = datetime.utcnow() + timedelta(hours=72)

    conn.execute("""
        INSERT INTO invites (house_id, email, name, token, expires_at)
        VALUES (?, ?, ?, ?, ?)
    """, (hid, email, name, token, expires_at))
    conn.commit()
    conn.close()

    _safe_send(send_invite_email, email, name, house["name"], token,
               request.host_url.rstrip("/"))

    return jsonify({"ok": True, "token": token})


@owner_bp.route("/owner/house/<int:hid>/complaint/validate", methods=["POST"])
@owner_required
def owner_complaint_validate(hid):
    conn = get_db()
    _require_owned_house(conn, hid)
    data         = request.get_json()
    complaint_id = data.get("complaint_id")
    target_id    = data.get("target_tenant_id")

    conn.execute("UPDATE complaints SET status='resolved', xp_target_id=? WHERE id=? AND house_id=?",
                 (target_id, complaint_id, hid))
    if target_id:
        conn.execute("UPDATE tenants SET xp = xp - 5 WHERE id=? AND house_id=?", (target_id, hid))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/house/<int:hid>/complaint/dismiss", methods=["POST"])
@owner_required
def owner_complaint_dismiss(hid):
    conn = get_db()
    _require_owned_house(conn, hid)
    complaint_id = request.get_json().get("complaint_id")
    conn.execute("UPDATE complaints SET status='resolved' WHERE id=? AND house_id=?", (complaint_id, hid))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/house/<int:hid>/tenant/<int:tenant_id>/remove", methods=["POST"])
@owner_required
def owner_remove_tenant(hid, tenant_id):
    conn = get_db()
    _require_owned_house(conn, hid)
    tenant = conn.execute(
        "SELECT * FROM tenants WHERE id=? AND house_id=?", (tenant_id, hid)
    ).fetchone()
    conn.close()
    if not tenant:
        return jsonify({"ok": False, "error": "Cannot remove"}), 400
    delete_tenant_data(tenant_id)
    return jsonify({"ok": True})


@owner_bp.route("/owner/house/<int:hid>/update", methods=["POST"])
@owner_required
def owner_house_update(hid):
    conn = get_db()
    _require_owned_house(conn, hid)
    conn.execute("""
        UPDATE houses SET cleaning_day=?, trash_freq=?, photo_required=?, split_type=?
        WHERE id=?
    """, (
        int(request.form.get("cleaning_day", 6)),
        request.form.get("trash_freq", "daily"),
        1 if request.form.get("photo_required") == "yes" else 0,
        request.form.get("split_type", "zones"),
        hid
    ))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/house/<int:hid>/code/regenerate", methods=["POST"])
@owner_required
def owner_house_code_regenerate(hid):
    from blueprints.auth import _generate_house_code
    conn = get_db()
    _require_owned_house(conn, hid)
    code = _generate_house_code(conn)
    conn.execute("UPDATE houses SET code=? WHERE id=?", (code, hid))
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "code": code})


@owner_bp.route("/owner/house/<int:hid>/zones/add", methods=["POST"])
@owner_required
def owner_zones_add(hid):
    conn = get_db()
    _require_owned_house(conn, hid)
    data = request.get_json() or {}
    name = (data.get("name") or "").strip()
    if not name:
        conn.close()
        return jsonify({"ok": False, "error": "Name required"}), 400
    max_pos = conn.execute(
        "SELECT COALESCE(MAX(position),0) FROM zones WHERE house_id=? AND is_active=1", (hid,)
    ).fetchone()[0]
    conn.execute("INSERT INTO zones (house_id, name, position) VALUES (?,?,?)", (hid, name, max_pos + 1))
    conn.commit()
    zone_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.close()
    return jsonify({"ok": True, "zone": {"id": zone_id, "name": name, "position": max_pos + 1}})


@owner_bp.route("/owner/house/<int:hid>/zones/delete", methods=["POST"])
@owner_required
def owner_zones_delete(hid):
    conn = get_db()
    _require_owned_house(conn, hid)
    zone_id = (request.get_json() or {}).get("id")
    conn.execute("UPDATE zones SET is_active=0 WHERE id=? AND house_id=?", (zone_id, hid))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/house/<int:hid>/zones/reorder", methods=["POST"])
@owner_required
def owner_zones_reorder(hid):
    conn = get_db()
    _require_owned_house(conn, hid)
    ordered_ids = (request.get_json() or {}).get("ids", [])
    for i, zone_id in enumerate(ordered_ids):
        conn.execute("UPDATE zones SET position=? WHERE id=? AND house_id=?", (i, zone_id, hid))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/house/<int:hid>/apply-penalties", methods=["POST"])
@owner_required
def owner_apply_penalties(hid):
    """Manual trigger from the Owner Console — same logic as the nightly job but scoped to this house."""
    conn = get_db()
    _require_owned_house(conn, hid)
    yesterday = (today_local() - timedelta(days=1)).isoformat()
    late_tasks = conn.execute("""
        SELECT * FROM tasks
        WHERE house_id=? AND is_locked=0 AND xp_applied=0 AND due_date<=?
    """, (hid, yesterday)).fetchall()

    penalized = 0
    for task in late_tasks:
        conn.execute("UPDATE tenants SET xp = xp - 20 WHERE id=?", (task["tenant_id"],))
        conn.execute("UPDATE tasks SET xp_applied=1 WHERE id=?", (task["id"],))
        penalized += 1

    conn.commit()
    conn.close()
    return jsonify({"ok": True, "penalized": penalized})


@owner_bp.route("/owner/house/<int:hid>/vacation/set", methods=["POST"])
@owner_required
def owner_vacation_set(hid):
    conn = get_db()
    _require_owned_house(conn, hid)
    data      = request.get_json() or {}
    tenant_id = data.get("tenant_id")
    active    = data.get("active", False)
    until     = data.get("until")
    if not tenant_id:
        conn.close()
        return jsonify({"ok": False}), 400
    if active:
        conn.execute("UPDATE tenants SET on_vacation=0, vacation_until=NULL WHERE id=? AND house_id=?",
                   (tenant_id, hid))
    else:
        conn.execute("UPDATE tenants SET on_vacation=1, vacation_until=? WHERE id=? AND house_id=?",
                   (until, tenant_id, hid))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/house/<int:hid>/rules/add", methods=["POST"])
@owner_required
def owner_rules_add(hid):
    conn = get_db()
    _require_owned_house(conn, hid)
    body = (request.get_json() or {}).get("body", "").strip()
    if not body:
        conn.close()
        return jsonify({"ok": False, "error": "Empty rule"}), 400
    pos = (conn.execute("SELECT COUNT(*) FROM house_rules WHERE house_id=?", (hid,)).fetchone()[0])
    conn.execute("INSERT INTO house_rules (house_id, body, position) VALUES (?,?,?)", (hid, body, pos))
    conn.commit()
    row = conn.execute("SELECT * FROM house_rules WHERE house_id=? ORDER BY id DESC LIMIT 1", (hid,)).fetchone()
    send_push_to_house(conn, hid, "Regulile casei s-au schimbat", f"O regulă nouă a fost adăugată: {body}")
    conn.close()
    return jsonify({"ok": True, "rule": {"id": row["id"], "body": row["body"]}})


@owner_bp.route("/owner/house/<int:hid>/rules/delete", methods=["POST"])
@owner_required
def owner_rules_delete(hid):
    conn = get_db()
    _require_owned_house(conn, hid)
    rule_id = (request.get_json() or {}).get("id")
    if not rule_id:
        conn.close()
        return jsonify({"ok": False}), 400
    conn.execute("DELETE FROM house_rules WHERE id=? AND house_id=?", (rule_id, hid))
    conn.commit()
    send_push_to_house(conn, hid, "Regulile casei s-au schimbat", "O regulă a fost eliminată din regulament.")
    conn.close()
    return jsonify({"ok": True})


@owner_bp.route("/owner/house/<int:hid>/photos.json")
@owner_required
def owner_photos(hid):
    conn = get_db()
    _require_owned_house(conn, hid)
    cutoff = (datetime.utcnow() - timedelta(days=7)).date().isoformat()
    tenants = [dict(t) for t in conn.execute(
        "SELECT id, name FROM tenants WHERE house_id=?", (hid,)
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

