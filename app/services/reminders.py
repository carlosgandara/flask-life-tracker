# app/services/reminders.py
from ..extensions import db
from ..models import Reminder, utc_now
from .history import record_history
from .ledger import validate_terms
from .recurrence import rule_dates


def owned_reminders(owner_id):
    return db.select(Reminder).where(
        Reminder.owner_id == owner_id, Reminder.deleted_at.is_(None),
    )


def list_reminders(owner_id, category, page):
    query = owned_reminders(owner_id).where(Reminder.schedule_end.is_(None))
    if category:
        query = query.where(Reminder.category == category)
    return db.paginate(
        query.order_by(Reminder.scheduled_date, Reminder.scheduled_time.nulls_first(), Reminder.id),
        page=page, per_page=25,
    )


def get_reminder(owner_id, reminder_id):
    return db.session.scalar(owned_reminders(owner_id).where(Reminder.id == reminder_id))


def stage_reminder(owner_id, values):
    reminder = Reminder(owner_id=owner_id, **values)
    db.session.add(reminder)
    db.session.flush()
    return reminder


def update_reminder(owner_id, reminder_id, values):
    reminder = get_reminder(owner_id, reminder_id)
    if reminder is None or not lock_schedule(reminder):
        return False
    validate_terms(reminder, values)
    old_date = reminder.scheduled_date
    new_date = values["scheduled_date"]
    original = reminder.one_time_original_date or old_date
    if old_date != new_date and values["repeat_unit"] is None:
        values = {**values, "one_time_original_date": original}
        record_history(reminder, "rescheduled", original, new_date, previous=old_date, fields=values)
    if recurrence_changed(reminder, values):
        record_history(reminder, "schedule_updated", original, new_date, previous=old_date, fields=values)
    if values["repeat_unit"] is not None:
        values = {**values, "one_time_original_date": None}
    if reminder.scheduled_date != values.get("scheduled_date") or reminder.repeat_unit != values.get("repeat_unit"):
        values = {**values, "anchor_day": None}
    return _write_reminder(owner_id, reminder_id, values)


def delete_reminder(owner_id, reminder_id):
    reminder = get_reminder(owner_id, reminder_id)
    if reminder is None or not lock_schedule(reminder):
        return False
    record_history(
        reminder, "cancelled", reminder.one_time_original_date or reminder.scheduled_date,
        reminder.scheduled_date,
    )
    return _write_reminder(owner_id, reminder_id, {"deleted_at": utc_now()})


def _write_reminder(owner_id, reminder_id, values):
    result = db.session.execute(
        db.update(Reminder)
        .where(Reminder.id == reminder_id, Reminder.owner_id == owner_id, Reminder.deleted_at.is_(None))
        .values(**values)
    )
    if result.rowcount == 1:
        db.session.commit()
        return True
    db.session.rollback()
    return False


def has_occurrence(reminder, original):
    if not reminder.repeat_unit and reminder.one_time_original_date:
        return reminder.one_time_original_date == original
    return next(rule_dates(reminder, original, original), None) is not None


def recurrence_changed(reminder, values):
    return any(getattr(reminder, field) != values[field] for field in (
        "repeat_unit", "repeat_interval", "repeat_until", "expected_cents", "obligation_cents", "currency",
    ) if field in values)


def lock_schedule(segment, original=None):
    """Serialize occurrence and schedule changes through the owner-scoped series root."""
    root_id = segment.series_id or segment.id
    result = db.session.execute(
        db.update(Reminder)
        .where(Reminder.id == root_id, Reminder.owner_id == segment.owner_id, Reminder.deleted_at.is_(None))
        .values(updated_at=utc_now())
    )
    if result.rowcount:
        db.session.refresh(segment)
        if segment.deleted_at is None and (original is None or has_occurrence(segment, original)):
            return True
    db.session.rollback()
    return False
