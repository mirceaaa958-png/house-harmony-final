"""House Harmony — application entry point. Assembles blueprints and the scheduler."""
import os
import atexit
from datetime import timedelta

from flask import Flask, session, render_template, request, jsonify

import config
from database import get_db, init_db
from translations import get_t

from extensions import today_local
from scheduler_jobs import init_scheduler

from blueprints.auth import auth_bp
from blueprints.tenant import tenant_bp
from blueprints.owner import owner_bp
from blueprints.bills import bills_bp
from blueprints.gdpr import gdpr_bp
from blueprints.misc import misc_bp

app = Flask(__name__)
app.secret_key = config.SECRET_KEY
init_db()
app.config["UPLOAD_FOLDER"] = config.UPLOAD_FOLDER
app.config["MAX_CONTENT_LENGTH"] = config.MAX_CONTENT_LENGTH

# ── Session / cookie security ────────────────────────────────
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,          # JS can't read the session cookie
    SESSION_COOKIE_SAMESITE="Lax",         # blocks cross-site POST/fetch CSRF
    SESSION_COOKIE_SECURE=config.IS_PROD,  # HTTPS-only cookie in production
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
    MAX_CONTENT_LENGTH=config.MAX_CONTENT_LENGTH,
)


@app.before_request
def _make_session_permanent():
    session.permanent = True


os.makedirs(config.UPLOAD_FOLDER, exist_ok=True)


# ── Health check (for uptime monitors / load balancers) ──────
@app.route("/healthz")
def healthz():
    try:
        db = get_db()
        db.execute("SELECT 1").fetchone()
        db.close()
        return jsonify({"status": "ok"}), 200
    except Exception:
        return jsonify({"status": "degraded"}), 503


# ── Error pages ──────────────────────────────────────────────
def _wants_json():
    return request.path.startswith(("/api/", "/task/", "/bills/", "/owner/house/")) \
        or request.accept_mimetypes.best == "application/json"


@app.errorhandler(404)
def _not_found(e):
    if _wants_json():
        return jsonify({"ok": False, "error": "Not found"}), 404
    return render_template("error.html", code=404,
                           title="Page not found",
                           message="The page you're looking for doesn't exist or has moved."), 404


@app.errorhandler(500)
def _server_error(e):
    if _wants_json():
        return jsonify({"ok": False, "error": "Server error"}), 500
    return render_template("error.html", code=500,
                           title="Something went wrong",
                           message="An unexpected error occurred. Please try again in a moment."), 500


@app.errorhandler(413)
def _too_large(e):
    if _wants_json():
        return jsonify({"ok": False, "error": "File too large (max 8 MB)"}), 413
    return render_template("error.html", code=413,
                           title="File too large",
                           message="The file you tried to upload exceeds the 8 MB limit."), 413


@app.context_processor
def inject_nav():
    lang = session.get("lang", "en")
    base = {"t": get_t(lang), "current_lang": lang}
    if "tenant_id" not in session:
        return base
    db = get_db()
    row = db.execute(
        "SELECT t.xp, t.joined_at, h.name AS house_name, h.address AS house_address "
        "FROM tenants t JOIN houses h ON h.id=t.house_id WHERE t.id=?",
        (session["tenant_id"],)
    ).fetchone()
    db.close()
    if not row:
        return base
    base.update({
        "nav_xp":           row["xp"],
        "nav_house_name":   row["house_name"],
        "nav_house_address":row["house_address"] or "",
        "nav_joined_at":    row["joined_at"][:10] if row["joined_at"] else "",
    })
    return base



app.register_blueprint(auth_bp)
app.register_blueprint(tenant_bp)
app.register_blueprint(owner_bp)
app.register_blueprint(bills_bp)
app.register_blueprint(gdpr_bp)
app.register_blueprint(misc_bp)

_scheduler = init_scheduler(app)

def _start_scheduler():
    """Start the scheduler exactly once — avoids the Werkzeug reloader double-start."""
    if not _scheduler.running:
        _scheduler.start()
        atexit.register(lambda: _scheduler.shutdown(wait=False))

# ── RUN ──────────────────────────────────────────────────

if __name__ == "__main__":
    init_db()
    debug = config.DEBUG
    port  = int(os.getenv("PORT", "5000"))

    if config.IS_PROD:
        # Production: serve with waitress (a real WSGI server), scheduler once.
        _start_scheduler()
        try:
            from waitress import serve
        except ImportError:
            raise SystemExit("Production mode needs waitress:  pip install waitress")
        print(f"[House Harmony] production server on 0.0.0.0:{port}")
        serve(app, host="0.0.0.0", port=port)
    else:
        # Development: Flask reloader. Start the scheduler once (reloader child only).
        if not debug or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
            _start_scheduler()
        app.run(debug=debug, port=port)
