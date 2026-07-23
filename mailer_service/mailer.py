import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import config


def _send(subject: str, body: str, recipients):
    """Internal helper — sends a plain-text email to one or more recipients."""
    if not config.SMTP_USER:
        print(f"[Mailer] SMTP not configured. Subject: {subject}")
        return False
    if isinstance(recipients, str):
        recipients = [recipients]
    try:
        msg = MIMEMultipart()
        msg["From"] = config.SMTP_FROM
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "plain"))
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT) as server:
            server.ehlo()
            server.starttls()
            server.login(config.SMTP_USER, config.SMTP_PASS)
            for email in recipients:
                msg["To"] = email
                server.sendmail(config.SMTP_FROM, email, msg.as_string())
                del msg["To"]
        return True
    except Exception as e:
        print(f"[Mailer] Error: {e}")
        return False

def send_bulk_complaint_email(recipients: list, house_name: str):
    """
    Trimite email de urgenta la TOTI chiriasii din casa.
    Identitatea expeditorului ramane 100% anonima.
    recipients = lista de emailuri
    """
    if not recipients or not config.SMTP_USER:
        print("SMTP not configured or no recipients.")
        return False

    subject = "🚨 NEED TO TAKE ACTION IMMEDIATELY!"
    body = f"""
Hello,

An anonymous complaint has been submitted for your house: {house_name}

Someone in your house has reported an issue that requires IMMEDIATE attention.
Please check the House Harmony app for details and take action now.

This message was sent anonymously. The identity of the reporter is fully protected.

— House Harmony
"""
    try:
        msg = MIMEMultipart()
        msg["From"]    = config.SMTP_FROM
        msg["Subject"] = subject
        msg["To"]      = "housemates"
        msg.attach(MIMEText(body, "plain"))

        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT) as server:
            server.ehlo()
            server.starttls()
            server.login(config.SMTP_USER, config.SMTP_PASS)
            for email in recipients:
                msg.replace_header("To", email)
                server.sendmail(config.SMTP_FROM, email, msg.as_string())

        print(f"Bulk email sent to {len(recipients)} recipients.")
        return True
    except Exception as e:
        print(f"Email error: {e}")
        return False

def send_rent_update_email(recipients: list, house_name: str, new_amount: float, per_person: float):
    if not recipients or not config.SMTP_USER:
        print(f"SMTP not configured. Rent updated to {new_amount}.")
        return False
    subject = f"🏠 Rent updated — {house_name}"
    body = f"""Hello,

The monthly rent for {house_name} has been updated.

New rent: €{new_amount:.2f}/month
Your share: €{per_person:.2f}/month

Please check the House Harmony app for details.

— House Harmony
"""
    try:
        msg = MIMEMultipart()
        msg["From"]    = config.SMTP_FROM
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "plain"))
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT) as server:
            server.ehlo(); server.starttls()
            server.login(config.SMTP_USER, config.SMTP_PASS)
            for email in recipients:
                msg["To"] = email
                server.sendmail(config.SMTP_FROM, email, msg.as_string())
                del msg["To"]
        return True
    except Exception as e:
        print(f"Rent email error: {e}")
        return False


# ── NEW AUTOMATED EMAILS ─────────────────────────────────

def send_password_reset_email(to_email: str, name: str, reset_url: str):
    """Sent when a user requests a password reset. Link is single-use and expires in 1 hour."""
    return _send(
        subject="Reset your House Harmony password",
        body=f"""Hi {name or 'there'},

We received a request to reset your House Harmony password.

Click the link below to choose a new one (it expires in 1 hour and can be used once):

{reset_url}

If you didn't request this, you can safely ignore this email — your password won't change.

— House Harmony
""",
        recipients=to_email
    )


def send_welcome_email(to_email: str, name: str, house_name: str):
    """Sent when a new tenant accepts an invitation and joins the house."""
    return _send(
        subject=f"Welcome to {house_name} on House Harmony! 🏠",
        body=f"""Hi {name},

Welcome to {house_name}! You've successfully joined House Harmony.

Here's what you can do in the app:
  • View your cleaning schedule and trash rotation
  • Track your XP score on the leaderboard
  • Split bills and log common expenses
  • Chat with your housemates
  • Submit anonymous complaints

Open the app to get started: {config.APP_URL}/dashboard

— House Harmony
""",
        recipients=to_email
    )


def send_task_reminder_email(to_email: str, name: str, task: str, house_name: str):
    """Sent at 08:00 on the day a task is due."""
    return _send(
        subject=f"⏰ Reminder: your task today — {task}",
        body=f"""Hi {name},

Just a reminder that today is your turn for: {task}

House: {house_name}

Please complete your task before the end of the day and confirm it in the app.
Missing tasks results in a -20 XP penalty.

— House Harmony
""",
        recipients=to_email
    )


def send_task_missed_email(to_email: str, name: str, task: str, house_name: str):
    """Sent at midnight when a task was not confirmed."""
    return _send(
        subject=f"❌ Missed task — {task}",
        body=f"""Hi {name},

You missed your scheduled task: {task}
House: {house_name}

A penalty of -20 XP has been applied to your score.

If you believe this is a mistake, contact your house admin.

— House Harmony
""",
        recipients=to_email
    )


def send_complaint_received_email(to_email: str, name: str, house_name: str):
    """Sent to the person a complaint was filed against (identity of reporter stays anonymous)."""
    return _send(
        subject=f"⚠️ You have received a complaint — {house_name}",
        body=f"""Hi {name},

An anonymous complaint has been filed regarding your house duties in {house_name}.

Please check the House Harmony app for details and resolve the issue as soon as possible.

This message is sent anonymously. The identity of the reporter is fully protected.

— House Harmony
""",
        recipients=to_email
    )


def send_weekly_summary_email(to_email: str, name: str, house_name: str,
                               tasks_done: int, tasks_total: int,
                               xp: int, rank: int, total_tenants: int):
    """Sent every Sunday evening with a summary of the week."""
    rate = round((tasks_done / tasks_total * 100) if tasks_total else 0)
    return _send(
        subject=f"📊 Your weekly summary — {house_name}",
        body=f"""Hi {name},

Here's your House Harmony summary for this week:

  ✅ Tasks completed: {tasks_done} / {tasks_total} ({rate}%)
  ⭐ Current XP:     {xp} XP
  🏆 Your rank:      #{rank} out of {total_tenants}

{'Great job this week! Keep it up.' if rate >= 80 else 'You can do better next week — stay on top of your tasks!'}

See the full leaderboard in the app.

— House Harmony
""",
        recipients=to_email
    )


def send_xp_penalty_email(to_email: str, name: str, house_name: str, penalty: int, reason: str):
    """Sent when admin manually applies an XP penalty."""
    return _send(
        subject=f"⚠️ XP penalty applied — {house_name}",
        body=f"""Hi {name},

Your house admin has applied an XP penalty to your account.

  House:   {house_name}
  Penalty: -{penalty} XP
  Reason:  {reason}

Check the app for more details.

— House Harmony
""",
        recipients=to_email
    )


def send_owner_complaint_alert(to_email: str, house_name: str):
    """Sent to the owner when a tenant submits a new complaint for one of their houses."""
    return _send(
        subject=f"New complaint — {house_name}",
        body=f"""Hi,

A tenant just submitted a new anonymous complaint for {house_name}.

Open the Owner Console to review and resolve it.

— House Harmony
""",
        recipients=to_email
    )


def send_owner_ticket_alert(to_email: str, house_name: str, title: str):
    """Sent to the owner when a tenant reports a new maintenance issue."""
    return _send(
        subject=f"New maintenance report — {house_name}",
        body=f"""Hi,

A tenant reported a maintenance issue at {house_name}:

  "{title}"

Open the Owner Console → Maintenance to see details and update its status.

— House Harmony
""",
        recipients=to_email
    )


def send_owner_late_rent_alert(to_email: str, house_name: str, late_names: list):
    """Sent to the owner once rent becomes overdue for one or more tenants."""
    names = ", ".join(late_names)
    return _send(
        subject=f"Rent overdue — {house_name}",
        body=f"""Hi,

Rent is now overdue at {house_name} for: {names}

Open the Owner Console → Chirii & plăți to review and send a reminder.

— House Harmony
""",
        recipients=to_email
    )
