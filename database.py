import sqlite3
import re
import config

# ═══════════════════════════════════════════════════════════════
#  DUAL DIALECT: SQLite (local/default) or Postgres (production).
#
#  The whole codebase is written against the sqlite3 API — `conn.execute(sql, ?)`
#  returning key-and-index-addressable rows. When DATABASE_URL points at Postgres
#  we return a thin wrapper that speaks that same API, translating on the fly:
#    ?                          -> %s
#    strftime('%Y-%m', col)     -> to_char(col, 'YYYY-MM')
#    last_insert_rowid()        -> lastval()
#    INTEGER PRIMARY KEY AUTOINCREMENT -> SERIAL PRIMARY KEY
#    DATETIME                   -> TIMESTAMP
#    BOOLEAN                    -> SMALLINT   (keeps the 0/1 idiom identical)
#    INSERT ...                 -> gets `RETURNING id` so `.lastrowid` works
#  Every boolean in this app is already stored/compared as 0/1, so mapping
#  BOOLEAN->SMALLINT means not a single query needs to change.
# ═══════════════════════════════════════════════════════════════

def _to_pg(sql):
    """Translate one SQLite statement to Postgres dialect (DML + DDL tokens)."""
    sql = re.sub(r"INTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT", "SERIAL PRIMARY KEY", sql, flags=re.I)
    sql = re.sub(r"\bDATETIME\b", "TIMESTAMP", sql, flags=re.I)
    sql = re.sub(r"\bBOOLEAN\b", "SMALLINT", sql, flags=re.I)
    sql = re.sub(r"strftime\(\s*'%Y-%m'\s*,\s*([A-Za-z_][\w.]*)\s*\)",
                 r"to_char(\1, 'YYYY-MM')", sql)
    sql = sql.replace("last_insert_rowid()", "lastval()")
    sql = sql.replace("?", "%s")
    return sql


class _PgRow:
    """Row addressable by both column name (row['id']) and index (row[0]),
    and convertible with dict(row) — mirrors sqlite3.Row."""
    __slots__ = ("_cols", "_vals")
    def __init__(self, cols, vals):
        self._cols = cols
        self._vals = vals
    def __getitem__(self, k):
        if isinstance(k, int):
            return self._vals[k]
        return self._vals[self._cols.index(k)]
    def keys(self):
        return list(self._cols)
    def get(self, k, default=None):
        try:
            return self[k]
        except (KeyError, ValueError, IndexError):
            return default
    def __iter__(self):
        return iter(self._vals)
    def __len__(self):
        return len(self._vals)


class _PgCursor:
    def __init__(self, raw):
        self._raw = raw
        self.lastrowid = None
        self._consumed = False

    def execute(self, sql, params=()):
        psql = _to_pg(sql)
        # Give every INSERT a RETURNING id so `.lastrowid` behaves like sqlite3.
        if psql.lstrip()[:6].lower() == "insert" and "returning" not in psql.lower():
            psql = psql.rstrip().rstrip(";") + " RETURNING id"
            self._raw.execute(psql, params)
            row = self._raw.fetchone()
            self.lastrowid = row[0] if row else None
            self._consumed = True
        else:
            self._raw.execute(psql, params)
            self._consumed = False
        return self

    def executescript(self, script):
        for stmt in script.split(";"):
            if stmt.strip():
                self._raw.execute(_to_pg(stmt))
        return self

    def fetchone(self):
        if self._consumed:
            return None
        row = self._raw.fetchone()
        if row is None:
            return None
        return _PgRow([d.name for d in self._raw.description], row)

    def fetchall(self):
        if self._consumed:
            return []
        cols = [d.name for d in self._raw.description]
        return [_PgRow(cols, r) for r in self._raw.fetchall()]

    def close(self):
        self._raw.close()


class _PgConnection:
    def __init__(self, raw):
        self._raw = raw
    def execute(self, sql, params=()):
        return _PgCursor(self._raw.cursor()).execute(sql, params)
    def cursor(self):
        return _PgCursor(self._raw.cursor())
    def commit(self):
        self._raw.commit()
    def rollback(self):
        self._raw.rollback()
    def close(self):
        self._raw.close()


def get_db():
    if config.USE_POSTGRES:
        import psycopg  # lazy — only needed in production
        return _PgConnection(psycopg.connect(config.DATABASE_URL))
    conn = sqlite3.connect(config.DATABASE, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")   # concurrent reads while writing
    conn.execute("PRAGMA busy_timeout = 5000")  # wait instead of erroring on a lock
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

    CREATE TABLE IF NOT EXISTS utility_payments (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        utility_id  INTEGER NOT NULL REFERENCES utilities(id),
        tenant_id   INTEGER NOT NULL REFERENCES tenants(id),
        amount      REAL    NOT NULL DEFAULT 0,
        proof_path  TEXT,
        paid_at     DATETIME DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(utility_id, tenant_id)
    );

    CREATE TABLE IF NOT EXISTS password_resets (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        user_type   TEXT    NOT NULL,     -- 'tenant' | 'owner'
        user_id     INTEGER NOT NULL,
        token_hash  TEXT    NOT NULL UNIQUE,
        expires_at  DATETIME NOT NULL,
        used        BOOLEAN DEFAULT 0,
        created_at  DATETIME DEFAULT CURRENT_TIMESTAMP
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
        # Real owner notification preferences (replaces the old non-persistent Settings toggles)
        "ALTER TABLE owners ADD COLUMN notify_complaint BOOLEAN DEFAULT 1",
        "ALTER TABLE owners ADD COLUMN notify_rent BOOLEAN DEFAULT 1",
        "ALTER TABLE owners ADD COLUMN notify_maintenance BOOLEAN DEFAULT 1",
        # join_requests was never used (join-by-code is instant, no approval queue)
        "DROP TABLE IF EXISTS join_requests",
        # Uploaded contract document (PDF/image)
        "ALTER TABLE contracts ADD COLUMN file_path TEXT",
        # Tenant-uploaded payment proof photo (rent is individual per contract now)
        "ALTER TABLE rent_payments ADD COLUMN proof_path TEXT",
    ]:
        try:
            conn.execute(migration)
            conn.commit()
        except Exception:
            # Column/table already exists (SQLite raises; Postgres aborts the
            # transaction, so we must roll back before the next statement).
            try:
                conn.rollback()
            except Exception:
                pass

    conn.close()
    print(f"Database initialized ({'postgres' if config.USE_POSTGRES else 'sqlite'}).")

if __name__ == "__main__":
    init_db()
