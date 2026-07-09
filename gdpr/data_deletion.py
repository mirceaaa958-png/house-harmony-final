from database import get_db
import os

# Project root (one level up from this gdpr/ folder) — used to resolve static photo paths.
_BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def delete_tenant_data(tenant_id: int) -> bool:
    """
    Sterge toate datele personale ale unui chirias (GDPR Art. 17).
    Pastreaza task-urile anonimizate (pentru istoricul casei).
    """
    try:
        conn = get_db()
        c = conn.cursor()

        # Sterge foto complaint-uri ale chiriasului
        rows = c.execute("SELECT photo_path FROM complaints WHERE xp_target_id=?", (tenant_id,)).fetchall()
        for row in rows:
            p = row["photo_path"]
            if not p:
                continue
            # Relative paths live under static/ ; older rows may hold an absolute path.
            full = p if os.path.isabs(p) else os.path.join(_BASE_DIR, "static", p)
            if os.path.exists(full):
                os.remove(full)

        c.executescript(f"""
        DELETE FROM consent_log WHERE tenant_id={tenant_id};
        DELETE FROM invites    WHERE email=(SELECT email FROM tenants WHERE id={tenant_id});
        UPDATE tasks SET tenant_id=NULL WHERE tenant_id={tenant_id};
        DELETE FROM tenants WHERE id={tenant_id};
        """)

        conn.commit()
        conn.close()
        return True
    except Exception as e:
        print(f"[GDPR] Deletion error: {e}")
        return False
