from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import config


def _today_local() -> date:
    return datetime.now(ZoneInfo(config.APP_TIMEZONE)).date()


def get_week_number(d: date = None) -> int:
    d = d or _today_local()
    return d.isocalendar()[1]


def get_cleaning_deadline(d: date = None) -> str:
    d = d or _today_local()
    days_until_sunday = (6 - d.weekday()) % 7
    if days_until_sunday == 0:
        days_until_sunday = 7
    deadline = d + timedelta(days=days_until_sunday)
    return deadline.strftime("%A %d %B")


def _active_tenants(tenants: list, today_str: str) -> list:
    active = []
    for t in tenants:
        if not t.get("on_vacation"):
            active.append(t)
        else:
            until = t.get("vacation_until")
            if until and until < today_str:
                active.append(t)
    return active or tenants


def get_zone_assignments(tenants: list, zones: list, week: int) -> list:
    """
    Distribute zones (ordered by position) to tenants in consecutive blocks.
    - Each week the zone list shifts so everyone gets different zones.
    - When zones don't divide evenly, the extra zone rotates between tenants weekly.
    Returns: [{tenant, zones: [name, ...]}]
    """
    if not tenants or not zones:
        return []

    n = len(tenants)
    z = len(zones)
    base = z // n
    extra = z % n  # how many tenants get base+1 zones this week

    # Rotate which tenant(s) get the extra zone(s)
    size_shift = week % n
    base_sizes = [(base + 1) if i < extra else base for i in range(n)]
    sizes = base_sizes[size_shift:] + base_sizes[:size_shift]

    # Shift the zone list by 1 position per week (wraps around)
    zone_shift = week % z
    rotated = zones[zone_shift:] + zones[:zone_shift]

    assignments = []
    ptr = 0
    for i, tenant in enumerate(tenants):
        count = sizes[i]
        assigned_zones = rotated[ptr:ptr + count]
        assignments.append({
            "tenant": tenant,
            "zones": [zone["name"] if isinstance(zone, dict) else zone for zone in assigned_zones]
        })
        ptr += count

    return assignments


def get_cleaning_assignments(tenants: list, d: date = None, zones: list = None) -> list:
    """
    Legacy-compatible wrapper.
    If zones provided: use zone-based assignment (new system).
    If no zones: fall back to generic hardcoded tasks.
    Returns: [{tenant, task: str}]
    """
    d = d or _today_local()
    week = get_week_number(d)
    active = _active_tenants(tenants, d.isoformat())

    if zones:
        zone_assignments = get_zone_assignments(active, zones, week)
        result = []
        for a in zone_assignments:
            zone_list = a["zones"]
            if not zone_list:
                continue
            # Join multiple zones into one task description
            task_desc = " + ".join(zone_list)
            result.append({"tenant": a["tenant"], "task": task_desc})
        return result

    # Fallback: generic tasks
    FALLBACK_TASKS = ["Bathroom", "Kitchen", "Living room", "Hallway", "Common areas"]
    n = len(active)
    assignments = []
    for i, tenant in enumerate(active):
        task_idx = (i + week) % len(FALLBACK_TASKS)
        assignments.append({"tenant": tenant, "task": FALLBACK_TASKS[task_idx]})
    return assignments
