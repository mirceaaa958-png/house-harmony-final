"""House Harmony — application entry point. Assembles blueprints and the scheduler."""
import os
import atexit

from flask import Flask, session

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

os.makedirs(config.UPLOAD_FOLDER, exist_ok=True)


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
    debug = True
    # Start the scheduler once: in the reloader child (debug) or the sole process (no debug).
    if not debug or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        _start_scheduler()
    app.run(debug=debug, port=5000)
