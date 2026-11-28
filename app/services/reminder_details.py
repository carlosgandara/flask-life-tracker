# app/services/reminder_details.py
from dataclasses import dataclass
from datetime import date

from sqlalchemy import or_

from ..extensions import db
from ..models import Attachment, HistoryEvent, OccurrenceException, Payment, Reminder, ReminderLink
from .history import record_history
from .ledger import lock_payment_root
from .reminders import has_occurrence


@dataclass(frozen=True)
class DetailScope:
    root: Reminder
    segment: Reminder
    original: date | None
    payment: Payment | None
    exception: OccurrenceException | None
    historical: HistoryEvent | None

    @property
    def scheduled(self):
        if self.payment and self.payment.scheduled_date:
            return self.payment.scheduled_date
        if self.exception and self.exception.scheduled_date:
            return self.exception.scheduled_date
        if self.historical:
            return self.historical.scheduled_date
        if self.original and self.segment.repeat_unit:
            return self.original
        return self.segment.scheduled_date

    @property
    def occurrence_note(self):
        return (self.exception.overrides or {}).get("notes") if self.exception else None

    @property
    def title(self):
        fields = (self.exception.overrides or {}) if self.exception else {}
        return fields.get("title", self.historical.title if self.historical else self.segment.title)

    def matches(self, model):
        return (model.owner_id == self.root.owner_id, model.reminder_id == self.root.id,
                model.original_date == self.original)


def get_scope(owner_id, reminder_id, original=None, payment_id=None):
    root = db.session.scalar(db.select(Reminder).where(
        Reminder.id == reminder_id, Reminder.owner_id == owner_id, Reminder.series_id.is_(None),
    ))
    if root is None:
        return None
    payment = None
    if payment_id is not None:
        payment = db.session.scalar(db.select(Payment).where(
            Payment.id == payment_id, Payment.owner_id == owner_id, Payment.reminder_id == reminder_id,
        ))
        if payment is None:
            return None
        original = payment.original_date
    if original is None:
        return DetailScope(root, root, None, payment, None, None)

    segments = db.session.scalars(db.select(Reminder).where(
        Reminder.owner_id == owner_id, or_(Reminder.id == root.id, Reminder.series_id == root.id),
    ).order_by(Reminder.deleted_at.asc().nulls_first(), Reminder.id.desc()))
    segment = next((item for item in segments if has_occurrence(item, original)), None)
    exception = db.session.get(OccurrenceException, (root.id, original))
    historical = None
    if segment is None:
        historical = db.session.scalar(db.select(HistoryEvent).where(
            HistoryEvent.owner_id == owner_id, HistoryEvent.reminder_id == root.id,
            HistoryEvent.original_date == original,
        ).order_by(HistoryEvent.id.desc()).limit(1))
        has_details = any(db.session.scalar(db.select(model.id).where(
            model.owner_id == owner_id, model.reminder_id == root.id, model.original_date == original,
        ).limit(1)) is not None for model in (Attachment, ReminderLink))
        if not (payment or exception or historical or has_details):
            return None
    return DetailScope(root, segment or root, original, payment, exception, historical)


def update_notes(scope, note):
    root = lock_payment_root(scope.root.owner_id, scope.root.id)
    if root is None:
        return False
    db.session.refresh(root)
    if scope.original is None:
        if scope.root.notes == note:
            db.session.rollback()
            return True
        db.session.execute(db.update(Reminder).where(
            Reminder.owner_id == scope.root.owner_id,
            or_(Reminder.id == scope.root.id, Reminder.series_id == scope.root.id),
        ).where(or_(Reminder.id == scope.root.id, Reminder.deleted_at.is_(None))).values(notes=note))
    else:
        exception = db.session.get(OccurrenceException, (scope.root.id, scope.original), populate_existing=True)
        overrides = dict(exception.overrides or {}) if exception else {}
        if overrides.get("notes") == note:
            db.session.rollback()
            return True
        if exception is None:
            exception = OccurrenceException(reminder_id=scope.root.id, original_date=scope.original)
            db.session.add(exception)
        if note:
            overrides["notes"] = note
        else:
            overrides.pop("notes", None)
        exception.overrides = overrides or None
    record_history(scope.root, "notes_updated", scope.original or scope.root.scheduled_date,
                   scope.scheduled, fields={"title": scope.title}, notes=note)
    db.session.commit()
    return True


def attachment_query(scope):
    query = db.select(Attachment).where(
        Attachment.owner_id == scope.root.owner_id, Attachment.reminder_id == scope.root.id,
    )
    if scope.payment:
        query = query.where(Attachment.payment_id == scope.payment.id)
    elif scope.original:
        query = query.where(or_(
            Attachment.original_date == scope.original,
            db.and_(Attachment.original_date.is_(None), Attachment.payment_id.is_(None)),
        ))
    else:
        query = query.where(Attachment.original_date.is_(None))
    return query.order_by(Attachment.id.desc())


def stage_uploads(scope, uploads, description, storage):
    for upload in uploads:
        attachment = Attachment(
            owner_id=scope.root.owner_id, reminder_id=scope.root.id, original_date=scope.original,
            payment_id=scope.payment.id if scope.payment else None, filename=upload.filename,
            content_type=upload.content_type, size_bytes=len(upload.data), description=description,
        )
        db.session.add(attachment)
        db.session.flush()
        storage.put(attachment.id, upload.data)


def remove_attachment(attachment, storage):
    root = lock_payment_root(attachment.owner_id, attachment.reminder_id)
    if root is None:
        return False
    attachment = db.session.get(Attachment, attachment.id, populate_existing=True)
    if attachment is None:
        db.session.rollback()
        return False
    scope = get_scope(attachment.owner_id, attachment.reminder_id, attachment.original_date, attachment.payment_id)
    original = attachment.original_date or root.scheduled_date
    record_history(root, "attachment_removed", original, scope.scheduled if scope else original)
    storage.delete(attachment.id)
    db.session.delete(attachment)
    db.session.commit()
    return True
