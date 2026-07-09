from database import get_db
from datetime import datetime
import hashlib

def log_consent(tenant_id: int, ip_address: str = None, version: str = "v1.0"):
    """
    Inregistreaza consimtamantul GDPR al unui chirias.
    IP-ul este hashed — nu stocam IP-ul in clar.
    """
    ip_hash = None
    if ip_address:
        ip_hash = hashlib.sha256(ip_address.encode()).hexdigest()[:16]

    conn = get_db()
    conn.execute("""
        INSERT INTO consent_log (tenant_id, accepted_at, ip_hash, version)
        VALUES (?, ?, ?, ?)
    """, (tenant_id, datetime.utcnow(), ip_hash, version))
    conn.commit()
    conn.close()

def has_consent(tenant_id: int) -> bool:
    conn = get_db()
    row = conn.execute("SELECT id FROM consent_log WHERE tenant_id=? LIMIT 1", (tenant_id,)).fetchone()
    conn.close()
    return row is not None
