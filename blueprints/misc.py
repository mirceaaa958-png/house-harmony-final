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
                        get_house_tenants, _generate_tasks_for_house,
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

misc_bp = Blueprint("misc", __name__)


@misc_bp.route("/report")
@login_required
def report_page():
    return render_template("report.html")


@misc_bp.route("/report/bug", methods=["POST"])
@login_required
def report_bug():
    data        = request.get_json() or {}
    category    = (data.get("category") or "").strip()
    message     = (data.get("message") or "").strip()
    if not category:
        return jsonify({"ok": False, "error": "Category required"}), 400

    tenant_id = session.get("tenant_id")
    house_id  = session.get("house_id")

    conn = get_db()
    tenant = conn.execute("SELECT name FROM tenants WHERE id=?", (tenant_id,)).fetchone()
    house  = conn.execute("SELECT name FROM houses  WHERE id=?", (house_id,)).fetchone()
    conn.execute("""
        INSERT INTO bug_reports (tenant_id, house_id, tenant_name, house_name, category, message)
        VALUES (?,?,?,?,?,?)
    """, (
        tenant_id, house_id,
        tenant["name"] if tenant else None,
        house["name"]  if house  else None,
        category, message or None
    ))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@misc_bp.route("/privacy")
def privacy():
    return render_template("privacy.html")


@misc_bp.route("/terms")
def terms():
    return render_template("terms.html")


@misc_bp.route("/set-lang", methods=["POST"])
def set_lang():
    lang = (request.get_json() or {}).get("lang", "en")
    if lang in ("en", "nl", "de", "fr"):
        session["lang"] = lang
    return jsonify({"ok": True})


@misc_bp.route("/push/public-key")
@login_required
def push_public_key():
    return jsonify({"publicKey": config.VAPID_PUBLIC_KEY})


@misc_bp.route("/push/subscribe", methods=["POST"])
@login_required
def push_subscribe():
    data = request.get_json() or {}
    endpoint = data.get("endpoint")
    keys = data.get("keys", {})
    p256dh = keys.get("p256dh")
    auth = keys.get("auth")
    if not endpoint or not p256dh or not auth:
        return jsonify({"ok": False, "error": "Invalid subscription"}), 400
    tenant_id = session["tenant_id"]
    db = get_db()
    db.execute("""
        INSERT INTO push_subscriptions (tenant_id, endpoint, p256dh, auth) VALUES (?,?,?,?)
        ON CONFLICT(endpoint) DO UPDATE SET tenant_id=excluded.tenant_id, p256dh=excluded.p256dh, auth=excluded.auth
    """, (tenant_id, endpoint, p256dh, auth))
    db.commit()
    db.close()
    return jsonify({"ok": True})


@misc_bp.route("/push/unsubscribe", methods=["POST"])
@login_required
def push_unsubscribe():
    endpoint = (request.get_json() or {}).get("endpoint")
    if not endpoint:
        return jsonify({"ok": False}), 400
    db = get_db()
    db.execute("DELETE FROM push_subscriptions WHERE endpoint=?", (endpoint,))
    db.commit()
    db.close()
    return jsonify({"ok": True})


@misc_bp.route("/app-settings")
@login_required
def app_settings():
    from datetime import date, timedelta
    tenant_id = session["tenant_id"]
    db = get_db()
    me = db.execute("SELECT * FROM tenants WHERE id=?", (tenant_id,)).fetchone()
    db.close()
    today = today_local()
    return render_template("app_settings.html", me=me,
        today_str=today.isoformat(),
        tomorrow_str=(today + timedelta(days=1)).isoformat()
    )

