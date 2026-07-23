# House Harmony — Deployment

## 1. Environment

Copy `.env.example` to `.env` and fill it in.

```bash
cp .env.example .env
python -c "import secrets; print(secrets.token_hex(32))"   # -> put this in SECRET_KEY
```

For production, `.env` **must** set:

```env
FLASK_ENV=production
SECRET_KEY=<the 64-char hex you generated>
APP_URL=https://your-domain.com
```

In production the app refuses to boot without a real `SECRET_KEY`, forces the
Werkzeug debugger off, and marks the session cookie `Secure` (HTTPS-only).

## 2. Install

```bash
pip install -r requirements.txt
```

## 3. Database

### Local / small scale — SQLite (default)
Leave `DATABASE_URL` empty. The app uses `house_harmony.db` with WAL mode
(concurrent reads while writing) and a busy timeout. Nothing else to do.

### Production — Postgres
Set `DATABASE_URL` and the app switches automatically — no code changes:

```env
DATABASE_URL=postgresql://user:password@host:5432/househarmony
```

The schema is created on first boot (`init_db()` runs at startup). The data
layer translates the app's SQLite-style SQL to Postgres on the fly
(placeholders, `strftime`→`to_char`, `AUTOINCREMENT`→`SERIAL`, booleans→`SMALLINT`).

> Before cutover, smoke-test once against your real Postgres: start the app with
> `DATABASE_URL` set, register an owner, log in, create a house. If those work,
> every route works — they all share the same data layer.

## 4. Run

```bash
# production (waitress WSGI server + background scheduler)
FLASK_ENV=production PORT=8000 python app.py

# development (auto-reload)
python app.py
```

Put nginx/Caddy in front for TLS and to serve `/static`. Point it at the
`PORT` the app listens on.

## 5. Health check

`GET /healthz` → `{"status":"ok"}` (200) when the app and DB are reachable,
503 otherwise. Wire it into your uptime monitor / load balancer.

## 6. Email & push (optional but recommended)

- **SMTP** (`SMTP_*`): without it, emails are logged and skipped — password
  reset links, invites, reminders won't actually send. Set it for real users.
- **VAPID** (`VAPID_*`): generate a key pair for web-push notifications.

## 7. Security notes

- Login / register / join / password-reset are rate-limited per IP.
- Session cookies are `HttpOnly` + `SameSite=Lax` (CSRF defense) and `Secure`
  in production.
- Password reset tokens are single-use, hashed at rest, and expire in 1 hour.
