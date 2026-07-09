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

tenant_bp = Blueprint("tenant", __name__)


@tenant_bp.route("/dashboard")
@login_required
def dashboard():
    house_id  = session["house_id"]
    tenant_id = session["tenant_id"]
    today     = today_local()

    tenants = get_house_tenants(house_id)
    conn    = get_db()
    _house_row = conn.execute("SELECT * FROM houses WHERE id=?", (house_id,)).fetchone()
    if _house_row is None:
        conn.close()
        session.clear()
        return redirect(url_for("auth.login"))
    house   = dict(_house_row)
    me      = dict(conn.execute("SELECT * FROM tenants WHERE id=?", (tenant_id,)).fetchone())

    # Ensure today's tasks exist so the ✓ buttons and XP actually work
    _generate_tasks_for_house(conn, house_id, today)
    conn.commit()

    trash_today    = get_trash_tenant(tenants, today)
    upcoming_trash = get_upcoming_trash(tenants, 5, today=today)

    assignments    = get_cleaning_assignments(tenants, today)
    my_assignment  = next((a for a in assignments if a["tenant"]["id"] == tenant_id), None)
    week_num       = get_week_number(today)
    deadline       = get_cleaning_deadline(today)
    days_until_sunday = (6 - today.weekday()) % 7
    cleaning_days_left = days_until_sunday if days_until_sunday else 7

    trash_task = conn.execute("""
        SELECT * FROM tasks
        WHERE tenant_id=? AND type='trash' AND due_date=?
    """, (tenant_id, today.isoformat())).fetchone()

    clean_task = conn.execute("""
        SELECT * FROM tasks
        WHERE tenant_id=? AND type='cleaning' AND due_date>=?
        ORDER BY due_date ASC LIMIT 1
    """, (tenant_id, today.isoformat())).fetchone()

    all_tasks_raw = conn.execute(
        "SELECT * FROM tasks WHERE house_id=?", (house_id,)
    ).fetchall()
    tasks_done  = sum(1 for t in all_tasks_raw if t["is_locked"])
    tasks_total = len(all_tasks_raw)

    ranked = conn.execute(
        "SELECT id FROM tenants WHERE house_id=? ORDER BY xp DESC", (house_id,)
    ).fetchall()
    house_rules = [dict(r) for r in conn.execute(
        "SELECT * FROM house_rules WHERE house_id=? ORDER BY position ASC, id ASC", (house_id,)
    ).fetchall()]
    conn.close()
    my_rank = next((i+1 for i, r in enumerate(ranked) if r["id"] == tenant_id), 1)

    return render_template("index.html",
        me=me, house=house,
        trash_today=trash_today,
        upcoming_trash=upcoming_trash,
        assignments=assignments,
        my_assignment=my_assignment,
        week_num=week_num,
        deadline=deadline,
        cleaning_days_left=cleaning_days_left,
        trash_task=dict(trash_task) if trash_task else None,
        clean_task=dict(clean_task) if clean_task else None,
        today=today,
        all_tenants=tenants,
        tasks_done=tasks_done,
        tasks_total=tasks_total,
        my_rank=my_rank,
        house_rules=house_rules,
    )


@tenant_bp.route("/task/lock", methods=["POST"])
@login_required
def task_lock():
    # Supports both JSON (no photo) and multipart (with photo)
    if request.content_type and "multipart" in request.content_type:
        task_id = request.form.get("task_id", type=int)
        photo_file = request.files.get("photo")
    else:
        data = request.get_json() or {}
        task_id = data.get("task_id")
        photo_file = None

    tenant_id = session["tenant_id"]
    house_id  = session["house_id"]

    conn = get_db()
    task = conn.execute(
        "SELECT * FROM tasks WHERE id=? AND tenant_id=?", (task_id, tenant_id)
    ).fetchone()
    if not task:
        conn.close()
        return jsonify({"ok": False, "error": "Task not found"}), 404
    if task["is_locked"]:
        conn.close()
        return jsonify({"ok": False, "error": "Already locked"}), 400

    house = conn.execute("SELECT photo_required FROM houses WHERE id=?", (house_id,)).fetchone()
    if house and house["photo_required"] and not photo_file:
        conn.close()
        return jsonify({"ok": False, "error": "Photo required"}), 400

    photo_path = None
    if photo_file:
        import os, uuid
        upload_dir = os.path.join(current_app.root_path, "static", "task_photos")
        os.makedirs(upload_dir, exist_ok=True)
        ext = os.path.splitext(photo_file.filename)[1] or ".jpg"
        fname = f"{uuid.uuid4().hex}{ext}"
        photo_file.save(os.path.join(upload_dir, fname))
        photo_path = f"task_photos/{fname}"

    now = datetime.utcnow()
    conn.execute("""
        UPDATE tasks SET is_locked=1, locked_at=?, xp_applied=1, photo_path=?
        WHERE id=?
    """, (now, photo_path, task_id))
    conn.execute("UPDATE tenants SET xp = xp + 10 WHERE id=?", (tenant_id,))
    conn.commit()

    new_xp = conn.execute("SELECT xp FROM tenants WHERE id=?", (tenant_id,)).fetchone()["xp"]
    conn.close()
    return jsonify({"ok": True, "new_xp": new_xp, "locked_at": now.isoformat(),
                    "photo_url": f"/static/{photo_path}" if photo_path else None})



@tenant_bp.route("/complaint/submit", methods=["POST"])
@login_required
def complaint_submit():
    house_id  = session["house_id"]
    text      = request.form.get("text", "").strip()

    if len(text) < 10:
        return jsonify({"ok": False, "error": "Description too short"}), 400

    photo_path = None
    if "photo" in request.files:
        file = request.files["photo"]
        if file and allowed_file(file.filename):
            upload_dir = os.path.join(current_app.root_path, "static", "complaint_photos")
            os.makedirs(upload_dir, exist_ok=True)
            ext        = file.filename.rsplit(".", 1)[1].lower()
            filename   = secrets.token_hex(16) + "." + ext
            file.save(os.path.join(upload_dir, filename))
            # Store a RELATIVE path so it serves as /static/complaint_photos/<file>
            photo_path = f"complaint_photos/{filename}"

    rounded_time = datetime.utcnow().replace(minute=0, second=0, microsecond=0)

    conn = get_db()
    conn.execute("""
        INSERT INTO complaints (house_id, text, photo_path, status, created_at)
        VALUES (?, ?, ?, 'open', ?)
    """, (house_id, text, photo_path, rounded_time))
    conn.commit()

    tenants  = conn.execute("SELECT email FROM tenants WHERE house_id=?", (house_id,)).fetchall()
    house    = conn.execute("SELECT name FROM houses WHERE id=?", (house_id,)).fetchone()
    conn.close()

    emails = [t["email"] for t in tenants]
    _safe_send(send_bulk_complaint_email, emails, house["name"])

    return jsonify({"ok": True})


@tenant_bp.route("/leaderboard")
@login_required
def leaderboard():
    house_id  = session["house_id"]
    tenant_id = session["tenant_id"]
    conn      = get_db()

    tenants_raw = conn.execute(
        "SELECT id, name, xp, on_vacation, vacation_until FROM tenants WHERE house_id=? ORDER BY xp DESC",
        (house_id,)
    ).fetchall()

    tenants_list = []
    for t in tenants_raw:
        done = conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE tenant_id=? AND is_locked=1", (t["id"],)
        ).fetchone()[0]
        missed = conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE tenant_id=? AND is_locked=0 AND xp_applied=1", (t["id"],)
        ).fetchone()[0]
        complaints_recv = conn.execute(
            "SELECT COUNT(*) FROM complaints WHERE xp_target_id=? AND status='resolved'", (t["id"],)
        ).fetchone()[0]
        name_parts = t["name"].split()
        initials = (name_parts[0][0] + (name_parts[1][0] if len(name_parts) > 1 else name_parts[0][-1])).upper()
        vac_until = t["vacation_until"] or ""
        on_vac = bool(t["on_vacation"]) and (not vac_until or vac_until >= today_local().isoformat())
        tenants_list.append({
            "id": t["id"],
            "name": t["name"],
            "xp": t["xp"],
            "done": done,
            "missed": missed,
            "complaints": complaints_recv,
            "initials": initials,
            "is_me": (t["id"] == tenant_id),
            "on_vacation": on_vac,
            "vacation_until": vac_until,
        })

    # House-wide stats for the header card
    house_done = conn.execute(
        "SELECT COUNT(*) FROM tasks WHERE house_id=? AND is_locked=1", (house_id,)
    ).fetchone()[0]
    house_total = conn.execute(
        "SELECT COUNT(*) FROM tasks WHERE house_id=?", (house_id,)
    ).fetchone()[0]
    house_complaints_open = conn.execute(
        "SELECT COUNT(*) FROM complaints WHERE house_id=? AND status='open'", (house_id,)
    ).fetchone()[0]

    # Recent activity: last 10 locked or penalized tasks
    activity_rows = conn.execute("""
        SELECT tk.type, tk.is_locked, tk.locked_at, tk.xp_applied, tk.due_date,
               tn.name AS tenant_name, tn.id AS tenant_id
        FROM tasks tk
        JOIN tenants tn ON tk.tenant_id = tn.id
        WHERE tk.house_id=? AND tk.xp_applied=1
        ORDER BY COALESCE(tk.locked_at, tk.due_date) DESC
        LIMIT 10
    """, (house_id,)).fetchall()

    activity = []
    for r in activity_rows:
        np = r["tenant_name"].split()
        ini = (np[0][0] + (np[1][0] if len(np) > 1 else np[0][-1])).upper()
        if r["is_locked"]:
            action = f"completed {r['type']} task"
            xp_str = "+10"
            color  = "#34C759"
            icon   = "ti-circle-check"
        else:
            action = f"missed {r['type']} deadline"
            xp_str = "-20"
            color  = "#FF3B30"
            icon   = "ti-x"
        activity.append({
            "initials": ini,
            "name": r["tenant_name"],
            "action": action,
            "xp": xp_str,
            "color": color,
            "icon": icon,
            "time": r["locked_at"] or r["due_date"],
        })

    conn.close()

    return render_template("leaderboard.html",
        tenants=tenants_list,
        current_tenant_id=tenant_id,
        house_done=house_done,
        house_missed=house_total - house_done,
        house_complaints=house_complaints_open,
        activity=activity,
    )


@tenant_bp.route("/tickets")
@login_required
def tickets_page():
    conn = get_db()
    rows = conn.execute("""
        SELECT m.*, t.name AS reporter
        FROM maintenance_tickets m
        LEFT JOIN tenants t ON t.id = m.tenant_id
        WHERE m.house_id=?
        ORDER BY CASE m.status WHEN 'open' THEN 0 WHEN 'in_progress' THEN 1 ELSE 2 END,
                 m.created_at DESC
    """, (session["house_id"],)).fetchall()
    conn.close()
    return render_template("tickets.html", tickets=[dict(r) for r in rows])


@tenant_bp.route("/tickets/add", methods=["POST"])
@login_required
def tickets_add():
    data  = request.get_json() or {}
    title = (data.get("title") or "").strip()
    desc  = (data.get("description") or "").strip()
    if len(title) < 3:
        return jsonify({"ok": False, "error": "Title too short"}), 400
    conn = get_db()
    conn.execute("""
        INSERT INTO maintenance_tickets (house_id, tenant_id, title, description)
        VALUES (?,?,?,?)
    """, (session["house_id"], session["tenant_id"], title, desc or None))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@tenant_bp.route("/schedule")
@login_required
def schedule():
    house_id  = session["house_id"]
    tenant_id = session["tenant_id"]
    today     = today_local()
    tenants   = get_house_tenants(house_id)
    conn      = get_db()
    me        = dict(conn.execute("SELECT * FROM tenants WHERE id=?", (tenant_id,)).fetchone())

    assignments    = get_cleaning_assignments(tenants, today)
    upcoming_trash = get_upcoming_trash(tenants, 7, today=today)
    week_num       = get_week_number(today)
    deadline_str   = get_cleaning_deadline(today)

    # Compute cleaning deadline date for task lookup
    week_start = today - timedelta(days=today.weekday())
    house_row  = conn.execute("SELECT cleaning_day FROM houses WHERE id=?", (house_id,)).fetchone()
    clean_day  = house_row["cleaning_day"] if house_row else 6
    clean_due  = week_start + timedelta(days=clean_day)

    # Enrich assignments with persisted task status
    for a in assignments:
        task = conn.execute("""
            SELECT * FROM tasks WHERE tenant_id=? AND type='cleaning' AND due_date=?
        """, (a["tenant"]["id"], clean_due.isoformat())).fetchone()
        a["task_obj"] = dict(task) if task else None

    conn.close()
    return render_template("schedule.html",
        me=me, assignments=assignments,
        upcoming_trash=upcoming_trash,
        week_num=week_num, deadline=deadline_str,
        today_iso=today.isoformat())


@tenant_bp.route("/tasks/generate", methods=["POST"])
@login_required
def generate_tasks():
    """Genereaza taskurile zilei daca nu exista deja."""
    conn = get_db()
    generated = _generate_tasks_for_house(conn, session["house_id"], today_local())
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "generated": generated})


@tenant_bp.route("/profile")
@login_required
def profile():
    tenant_id = session["tenant_id"]
    conn      = get_db()
    me        = dict(conn.execute("SELECT * FROM tenants WHERE id=?", (tenant_id,)).fetchone())
    tasks     = [dict(t) for t in conn.execute(
        "SELECT * FROM tasks WHERE tenant_id=? ORDER BY due_date DESC LIMIT 20", (tenant_id,)
    ).fetchall()]
    conn.close()
    return render_template("profile.html", me=me, tasks=tasks)


@tenant_bp.route("/vacation/set", methods=["POST"])
@login_required
def vacation_set():
    data  = request.get_json() or {}
    until = data.get("until", "").strip()
    if not until:
        return jsonify({"ok": False, "error": "Missing date"}), 400
    db = get_db()
    db.execute("UPDATE tenants SET on_vacation=1, vacation_until=? WHERE id=?",
               (until, session["tenant_id"]))
    db.commit()
    db.close()
    return jsonify({"ok": True})


@tenant_bp.route("/vacation/clear", methods=["POST"])
@login_required
def vacation_clear():
    db = get_db()
    db.execute("UPDATE tenants SET on_vacation=0, vacation_until=NULL WHERE id=?",
               (session["tenant_id"],))
    db.commit()
    db.close()
    return jsonify({"ok": True})


@tenant_bp.route("/messages")
@login_required
def messages():
    house_id  = session["house_id"]
    tenant_id = session["tenant_id"]
    db = get_db()
    msgs = db.execute(
        "SELECT m.id, m.body, m.sent_at, t.name AS sender_name, t.id AS sender_id "
        "FROM messages m JOIN tenants t ON t.id=m.tenant_id "
        "WHERE m.house_id=? ORDER BY m.sent_at ASC",
        (house_id,)
    ).fetchall()
    me = db.execute("SELECT * FROM tenants WHERE id=?", (tenant_id,)).fetchone()
    db.close()
    return render_template("messages.html", msgs=msgs, me=me)


@tenant_bp.route("/messages/send", methods=["POST"])
@login_required
def messages_send():
    house_id  = session["house_id"]
    tenant_id = session["tenant_id"]
    body = (request.get_json() or {}).get("body", "").strip()
    if not body:
        return jsonify({"ok": False}), 400
    db = get_db()
    db.execute("INSERT INTO messages (house_id, tenant_id, body) VALUES (?,?,?)",
               (house_id, tenant_id, body))
    db.commit()
    row = db.execute(
        "SELECT m.id, m.body, m.sent_at, t.name AS sender_name FROM messages m "
        "JOIN tenants t ON t.id=m.tenant_id WHERE m.tenant_id=? ORDER BY m.id DESC LIMIT 1",
        (tenant_id,)
    ).fetchone()
    db.close()
    return jsonify({"ok": True, "msg": {"id": row["id"], "body": row["body"],
                                        "sent_at": row["sent_at"], "sender_name": row["sender_name"]}})


@tenant_bp.route("/messages/poll")
@login_required
def messages_poll():
    house_id  = session["house_id"]
    after_id  = int(request.args.get("after", 0))
    db = get_db()
    msgs = db.execute(
        "SELECT m.id, m.body, m.sent_at, t.name AS sender_name, t.id AS sender_id "
        "FROM messages m JOIN tenants t ON t.id=m.tenant_id "
        "WHERE m.house_id=? AND m.id>? ORDER BY m.sent_at ASC",
        (house_id, after_id)
    ).fetchall()
    db.close()
    return jsonify([dict(r) for r in msgs])

