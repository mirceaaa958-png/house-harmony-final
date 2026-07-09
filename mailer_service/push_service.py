import json
from pywebpush import webpush, WebPushException
import config


def send_push(conn, subscription_row, title: str, body: str, url: str = "/dashboard"):
    """Sends a single push notification. Deletes the subscription if it's expired/invalid."""
    if not config.VAPID_PRIVATE_KEY:
        print(f"[Push] VAPID keys not configured. Title: {title}")
        return False
    try:
        webpush(
            subscription_info={
                "endpoint": subscription_row["endpoint"],
                "keys": {
                    "p256dh": subscription_row["p256dh"],
                    "auth": subscription_row["auth"],
                },
            },
            data=json.dumps({"title": title, "body": body, "url": url}),
            vapid_private_key=config.VAPID_PRIVATE_KEY,
            vapid_claims={"sub": config.VAPID_SUBJECT},
        )
        return True
    except WebPushException as e:
        status = getattr(e.response, "status_code", None)
        if status in (404, 410):
            conn.execute("DELETE FROM push_subscriptions WHERE endpoint=?", (subscription_row["endpoint"],))
            conn.commit()
        print(f"[Push] Error: {e}")
        return False


def send_push_to_tenant(conn, tenant_id: int, title: str, body: str, url: str = "/dashboard"):
    subs = conn.execute("SELECT * FROM push_subscriptions WHERE tenant_id=?", (tenant_id,)).fetchall()
    for sub in subs:
        send_push(conn, sub, title, body, url)


def send_push_to_house(conn, house_id: int, title: str, body: str, url: str = "/dashboard", exclude_tenant_id: int = None):
    tenant_ids = [t["id"] for t in conn.execute(
        "SELECT id FROM tenants WHERE house_id=?", (house_id,)).fetchall()
        if t["id"] != exclude_tenant_id]
    for tenant_id in tenant_ids:
        send_push_to_tenant(conn, tenant_id, title, body, url)
