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
                        _apply_penalties_all_houses, get_owned_house, get_tenant_rent)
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

bills_bp = Blueprint("bills", __name__)


@bills_bp.route("/bills")
@login_required
def bills():
    house_id  = session["house_id"]
    today     = today_local()
    month     = today.strftime("%Y-%m")
    month_display = today.strftime("%B %Y")

    conn    = get_db()
    config_ = conn.execute("SELECT * FROM bills_config WHERE house_id=?", (house_id,)).fetchone()
    tenants = get_house_tenants(house_id)
    n       = max(len(tenants), 1)

    utils = [dict(u) for u in conn.execute(
        "SELECT * FROM utilities WHERE house_id=? AND month=? ORDER BY name", (house_id, month)
    ).fetchall()]

    expenses = [dict(e) for e in conn.execute("""
        SELECT ce.*, tn.name AS tenant_name
        FROM common_expenses ce
        LEFT JOIN tenants tn ON ce.tenant_id = tn.id
        WHERE ce.house_id=? AND ce.month=?
        ORDER BY ce.created_at DESC
    """, (house_id, month)).fetchall()]

    conn.close()

    rent_amount   = config_["rent_amount"]   if config_ else 0
    rent_due_date = config_["rent_due_date"] if config_ else None
    common_budget = config_["common_budget"] if config_ else 0
    rent_per      = round(rent_amount / n, 2) if rent_amount else 0
    total_utils   = round(sum(u["amount"] for u in utils), 2)
    utils_per     = round(total_utils / n, 2) if total_utils else 0
    total_spent   = round(sum(e["amount"] for e in expenses), 2)

    return render_template("bills.html",
        month=month, month_display=month_display,
        config=dict(config_) if config_ else {"rent_amount": 0, "common_budget": 0},
        tenants=tenants, n=n,
        utilities=utils, common_expenses=expenses,
        rent_amount=rent_amount, rent_per=rent_per, rent_due_date=rent_due_date,
        total_utils=total_utils, utils_per=utils_per,
        common_budget=common_budget, total_spent=total_spent,
        me_id=session["tenant_id"],
    )


@bills_bp.route("/bills/rent/update", methods=["POST"])
@owner_required
def bills_rent_update():
    data     = request.get_json()
    conn = get_db()
    house    = get_owned_house(conn, data.get("house_id"), session["owner_id"])
    if not house:
        conn.close()
        return jsonify({"ok": False, "error": "Forbidden"}), 403
    house_id = house["id"]
    amount   = float(data.get("amount", 0))
    due_date = data.get("due_date") or None
    if conn.execute("SELECT id FROM bills_config WHERE house_id=?", (house_id,)).fetchone():
        conn.execute("UPDATE bills_config SET rent_amount=?, rent_due_date=?, updated_at=? WHERE house_id=?",
                     (amount, due_date, datetime.utcnow(), house_id))
    else:
        conn.execute("INSERT INTO bills_config (house_id, rent_amount, rent_due_date) VALUES (?,?,?)",
                     (house_id, amount, due_date))
    conn.commit()
    tenants = get_house_tenants(house_id)
    n = max(len(tenants), 1)
    emails = [t["email"] for t in tenants]
    conn.close()
    _safe_send(send_rent_update_email, emails, house["name"], amount, round(amount / n, 2))
    return jsonify({"ok": True, "per_person": round(amount / n, 2)})


@bills_bp.route("/bills/budget/update", methods=["POST"])
@owner_required
def bills_budget_update():
    data   = request.get_json()
    conn = get_db()
    house  = get_owned_house(conn, data.get("house_id"), session["owner_id"])
    if not house:
        conn.close()
        return jsonify({"ok": False, "error": "Forbidden"}), 403
    house_id = house["id"]
    amount   = float(data.get("amount", 0))
    if conn.execute("SELECT id FROM bills_config WHERE house_id=?", (house_id,)).fetchone():
        conn.execute("UPDATE bills_config SET common_budget=?, updated_at=? WHERE house_id=?",
                     (amount, datetime.utcnow(), house_id))
    else:
        conn.execute("INSERT INTO bills_config (house_id, common_budget) VALUES (?,?)", (house_id, amount))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@bills_bp.route("/bills/utility/add", methods=["POST"])
@owner_required
def bills_utility_add():
    data     = request.get_json()
    conn = get_db()
    house    = get_owned_house(conn, data.get("house_id"), session["owner_id"])
    if not house:
        conn.close()
        return jsonify({"ok": False, "error": "Forbidden"}), 403
    house_id = house["id"]
    name     = data.get("name", "").strip()
    amount   = float(data.get("amount", 0))
    icon     = data.get("icon", "ti-bolt")
    due_date = data.get("due_date") or None
    month    = today_local().strftime("%Y-%m")
    if not name:
        conn.close()
        return jsonify({"ok": False, "error": "Name required"}), 400
    conn.execute("INSERT INTO utilities (house_id, name, icon, amount, month, due_date) VALUES (?,?,?,?,?,?)",
                 (house_id, name, icon, amount, month, due_date))
    conn.commit()
    row = conn.execute("SELECT * FROM utilities WHERE house_id=? AND name=? AND month=? ORDER BY id DESC LIMIT 1",
                       (house_id, name, month)).fetchone()
    conn.close()
    return jsonify({"ok": True, "id": row["id"]})


@bills_bp.route("/bills/utility/update", methods=["POST"])
@owner_required
def bills_utility_update():
    data     = request.get_json()
    conn = get_db()
    house    = get_owned_house(conn, data.get("house_id"), session["owner_id"])
    if not house:
        conn.close()
        return jsonify({"ok": False, "error": "Forbidden"}), 403
    house_id = house["id"]
    util_id  = data.get("id")
    current  = conn.execute("SELECT amount, due_date FROM utilities WHERE id=? AND house_id=?",
                             (util_id, house_id)).fetchone()
    if not current:
        conn.close()
        return jsonify({"ok": False, "error": "Not found"}), 404
    amount   = float(data["amount"]) if "amount" in data else current["amount"]
    due_date = data["due_date"] if "due_date" in data else current["due_date"]
    conn.execute("UPDATE utilities SET amount=?, due_date=?, updated_at=? WHERE id=? AND house_id=?",
                 (amount, due_date, datetime.utcnow(), util_id, house_id))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@bills_bp.route("/bills/utility/delete", methods=["POST"])
@owner_required
def bills_utility_delete():
    data     = request.get_json()
    conn = get_db()
    house    = get_owned_house(conn, data.get("house_id"), session["owner_id"])
    if not house:
        conn.close()
        return jsonify({"ok": False, "error": "Forbidden"}), 403
    util_id = data.get("id")
    conn.execute("DELETE FROM utilities WHERE id=? AND house_id=?", (util_id, house["id"]))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@bills_bp.route("/bills/expense/add", methods=["POST"])
@login_required
def bills_expense_add():
    house_id  = session["house_id"]
    tenant_id = session["tenant_id"]
    data      = request.get_json()
    desc      = data.get("description", "").strip()
    amount    = float(data.get("amount", 0))
    month     = today_local().strftime("%Y-%m")
    if not desc or amount <= 0:
        return jsonify({"ok": False, "error": "Invalid data"}), 400
    conn = get_db()
    conn.execute("INSERT INTO common_expenses (house_id, tenant_id, description, amount, month) VALUES (?,?,?,?,?)",
                 (house_id, tenant_id, desc, amount, month))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@bills_bp.route("/bills/expense/delete", methods=["POST"])
@owner_required
def bills_expense_delete():
    data = request.get_json()
    conn = get_db()
    house = get_owned_house(conn, data.get("house_id"), session["owner_id"])
    if not house:
        conn.close()
        return jsonify({"ok": False, "error": "Forbidden"}), 403
    conn.execute("DELETE FROM common_expenses WHERE id=? AND house_id=?", (data.get("id"), house["id"]))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})

