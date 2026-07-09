from datetime import date, datetime
from zoneinfo import ZoneInfo
import config

def _today_local() -> date:
    return datetime.now(ZoneInfo(config.APP_TIMEZONE)).date()

def _active(tenants: list, d: date) -> list:
    """Returns tenants who are not on vacation on the given date."""
    result = []
    for t in tenants:
        if not t.get("on_vacation"):
            result.append(t)
            continue
        until = t.get("vacation_until")
        if until and until < d.isoformat():
            result.append(t)  # vacation already ended
    return result or tenants  # fallback: if everyone is away, use full list

def get_trash_tenant(tenants: list, target_date: date = None) -> dict:
    """Round-Robin zilnic, sare chiriasii in vacanta."""
    if not tenants:
        return None
    d = target_date or _today_local()
    active = _active(tenants, d)
    day_of_year = d.timetuple().tm_yday
    idx = day_of_year % len(active)
    return active[idx]

def get_upcoming_trash(tenants: list, days: int = 5, today: date = None) -> list:
    """Urmatoarele N zile de gunoi cu responsabilul fiecareia."""
    from datetime import timedelta
    today = today or _today_local()
    result = []
    for i in range(1, days + 1):
        d = today + timedelta(days=i)
        tenant = get_trash_tenant(tenants, d)
        result.append({"date": d.strftime("%a %d %b"), "tenant": tenant})
    return result
