from database import get_db
from datetime import datetime
import json

def export_tenant_data(tenant_id: int) -> dict:
    """
    Exporta toate datele personale ale unui chirias ca JSON (GDPR Art. 20).
    """
    conn = get_db()
    c = conn.cursor()

    tenant = c.execute("SELECT id, name, email, phone, xp, joined_at FROM tenants WHERE id=?", (tenant_id,)).fetchone()
    if not tenant:
        conn.close()
        return None

    tasks = c.execute("""
        SELECT type, description, due_date, is_locked, locked_at
        FROM tasks WHERE tenant_id=?
    """, (tenant_id,)).fetchall()

    consent = c.execute("SELECT accepted_at, version FROM consent_log WHERE tenant_id=?", (tenant_id,)).fetchall()

    conn.close()

    return {
        "export_date": datetime.utcnow().isoformat(),
        "gdpr_article": "Art. 20 — Right to data portability",
        "personal_data": {
            "id":        tenant["id"],
            "name":      tenant["name"],
            "email":     tenant["email"],
            "phone":     tenant["phone"],
            "xp_score":  tenant["xp"],
            "joined_at": tenant["joined_at"],
        },
        "tasks": [dict(t) for t in tasks],
        "consent_history": [dict(c) for c in consent],
    }
