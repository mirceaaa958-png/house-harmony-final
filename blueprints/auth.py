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

auth_bp = Blueprint("auth", __name__)

_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # fara 0/O/1/I, mai usor de citit/scris

def _generate_house_code(conn):
    """Cod unic de casa (5 caractere), folosit de chiriasi ca sa se inscrie singuri."""
    while True:
        code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(5))
        if not conn.execute("SELECT id FROM houses WHERE code=?", (code,)).fetchone():
            return code


@auth_bp.route("/")
def index():
    if "tenant_id" in session:
        return redirect(url_for("tenant.dashboard"))
    return redirect(url_for("auth.login"))


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email    = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        conn = get_db()
        tenant = conn.execute("SELECT * FROM tenants WHERE email=?", (email,)).fetchone()
        if tenant and check_password_hash(tenant["password_hash"], password):
            conn.close()
            session["tenant_id"] = tenant["id"]
            session["house_id"]  = tenant["house_id"]
            session["name"]      = tenant["name"]
            return redirect(url_for("tenant.dashboard"))

        owner = conn.execute("SELECT * FROM owners WHERE email=?", (email,)).fetchone()
        if owner and check_password_hash(owner["password_hash"], password):
            house = conn.execute("SELECT id FROM houses WHERE owner_id=?", (owner["id"],)).fetchone()
            conn.close()
            session["owner_id"] = owner["id"]
            session["name"]     = owner["name"]
            session["house_id"] = house["id"] if house else None
            return redirect(url_for("owner.owner_console"))

        conn.close()
        return render_template("login.html", error="Invalid email or password.")
    return render_template("login.html")


@auth_bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


@auth_bp.route("/owner/register", methods=["GET", "POST"])
def owner_register():
    if request.method == "POST":
        name     = request.form.get("name", "").strip()
        email    = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        house_name = request.form.get("house_name", "").strip()

        conn = get_db()
        existing_tenant = conn.execute("SELECT id FROM tenants WHERE email=?", (email,)).fetchone()
        existing_owner  = conn.execute("SELECT id FROM owners WHERE email=?", (email,)).fetchone()
        if existing_tenant or existing_owner:
            conn.close()
            return render_template("owner_register.html", error="Email already registered.")

        owner = conn.execute(
            "INSERT INTO owners (name, email, password_hash) VALUES (?, ?, ?)",
            (name, email, generate_password_hash(password))
        )
        owner_id = owner.lastrowid

        code = _generate_house_code(conn)
        house = conn.execute(
            "INSERT INTO houses (name, owner_id, code) VALUES (?, ?, ?)", (house_name, owner_id, code)
        )
        house_id = house.lastrowid

        conn.commit()
        conn.close()

        session["owner_id"] = owner_id
        session["house_id"] = house_id
        session["name"]     = name

        return redirect(url_for("auth.onboarding"))
    return render_template("owner_register.html")


@auth_bp.route("/join", methods=["POST"])
def join():
    code     = request.form.get("code", "").strip().upper()
    name     = request.form.get("name", "").strip()
    email    = request.form.get("email", "").strip().lower()
    phone    = request.form.get("phone", "").strip()
    password = request.form.get("password", "")
    gdpr_ok  = request.form.get("gdpr_consent") == "yes"

    if not gdpr_ok:
        return render_template("login.html", tab="register", error="Trebuie să accepți politica de confidențialitate.")

    conn = get_db()
    house = conn.execute("SELECT * FROM houses WHERE code=?", (code,)).fetchone()
    if not house:
        conn.close()
        return render_template("login.html", tab="register", error="Cod de casă invalid.")

    existing_tenant = conn.execute("SELECT id FROM tenants WHERE email=?", (email,)).fetchone()
    existing_owner  = conn.execute("SELECT id FROM owners WHERE email=?", (email,)).fetchone()
    if existing_tenant or existing_owner:
        conn.close()
        return render_template("login.html", tab="register", error="Acest email este deja înregistrat.")

    conn.execute("""
        INSERT INTO tenants (house_id, name, email, phone, password_hash)
        VALUES (?, ?, ?, ?, ?)
    """, (house["id"], name, email, phone, generate_password_hash(password)))
    conn.commit()
    tenant = conn.execute("SELECT * FROM tenants WHERE email=?", (email,)).fetchone()
    conn.close()

    log_consent(tenant["id"], request.remote_addr)

    session["tenant_id"] = tenant["id"]
    session["house_id"]  = tenant["house_id"]
    session["name"]      = tenant["name"]

    _safe_send(send_welcome_email, email, name, house["name"])

    return redirect(url_for("tenant.dashboard"))


@auth_bp.route("/onboarding", methods=["GET", "POST"])
@owner_required
def onboarding():
    if request.method == "POST":
        conn = get_db()
        conn.execute("""
            UPDATE houses SET
                cleaning_day=?, trash_freq=?, photo_required=?, split_type=?
            WHERE id=?
        """, (
            int(request.form.get("cleaning_day", 6)),
            request.form.get("trash_freq", "daily"),
            1 if request.form.get("photo_required") == "yes" else 0,
            request.form.get("split_type", "zones"),
            session["house_id"]
        ))
        # Save zones (sent as zone_0, zone_1, ... in order)
        import json
        zones_json = request.form.get("zones_json", "[]")
        try:
            zone_names = json.loads(zones_json)
        except Exception:
            zone_names = []
        if zone_names:
            conn.execute("DELETE FROM zones WHERE house_id=?", (session["house_id"],))
            for pos, name in enumerate(zone_names):
                name = name.strip()
                if name:
                    conn.execute(
                        "INSERT INTO zones (house_id, name, position) VALUES (?,?,?)",
                        (session["house_id"], name, pos)
                    )
        conn.commit()
        conn.close()
        return redirect(url_for("owner.owner_console"))
    return render_template("onboarding.html")


@auth_bp.route("/invite/<token>")
def invite_page(token):
    conn = get_db()
    invite = conn.execute("SELECT * FROM invites WHERE token=? AND accepted=0", (token,)).fetchone()
    conn.close()
    if not invite:
        return render_template("invite.html", error="This invitation link is invalid or has expired.")
    if datetime.fromisoformat(invite["expires_at"]) < datetime.utcnow():
        return render_template("invite.html", error="This invitation link has expired.")
    return render_template("invite.html", invite=dict(invite))


@auth_bp.route("/invite/accept", methods=["POST"])
def invite_accept():
    token    = request.form.get("token")
    phone    = request.form.get("phone", "").strip()
    password = request.form.get("password", "")
    gdpr_ok  = request.form.get("gdpr_consent") == "yes"

    if not gdpr_ok:
        return render_template("invite.html", error="You must accept the privacy policy to continue.")

    conn = get_db()
    invite = conn.execute("SELECT * FROM invites WHERE token=? AND accepted=0", (token,)).fetchone()
    if not invite:
        conn.close()
        return render_template("invite.html", error="Invalid or already used invitation.")

    conn.execute("""
        INSERT INTO tenants (house_id, name, email, phone, password_hash)
        VALUES (?, ?, ?, ?, ?)
    """, (invite["house_id"], invite["name"], invite["email"], phone, generate_password_hash(password)))

    tenant = conn.execute("SELECT * FROM tenants WHERE email=?", (invite["email"],)).fetchone()
    conn.execute("UPDATE invites SET accepted=1 WHERE token=?", (token,))
    conn.commit()

    log_consent(tenant["id"], request.remote_addr)

    session["tenant_id"] = tenant["id"]
    session["house_id"]  = tenant["house_id"]
    session["name"]      = tenant["name"]

    house = conn.execute("SELECT name FROM houses WHERE id=?", (invite["house_id"],)).fetchone()
    conn.close()

    _safe_send(send_welcome_email, invite["email"], invite["name"], house["name"] if house else "your house")

    return redirect(url_for("tenant.dashboard"))

