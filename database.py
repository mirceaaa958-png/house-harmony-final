import sqlite3
import config

def get_db():
    conn = sqlite3.connect(config.DATABASE)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

def init_db():
    conn = get_db()
    c = conn.cursor()

    c.executescript("""
    CREATE TABLE IF NOT EXISTS owners (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        name          TEXT    NOT NULL,
        email         TEXT    NOT NULL UNIQUE,
        password_hash TEXT,
        created_at    DATETIME DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS houses (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_id      INTEGER REFERENCES owners(id),
        name          TEXT    NOT NULL,
        address       TEXT,
        cleaning_day  INTEGER DEFAULT 6,
        trash_freq    TEXT    DEFAULT 'daily',
        photo_required BOOLEAN DEFAULT 0,
        split_type    TEXT    DEFAULT 'zones',
        created_at    DATETIME DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS tenants (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        house_id      INTEGER NOT NULL REFERENCES houses(id),
        name          TEXT    NOT NULL,
        email         TEXT    NOT NULL UNIQUE,
        phone         TEXT,
        password_hash TEXT,
        xp            INTEGER DEFAULT 0,
        joined_at     DATETIME DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS tasks (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        house_id      INTEGER NOT NULL REFERENCES houses(id),
        tenant_id     INTEGER REFERENCES tenants(id),
        type          TEXT    NOT NULL,
        description   TEXT,
        due_date      DATE    NOT NULL,
        is_locked     BOOLEAN DEFAULT 0,
        locked_at     DATETIME,
        photo_path    TEXT,
        xp_applied    BOOLEAN DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS complaints (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        house_id      INTEGER NOT NULL REFERENCES houses(id),
        text          TEXT    NOT NULL,
        photo_path    TEXT,
        status        TEXT    DEFAULT 'open',
        created_at    DATETIME DEFAULT CURRENT_TIMESTAMP,
        xp_target_id  INTEGER REFERENCES tenants(id)
    );

    CREATE TABLE IF NOT EXISTS invites (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        house_id      INTEGER NOT NULL REFERENCES houses(id),
        email         TEXT    NOT NULL,
        name          TEXT,
        token         TEXT    NOT NULL UNIQUE,
        expires_at    DATETIME NOT NULL,
        accepted      BOOLEAN DEFAULT 0
    );

    CREATE TABLE IF NOT EXISTS consent_log (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id     INTEGER NOT NULL REFERENCES tenants(id),
        accepted_at   DATETIME DEFAULT CURRENT_TIMESTAMP,
        ip_hash       TEXT,
        version       TEXT DEFAULT 'v1.0'
    );

    CREATE TABLE IF NOT EXISTS bills_config (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        house_id      INTEGER NOT NULL UNIQUE REFERENCES houses(id),
        rent_amount   REAL    DEFAULT 0,
        common_budget REAL    DEFAULT 0,
        updated_at    DATETIME DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS utilities (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        house_id   INTEGER NOT NULL REFERENCES houses(id),
        name       TEXT    NOT NULL,
        icon       TEXT    DEFAULT 'ti-bolt',
        amount     REAL    DEFAULT 0,
        month      TEXT    NOT NULL,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS common_expenses (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        house_id    INTEGER NOT NULL REFERENCES houses(id),
        tenant_id   INTEGER REFERENCES tenants(id),
        description TEXT    NOT NULL,
        amount      REAL    NOT NULL,
        month       TEXT    NOT NULL,
        created_at  DATETIME DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS messages (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        house_id    INTEGER NOT NULL REFERENCES houses(id),
        tenant_id   INTEGER NOT NULL REFERENCES tenants(id),
        body        TEXT    NOT NULL,
        sent_at     DATETIME DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS house_rules (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        house_id   INTEGER NOT NULL REFERENCES houses(id),
        body       TEXT    NOT NULL,
        position   INTEGER DEFAULT 0,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS zones (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        house_id   INTEGER NOT NULL REFERENCES houses(id),
        name       TEXT    NOT NULL,
        position   INTEGER NOT NULL DEFAULT 0,
        is_active  BOOLEAN DEFAULT 1,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS bug_reports (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id    INTEGER REFERENCES tenants(id),
        house_id     INTEGER REFERENCES houses(id),
        tenant_name  TEXT,
        house_name   TEXT,
        category     TEXT    NOT NULL,
        message      TEXT,
        app_version  TEXT    DEFAULT 'v1.0',
        status       TEXT    DEFAULT 'open',
        created_at   DATETIME DEFAULT CURRENT_TIMESTAMP
    );

    -- ── OWNER CONSOLE (structura pregatita; se conecteaza pe loturi) ──

    CREATE TABLE IF NOT EXISTS join_requests (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        house_id    INTEGER NOT NULL REFERENCES houses(id),
        name        TEXT    NOT NULL,
        email       TEXT    NOT NULL,
        phone       TEXT,
        birth_date  DATE,
        status      TEXT    DEFAULT 'pending',
        created_at  DATETIME DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS rooms (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        house_id    INTEGER NOT NULL REFERENCES houses(id),
        name        TEXT    NOT NULL,
        capacity    INTEGER NOT NULL DEFAULT 1 CHECK (capacity IN (1, 2)),
        created_at  DATETIME DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS rent_payments (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        house_id    INTEGER NOT NULL REFERENCES houses(id),
        tenant_id   INTEGER NOT NULL REFERENCES tenants(id),
        month       TEXT    NOT NULL,
        amount      REAL    NOT NULL DEFAULT 0,
        status      TEXT    DEFAULT 'unpaid',
        paid_at     DATETIME,
        UNIQUE(tenant_id, month)
    );

    CREATE TABLE IF NOT EXISTS contracts (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        house_id    INTEGER NOT NULL REFERENCES houses(id),
        tenant_id   INTEGER NOT NULL REFERENCES tenants(id),
        start_date  DATE    NOT NULL,
        end_date    DATE,
        rent_amount REAL    DEFAULT 0,
        notes       TEXT,
        created_at  DATETIME DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS maintenance_tickets (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        house_id    INTEGER NOT NULL REFERENCES houses(id),
        title       TEXT    NOT NULL,
        description TEXT,
        status      TEXT    DEFAULT 'open',
        cost        REAL    DEFAULT 0,
        created_at  DATETIME DEFAULT CURRENT_TIMESTAMP,
        resolved_at DATETIME
    );

    CREATE TABLE IF NOT EXISTS push_subscriptions (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        tenant_id  INTEGER NOT NULL REFERENCES tenants(id),
        endpoint   TEXT NOT NULL UNIQUE,
        p256dh     TEXT NOT NULL,
        auth       TEXT NOT NULL,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    );
    """)

    conn.commit()

    # Migrations — add columns that didn't exist in the initial schema
    for migration in [
        "ALTER TABLE tenants ADD COLUMN on_vacation BOOLEAN DEFAULT 0",
        "ALTER TABLE tenants ADD COLUMN vacation_until DATE",
        # Owner Console
        "ALTER TABLE houses ADD COLUMN code TEXT",          # codul unic al casei
        "ALTER TABLE tenants ADD COLUMN room_id INTEGER",   # camera ocupata
        "ALTER TABLE maintenance_tickets ADD COLUMN tenant_id INTEGER",  # cine a raportat
        # Push notifications
        "ALTER TABLE bills_config ADD COLUMN rent_due_date TEXT",
        "ALTER TABLE utilities ADD COLUMN due_date TEXT",
        # Owner as a separate entity (no more tenant-admin)
        "ALTER TABLE houses ADD COLUMN owner_id INTEGER REFERENCES owners(id)",
        "ALTER TABLE tenants DROP COLUMN is_admin",
    ]:
        try:
            conn.execute(migration)
            conn.commit()
        except Exception:
            pass  # column already exists

    conn.close()
    print("Database initialized.")

if __name__ == "__main__":
    init_db()
