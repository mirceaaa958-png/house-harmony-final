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

gdpr_bp = Blueprint("gdpr", __name__)


@gdpr_bp.route("/gdpr/export")
@login_required
def gdpr_export():
    tenant_id = session["tenant_id"]
    data      = export_tenant_data(tenant_id)
    if not data:
        abort(404)
    response = current_app.response_class(
        response=json.dumps(data, indent=2, default=str),
        mimetype="application/json",
        headers={"Content-Disposition": "attachment; filename=my-data.json"}
    )
    return response


@gdpr_bp.route("/gdpr/delete", methods=["POST"])
@login_required
def gdpr_delete():
    tenant_id = session["tenant_id"]
    delete_tenant_data(tenant_id)
    session.clear()
    return jsonify({"ok": True})

