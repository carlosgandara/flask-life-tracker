# app/services/recurrence.py
from calendar import monthrange
from datetime import date, timedelta

REPEAT_UNITS = {"day": "Days", "week": "Weeks", "month": "Months", "year": "Years"}


def occurrence_dates(anchor, start, end, unit=None, interval=1, until=None, anchor_day=None):
    """Yield rule dates in an inclusive range without walking through past occurrences."""
    start = max(anchor, start)
    end = min(end, until) if until else end
    if start > end:
        return
    if unit is None:
        if start == anchor:
            yield anchor
        return
    if unit in ("day", "week"):
        step = interval * (7 if unit == "week" else 1)
        offset = (start - anchor).days
        first = ((offset + step - 1) // step) * step
        for days in range(first, (end - anchor).days + 1, step):
            yield anchor + timedelta(days=days)
        return

    step = interval * (12 if unit == "year" else 1)
    first_month = anchor.year * 12 + anchor.month - 1
    start_month = start.year * 12 + start.month - 1
    end_month = end.year * 12 + end.month - 1
    first = first_month + ((start_month - first_month + step - 1) // step) * step
    for ordinal in range(first, end_month + 1, step):
        year, month_index = divmod(ordinal, 12)
        month = month_index + 1
        day = min(anchor_day or anchor.day, monthrange(year, month)[1])
        candidate = date(year, month, day)
        if start <= candidate <= end:
            yield candidate


def rule_dates(reminder, start, end):
    if reminder.schedule_end:
        if reminder.schedule_end <= start:
            return
        end = min(end, reminder.schedule_end - timedelta(days=1))
    yield from occurrence_dates(
        reminder.scheduled_date, start, end, reminder.repeat_unit,
        reminder.repeat_interval, reminder.repeat_until, reminder.anchor_day,
    )
