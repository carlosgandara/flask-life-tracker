# app/services/history.py
from ..extensions import db
from ..models import HistoryEvent

EVENT_LABELS = {
    "completed": "Completed",
    "completion_reversed": "Completion undone",
    "skipped": "Skipped",
    "rescheduled": "Rescheduled",
    "occurrence_updated": "Occurrence updated",
    "schedule_updated": "Schedule updated",
    "future_updated": "Future schedule updated",
    "future_stopped": "Future occurrences stopped",
    "cancelled": "Cancelled",
    "payment_recorded": "Payment recorded",
    "payment_reversed": "Payment reversed",
    "notes_updated": "Notes updated",
    "attachment_removed": "Attachment removed",
}


def record_history(segment, kind, original, scheduled, *, previous=None, fields=None, notes=None, occurred_at=None):
    fields = fields or {}
    event = HistoryEvent(
        owner_id=segment.owner_id, reminder_id=segment.series_id or segment.id,
        kind=kind, title=fields.get("title", segment.title),
        category=fields.get("category", segment.category), original_date=original,
        scheduled_date=scheduled, previous_date=previous, notes=notes, occurred_at=occurred_at,
    )
    db.session.add(event)
    return event
