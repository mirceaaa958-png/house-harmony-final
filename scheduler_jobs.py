"""APScheduler background jobs. init_scheduler(app) builds and returns the scheduler."""
import os
from datetime import datetime, timedelta, date

from apscheduler.schedulers.background import BackgroundScheduler

import config
from database import get_db
from extensions import today_local, _safe_send, _generate_tasks_for_house, _apply_penalties_all_houses
from mailer_service.mailer import (send_task_reminder_email, send_task_missed_email,
    send_weekly_summary_email, send_owner_late_rent_alert)
from mailer_service.push_service import send_push_to_tenant, send_push_to_house

_app = None


def _send_daily_task_reminders():
    """08:00 (ora casei) — email to every tenant who has a task due today."""
    today = today_local().isoformat()
    conn = get_db()
    tasks = conn.execute("""
        SELECT t.*, ten.email, ten.name AS tenant_name, h.name AS house_name
        FROM tasks t
        JOIN tenants ten ON ten.id = t.tenant_id
        JOIN houses h ON h.id = t.house_id
        WHERE t.due_date=? AND t.is_locked=0
    """, (today,)).fetchall()
    conn.close()
    for task in tasks:
        _safe_send(send_task_reminder_email, task["email"], task["tenant_name"], task["description"], task["house_name"])
    print(f"[Scheduler] Morning reminders sent: {len(tasks)}")



def _send_missed_task_emails():
    """Called after penalties are applied — notify tenants whose task was just penalized."""
    yesterday = (today_local() - timedelta(days=1)).isoformat()
    conn = get_db()
    tasks = conn.execute("""
        SELECT t.*, ten.email, ten.name AS tenant_name, h.name AS house_name
        FROM tasks t
        JOIN tenants ten ON ten.id = t.tenant_id
        JOIN houses h ON h.id = t.house_id
        WHERE t.is_locked=0 AND t.xp_applied=0 AND t.due_date<=?
    """, (yesterday,)).fetchall()
    conn.close()
    for task in tasks:
        _safe_send(send_task_missed_email, task["email"], task["tenant_name"], task["description"], task["house_name"])
    print(f"[Scheduler] Missed-task emails sent: {len(tasks)}")



def _midnight_jobs():
    """00:00 (ora casei) — apply penalties then notify affected tenants."""
    _send_missed_task_emails()
    _apply_penalties_all_houses()



def _send_weekly_summaries():
    """Sunday 20:00 (ora casei) — send weekly recap to every tenant in every house."""
    today = today_local().isoformat()
    week_start = (today_local() - timedelta(days=6)).isoformat()
    conn = get_db()
    tenants = conn.execute("SELECT * FROM tenants WHERE house_id IS NOT NULL").fetchall()
    for tenant in tenants:
        house = conn.execute("SELECT * FROM houses WHERE id=?", (tenant["house_id"],)).fetchone()
        if not house:
            continue
        tasks_total = conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE tenant_id=? AND due_date BETWEEN ? AND ?",
            (tenant["id"], week_start, today)).fetchone()[0]
        tasks_done = conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE tenant_id=? AND due_date BETWEEN ? AND ? AND is_locked=1",
            (tenant["id"], week_start, today)).fetchone()[0]
        all_tenants = conn.execute(
            "SELECT id, xp FROM tenants WHERE house_id=? ORDER BY xp DESC",
            (tenant["house_id"],)).fetchall()
        rank = next((i+1 for i, t in enumerate(all_tenants) if t["id"] == tenant["id"]), 1)
        _safe_send(send_weekly_summary_email,
            tenant["email"], tenant["name"], house["name"],
            tasks_done, tasks_total, tenant["xp"], rank, len(all_tenants)
        )
    conn.close()
    print(f"[Scheduler] Weekly summaries sent: {len(tenants)}")



def _cleanup_old_task_photos():
    """Delete task photos older than 7 days from disk and DB."""
    import os
    from datetime import timedelta
    cutoff = (datetime.utcnow() - timedelta(days=7)).isoformat()
    with _app.app_context():
        conn = get_db()
        old = conn.execute(
            "SELECT id, photo_path FROM tasks WHERE photo_path IS NOT NULL AND locked_at < ?",
            (cutoff,)
        ).fetchall()
        for row in old:
            path = os.path.join(_app.root_path, "static", row["photo_path"])
            try:
                if os.path.exists(path):
                    os.remove(path)
            except Exception:
                pass
            conn.execute("UPDATE tasks SET photo_path=NULL WHERE id=?", (row["id"],))
        conn.commit()
        conn.close()
        print(f"[Scheduler] Cleaned {len(old)} old task photos")



def _send_evening_push_reminders():
    """20:00 (ora casei) — push notifications for tomorrow's trash/cleaning tasks and bills due tomorrow."""
    tomorrow = (today_local() + timedelta(days=1)).isoformat()
    conn = get_db()

    tasks = conn.execute("""
        SELECT t.tenant_id, t.type FROM tasks t
        WHERE t.due_date=? AND t.is_locked=0
    """, (tomorrow,)).fetchall()
    for task in tasks:
        if task["type"] == "trash":
            send_push_to_tenant(conn, task["tenant_id"], "Gunoiul te așteaptă 🗑️",
                                 "Mâine ai de dus gunoiul.")
        elif task["type"] == "cleaning":
            send_push_to_tenant(conn, task["tenant_id"], "Curățenie mâine 🧹",
                                 "Mâine ai de făcut curățenie.")

    houses = conn.execute("""
        SELECT house_id, rent_amount FROM bills_config
        WHERE rent_due_date=? AND rent_amount > 0
    """, (tomorrow,)).fetchall()
    for row in houses:
        send_push_to_house(conn, row["house_id"], "Chiria e scadentă mâine 🏠",
                            f"Suma de plată: €{row['rent_amount']:.2f}", url="/bills")

    utils = conn.execute("""
        SELECT house_id, name, amount FROM utilities
        WHERE due_date=? AND amount > 0
    """, (tomorrow,)).fetchall()
    for row in utils:
        send_push_to_house(conn, row["house_id"], f"Factura la {row['name']} e scadentă mâine",
                            f"Suma de plată: €{row['amount']:.2f}", url="/bills")

    conn.close()
    print(f"[Scheduler] Evening push reminders: {len(tasks)} tasks, {len(houses)} rents, {len(utils)} utilities")



def _generate_tasks_all_houses():
    """00:05 (ora casei) — ensure today's tasks exist for every house (so reminders/penalties have data)."""
    today = today_local()
    conn = get_db()
    house_ids = [r["id"] for r in conn.execute("SELECT id FROM houses").fetchall()]
    total = 0
    for hid in house_ids:
        total += _generate_tasks_for_house(conn, hid, today)
    conn.commit()
    conn.close()
    print(f"[Scheduler] Daily tasks generated: {total}")


def _notify_owners_late_rent():
    """09:00 (ora casei) — email owners the day after rent is due, for houses that still have unpaid tenants."""
    today = today_local()
    yesterday_iso = (today - timedelta(days=1)).isoformat()
    month_str = today.strftime("%Y-%m")
    conn = get_db()

    houses = conn.execute("""
        SELECT h.id, h.name, h.owner_id FROM houses h
        JOIN bills_config b ON b.house_id = h.id
        WHERE b.rent_due_date = ? AND b.rent_amount > 0 AND h.owner_id IS NOT NULL
    """, (yesterday_iso,)).fetchall()

    sent = 0
    for h in houses:
        owner = conn.execute("SELECT email, notify_rent FROM owners WHERE id=?", (h["owner_id"],)).fetchone()
        if not owner or not owner["notify_rent"]:
            continue
        tenants  = conn.execute("SELECT id, name FROM tenants WHERE house_id=?", (h["id"],)).fetchall()
        paid_ids = {p["tenant_id"] for p in conn.execute(
            "SELECT tenant_id FROM rent_payments WHERE house_id=? AND month=? AND status='paid'",
            (h["id"], month_str)
        ).fetchall()}
        late_names = [t["name"] for t in tenants if t["id"] not in paid_ids]
        if late_names:
            _safe_send(send_owner_late_rent_alert, owner["email"], h["name"], late_names)
            sent += 1

    conn.close()
    print(f"[Scheduler] Late rent owner alerts: {sent}")


def init_scheduler(app):
    """Create the scheduler, bind app for jobs that need app context, add cron jobs, return it."""
    global _app
    _app = app
    sched = BackgroundScheduler(timezone=config.APP_TIMEZONE)
    sched.add_job(_generate_tasks_all_houses,   "cron", hour=0,  minute=5,  id="generate_tasks")
    sched.add_job(_midnight_jobs,               "cron", hour=0,  minute=0,  id="midnight_jobs")
    sched.add_job(_send_daily_task_reminders,   "cron", hour=8,  minute=0,  id="morning_reminders")
    sched.add_job(_send_weekly_summaries,       "cron", day_of_week="sun", hour=20, minute=0, id="weekly_summary")
    sched.add_job(_cleanup_old_task_photos,     "cron", hour=3,  minute=0,  id="photo_cleanup")
    sched.add_job(_send_evening_push_reminders, "cron", hour=20, minute=0, id="evening_push")
    sched.add_job(_notify_owners_late_rent,     "cron", hour=9,  minute=0, id="late_rent_owner_alert")
    return sched
