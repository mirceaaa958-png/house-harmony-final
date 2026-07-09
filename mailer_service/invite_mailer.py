import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import config

def send_invite_email(to_email: str, to_name: str, house_name: str, invite_token: str, base_url: str = "http://localhost:5000"):
    """
    Trimite link unic de invitatie unui colocatar.
    Link-ul expira in 72h.
    """
    if not config.SMTP_USER:
        print(f"⚠ SMTP not configured. Invite link: {base_url}/invite/{invite_token}")
        return False

    invite_url = f"{base_url}/invite/{invite_token}"
    subject = f"You're invited to join {house_name} on House Harmony"
    body = f"""
Hi {to_name},

You have been invited to join {house_name} on House Harmony — the app that manages cleaning schedules and house rules.

Click the link below to accept your invitation:

{invite_url}

⚠ This link expires in 72 hours.

Before joining, you will be asked to read and accept the Privacy Policy.
Your data will only be used to manage house tasks and schedules.

If you did not expect this invitation, please ignore this email.

— House Harmony
"""
    try:
        msg = MIMEMultipart()
        msg["From"]    = config.SMTP_FROM
        msg["To"]      = to_email
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "plain"))

        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT) as server:
            server.ehlo()
            server.starttls()
            server.login(config.SMTP_USER, config.SMTP_PASS)
            server.sendmail(config.SMTP_FROM, to_email, msg.as_string())

        print(f"✅ Invite sent to {to_email}")
        return True
    except Exception as e:
        print(f"❌ Invite email error: {e}")
        return False
