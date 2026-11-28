# app/services/dashboard.py
from calendar import monthrange
from datetime import date, timedelta

from .calendar import calendar_events
from .unfinished import outstanding

UPCOMING_DAYS = 14
PAGE_SIZE = 15


def dashboard_schedule(owner_id, now, start, end):
    today = now.date()
    upcoming_through = today + timedelta(days=min(UPCOMING_DAYS, (date.max - today).days))
    month_end = today.replace(day=monthrange(today.year, today.month)[1])
    through = max(upcoming_through, month_end)
    if start <= through:
        scheduled = calendar_events(owner_id, date.min, max(end, through), today=today)
    else:
        scheduled = calendar_events(owner_id, date.min, through, today=today)
        scheduled.update(calendar_events(owner_id, start, end, today=today))
    upcoming = [
        event for day in sorted(scheduled) if today < day <= upcoming_through
        for event in scheduled[day]
        if not (event.skipped or event.completed_at or event.paid_in_full)
    ]
    return scheduled, outstanding(owner_id, now, scheduled), upcoming


def page_items(items, page, size=PAGE_SIZE):
    start = (page - 1) * size
    return items[start:start + size], start + size < len(items)
