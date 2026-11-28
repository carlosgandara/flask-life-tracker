# app/services/completion.py
from ..extensions import db
from ..models import HistoryEvent, OccurrenceCompletion, Payment, utc_now
from .history import record_history
from .ledger import lock_payment_root, stage_reversal
from .reminders import lock_schedule
from .series import get_exception


def complete(segment, original, notes):
    if not lock_schedule(segment, original):
        return False
    if db.session.get(OccurrenceCompletion, (segment.series_id or segment.id, original)):
        db.session.rollback()
        return True
    exception = get_exception(segment, original) if segment.repeat_unit else None
    if exception and exception.skipped:
        db.session.rollback()
        return False
    stage_completion(segment, original, notes, exception)
    db.session.commit()
    return True


def stage_completion(segment, original, notes, exception):
    root_id = segment.series_id or segment.id
    scheduled = (exception.scheduled_date if exception else None) or (
        original if segment.repeat_unit else segment.scheduled_date
    )
    completed_at = utc_now()
    event = record_history(
        segment, "completed", original, scheduled, fields=exception.overrides if exception else None,
        notes=notes, occurred_at=completed_at,
    )
    db.session.flush()
    db.session.add(OccurrenceCompletion(
        reminder_id=root_id, original_date=original, owner_id=segment.owner_id,
        scheduled_date=scheduled, completed_at=completed_at, event_id=event.id,
    ))
    return event


def undo_completion(owner_id, reminder_id, original, expected_event):
    root = lock_payment_root(owner_id, reminder_id)
    if root is None:
        return False
    # The original schedule may have been cancelled since the completion was recorded.
    current = db.session.get(OccurrenceCompletion, (root.id, original))
    if current and current.owner_id == owner_id and current.event_id == expected_event:
        completed = db.session.get(HistoryEvent, current.event_id)
        linked = db.session.scalar(db.select(Payment).where(
            Payment.owner_id == owner_id, Payment.completion_event_id == current.event_id,
        ))
        if linked:
            stage_reversal(root, linked)
        record_history(
            root, "completion_reversed", original, current.scheduled_date,
            fields={"title": completed.title, "category": completed.category} if completed else None,
        )
        db.session.delete(current)
        db.session.commit()
    else:
        db.session.rollback()
    return True
