# app/services/ledger.py
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import case

from ..extensions import db
from ..models import HistoryEvent, Payment, Reminder, utc_now
from .history import record_history


class PaymentError(ValueError):
    pass


@dataclass(frozen=True)
class Balance:
    total: int | None
    paid: int
    currency: str
    last_payment_at: datetime | None = None

    @property
    def remaining(self):
        return None if self.total is None else self.total - self.paid

    def installments(self, expected):
        return None if self.remaining is None or not expected else (self.remaining + expected - 1) // expected


def signed_amount():
    return case((Payment.reverses_id.is_(None), Payment.amount_cents), else_=-Payment.amount_cents)


def balances(owner_id, roots):
    if not roots:
        return {}
    totals = {
        key: (int(paid), last)
        for key, paid, last in db.session.execute(db.select(
            Payment.reminder_id, db.func.sum(signed_amount()), db.func.max(Payment.paid_at),
        ).where(Payment.owner_id == owner_id, Payment.reminder_id.in_(roots)).group_by(Payment.reminder_id))
    }
    result = {}
    for key, root in roots.items():
        paid, last = totals.get(key, (0, None))
        result[key] = Balance(root.obligation_cents, paid, root.currency, last)
    return result


def root_reminder(segment):
    return db.session.get(Reminder, segment.series_id) if segment.series_id else segment


def lock_payment_root(owner_id, reminder_id):
    criteria = (Reminder.id == reminder_id, Reminder.owner_id == owner_id, Reminder.series_id.is_(None))
    locked = db.session.execute(db.update(Reminder).where(*criteria).values(updated_at=utc_now()))
    if locked.rowcount == 1:
        return db.session.get(Reminder, reminder_id)
    db.session.rollback()
    return None


def validate_terms(root, values):
    if "currency" not in values:
        return
    if root.currency != values["currency"] and db.session.scalar(db.select(Payment.id).where(
        Payment.owner_id == root.owner_id, Payment.reminder_id == root.id,
    ).limit(1)):
        raise PaymentError("Currency cannot change after a payment has been recorded.")
    total = values["obligation_cents"]
    if total is not None and total < balances(root.owner_id, {root.id: root})[root.id].paid:
        raise PaymentError("Total obligation cannot be smaller than payments already recorded.")


def existing_payment(owner_id, key):
    return db.session.scalar(db.select(Payment).where(Payment.owner_id == owner_id, Payment.idempotency_key == key))


def stage_payment(segment, root, original, scheduled, amount, expected, key, notes, completion=None, fields=None):
    now = utc_now()
    event = record_history(
        segment, "payment_recorded", original or segment.scheduled_date,
        scheduled or segment.scheduled_date, fields=fields, notes=notes, occurred_at=now,
    )
    db.session.flush()
    db.session.add(Payment(
        owner_id=root.owner_id, reminder_id=root.id, original_date=original, scheduled_date=scheduled,
        amount_cents=amount, expected_cents=expected, obligation_cents=root.obligation_cents,
        currency=root.currency, paid_at=now, notes=notes,
        idempotency_key=key, completion_event_id=completion.id if completion else None, event_id=event.id,
    ))


def stage_reversal(root, payment):
    reversal = db.session.scalar(db.select(Payment.id).where(Payment.reverses_id == payment.id))
    if reversal:
        return
    snapshot = db.session.get(HistoryEvent, payment.event_id)
    now = utc_now()
    event = record_history(
        root, "payment_reversed", snapshot.original_date, snapshot.scheduled_date,
        fields={"title": snapshot.title, "category": snapshot.category}, occurred_at=now,
    )
    db.session.flush()
    db.session.add(Payment(
        owner_id=payment.owner_id, reminder_id=payment.reminder_id,
        original_date=payment.original_date, scheduled_date=payment.scheduled_date,
        amount_cents=payment.amount_cents, expected_cents=payment.expected_cents,
        obligation_cents=root.obligation_cents, currency=payment.currency,
        paid_at=now, idempotency_key=f"reversal:{payment.id}", reverses_id=payment.id, event_id=event.id,
    ))
