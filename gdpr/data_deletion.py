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


def delete_house_data(house_id: int) -> bool:
    """
    Sterge complet o casa si tot ce tine de ea: chiriasi, task-uri, poze,
    facturi, reguli, zone etc. Nu exista ON DELETE CASCADE la nivel de DB,
    asa ca ordinea de stergere respecta dependintele de foreign key.
    Actiune ireversibila.
    """
    try:
        conn = get_db()
        c = conn.cursor()

        for row in c.execute("SELECT photo_path FROM tasks WHERE house_id=? AND photo_path IS NOT NULL", (house_id,)).fetchall():
            p = row["photo_path"]
            full = p if os.path.isabs(p) else os.path.join(_BASE_DIR, "static", p)
            if os.path.exists(full):
                os.remove(full)
        for row in c.execute("SELECT photo_path FROM complaints WHERE house_id=? AND photo_path IS NOT NULL", (house_id,)).fetchall():
            p = row["photo_path"]
            full = p if os.path.isabs(p) else os.path.join(_BASE_DIR, "static", p)
            if os.path.exists(full):
                os.remove(full)
        for row in c.execute("SELECT file_path FROM contracts WHERE house_id=? AND file_path IS NOT NULL", (house_id,)).fetchall():
            p = row["file_path"]
            full = p if os.path.isabs(p) else os.path.join(_BASE_DIR, "static", p)
            if os.path.exists(full):
                os.remove(full)

        c.executescript(f"""
        DELETE FROM push_subscriptions WHERE tenant_id IN (SELECT id FROM tenants WHERE house_id={house_id});
        DELETE FROM consent_log        WHERE tenant_id IN (SELECT id FROM tenants WHERE house_id={house_id});
        DELETE FROM tasks              WHERE house_id={house_id};
        DELETE FROM complaints         WHERE house_id={house_id};
        DELETE FROM invites            WHERE house_id={house_id};
        DELETE FROM common_expenses    WHERE house_id={house_id};
        DELETE FROM messages           WHERE house_id={house_id};
        DELETE FROM rent_payments      WHERE house_id={house_id};
        DELETE FROM contracts          WHERE house_id={house_id};
        DELETE FROM bug_reports        WHERE house_id={house_id};
        DELETE FROM bills_config       WHERE house_id={house_id};
        DELETE FROM utilities          WHERE house_id={house_id};
        DELETE FROM house_rules        WHERE house_id={house_id};
        DELETE FROM zones              WHERE house_id={house_id};
        DELETE FROM rooms              WHERE house_id={house_id};
        DELETE FROM maintenance_tickets WHERE house_id={house_id};
        DELETE FROM tenants            WHERE house_id={house_id};
        DELETE FROM houses             WHERE id={house_id};
        """)

        conn.commit()
        conn.close()
        return True
    except Exception as e:
        print(f"[GDPR] House deletion error: {e}")
        return False
