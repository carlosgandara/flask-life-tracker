# app/services/series.py
from sqlalchemy import or_

from ..extensions import db
from ..models import OccurrenceCompletion, OccurrenceException, Reminder, utc_now
from .history import record_history
from .ledger import root_reminder, validate_terms
from .reminders import lock_schedule, owned_reminders


def get_exception(segment, original):
    return db.session.get(OccurrenceException, (segment.series_id or segment.id, original))


def change_occurrence(segment, original, values=None):
    if not lock_schedule(segment, original):
        return False
    record = get_exception(segment, original)
    previous = (record.scheduled_date if record else None) or original
    completion = db.session.get(OccurrenceCompletion, (segment.series_id or segment.id, original))
    if completion and values is None:
        db.session.rollback()
        return False
    if values is None and record and record.skipped:
        db.session.rollback()
        return True
    if record is None:
        record = OccurrenceException(reminder_id=segment.series_id or segment.id, original_date=original)
        db.session.add(record)
    if values is None:
        record.skipped = True
        record_history(segment, "skipped", original, previous, fields=record.overrides)
    else:
        fields = dict(values)
        scheduled_time = fields["scheduled_time"]
        fields["scheduled_time"] = scheduled_time.strftime("%H:%M") if scheduled_time else ""
        scheduled = fields.pop("scheduled_date")
        record.scheduled_date = scheduled if scheduled != original else None
        record.overrides = fields
        record.skipped = False
        kind = "rescheduled" if scheduled != previous else "occurrence_updated"
        record_history(segment, kind, original, scheduled, previous=previous, fields=fields)
    db.session.commit()
    return True


def schedules_in_series(segment):
    root_id = segment.series_id or segment.id
    return list(db.session.scalars(owned_reminders(segment.owner_id).where(
        or_(Reminder.id == root_id, Reminder.series_id == root_id),
    )))


def change_future(segment, original, values=None):
    if not lock_schedule(segment, original):
        return False
    root_id = segment.series_id or segment.id
    for candidate in schedules_in_series(segment):
        if candidate.id != segment.id and candidate.scheduled_date >= original:
            candidate.deleted_at = utc_now()
    segment.schedule_end = original
    if values is not None:
        values = dict(values)
        root = root_reminder(segment)
        validate_terms(root, values)
        if "currency" in values:
            root.currency = values.pop("currency")
            root.obligation_cents = values.pop("obligation_cents")
        values.setdefault("expected_cents", segment.expected_cents)
        anchor_day = None
        if values["scheduled_date"] == original and values["repeat_unit"] == segment.repeat_unit:
            anchor_day = segment.anchor_day or segment.scheduled_date.day
        db.session.add(Reminder(
            owner_id=segment.owner_id, series_id=root_id, anchor_day=anchor_day, **values,
        ))
    record_history(
        segment, "future_updated" if values else "future_stopped", original,
        values["scheduled_date"] if values else original, previous=original, fields=values,
    )
    db.session.commit()
    return True


def change_series(segment, values=None, displayed_date=None):
    if not lock_schedule(segment):
        return False
    root_id = segment.series_id or segment.id
    if values is not None:
        validate_terms(root_reminder(segment), values)
    for candidate in schedules_in_series(segment):
        if candidate.id == root_id:
            old_date = candidate.scheduled_date
            new_date = values["scheduled_date"] if values and values["scheduled_date"] != displayed_date else old_date
            record_history(
                candidate, "schedule_updated" if values else "cancelled",
                candidate.one_time_original_date or old_date, new_date, previous=old_date, fields=values,
            )
        if values is None or candidate.id != root_id:
            candidate.deleted_at = utc_now()
        else:
            candidate.schedule_end = None
            if values["scheduled_date"] == displayed_date:
                values = {**values, "scheduled_date": candidate.scheduled_date}
            if candidate.scheduled_date != values["scheduled_date"] or candidate.repeat_unit != values["repeat_unit"]:
                candidate.anchor_day = None
            if values["repeat_unit"] is not None:
                candidate.one_time_original_date = None
            for field, value in values.items():
                setattr(candidate, field, value)
    db.session.commit()
    return True
