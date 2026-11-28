# app/services/unfinished.py
from collections import defaultdict
from datetime import date, timedelta

from ..extensions import db
from ..models import HistoryEvent
from .calendar import calendar_events, pacific_time

STATE_CHANGES = {
    "completed": ("completed", True),
    "completion_reversed": ("completed", False),
    "skipped": ("skipped", True),
    "rescheduled": ("skipped", False),
    "occurrence_updated": ("skipped", False),
}


def outstanding(owner_id, today, scheduled=None):
    """Return all currently unresolved occurrences due before the Pacific date."""
    if today == date.min:
        return []
    if scheduled is None:
        scheduled = calendar_events(owner_id, date.min, today - timedelta(days=1), today=today)
    return [
        occurrence for day in sorted(scheduled) if day < today for occurrence in scheduled[day]
        if not occurrence.skipped and occurrence.completed_at is None and not occurrence.paid_in_full
    ]


def carry_forward(owner_id, start, end, today, *, detailed=False, scheduled=None):
    end = min(end, today)
    if start > end or end == date.min:
        return {}
    if scheduled is None:
        scheduled = calendar_events(owner_id, date.min, end - timedelta(days=1), today=today)
    if not scheduled:
        return {}
    transitions = defaultdict(list)
    rows = db.session.execute(db.select(
        HistoryEvent.reminder_id, HistoryEvent.original_date, HistoryEvent.occurred_at, HistoryEvent.kind,
    ).where(
        HistoryEvent.owner_id == owner_id,
        HistoryEvent.kind.in_(STATE_CHANGES),
    ).order_by(HistoryEvent.occurred_at.asc().nulls_first(), HistoryEvent.id))
    for row in rows:
        state, value = STATE_CHANGES[row.kind]
        transitions[row.reminder_id, row.original_date].append(
            (pacific_time(row.occurred_at).date() if row.occurred_at else date.min, state, value)
        )

    added, removed = defaultdict(list), defaultdict(list)
    for day, events in scheduled.items():
        if day >= end:
            continue
        for event in events:
            if event.paid_in_full:
                continue
            key = (event.series_id, event.original_date)
            changes = transitions.get(key, ())
            # A legacy skip with no timestamp is treated as resolved throughout the view.
            if event.skipped and not changes:
                continue
            first_overdue = day + timedelta(days=1)
            opened = first_overdue
            state = {"completed": False, "skipped": False}
            for changed, flag, value in changes:
                state[flag] = value
                resolved = any(state.values())
                if resolved and opened is not None:
                    include_interval(event, opened, changed.toordinal() - 1, start, end, added, removed)
                    opened = None
                elif not resolved and opened is None:
                    opened = max(first_overdue, changed)
            if opened is not None:
                include_interval(event, opened, end.toordinal(), start, end, added, removed)

    count = 0
    active = {}
    carried = {}
    for ordinal in range(start.toordinal(), end.toordinal() + 1):
        if detailed:
            for event in removed[ordinal]:
                active.pop((event.series_id, event.original_date), None)
            for event in added[ordinal]:
                active[event.series_id, event.original_date] = event
            if active:
                carried[date.fromordinal(ordinal)] = sorted(
                    active.values(), key=lambda event: (event.scheduled_date, event.time, event.title.casefold()),
                )
        else:
            count += len(added[ordinal]) - len(removed[ordinal])
            if count:
                carried[date.fromordinal(ordinal)] = count
    return carried


def include_interval(event, opened, last, start, end, added, removed):
    first = max(opened, start).toordinal()
    last = min(last, end.toordinal())
    if first <= last:
        added[first].append(event)
        removed[last + 1].append(event)
