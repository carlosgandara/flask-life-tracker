# app/services/payments.py
from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import OccurrenceCompletion, Payment
from .completion import stage_completion
from .ledger import (
    PaymentError, balances, existing_payment, lock_payment_root, root_reminder, stage_payment, stage_reversal,
)
from .reminders import lock_schedule
from .series import get_exception


def record_payment(segment, original, amount, key, notes, finish=False):
    try:
        _record(segment, original, amount, key, notes, finish)
        db.session.commit()
    except PaymentError:
        db.session.rollback()
        raise
    except IntegrityError as error:
        db.session.rollback()
        raise PaymentError("This submission conflicted with an existing payment. Review the history before retrying.") from error


def _record(segment, original, amount, key, notes, finish):
    if not lock_schedule(segment, original):
        raise PaymentError("This occurrence is no longer available.")
    root = root_reminder(segment)
    if root is not segment:
        db.session.refresh(root)
    prior = existing_payment(root.owner_id, key)
    if prior:
        if (prior.reminder_id, prior.original_date, prior.amount_cents, prior.notes, bool(prior.completion_event_id)) == (
            root.id, original, amount, notes, finish,
        ):
            return
        raise PaymentError("This submission was already used for a different payment.")
    if not segment.expected_cents or (original is None and root.obligation_cents is None):
        raise PaymentError("This reminder does not accept payments in this context.")
    exception = get_exception(segment, original) if segment.repeat_unit and original else None
    if exception and exception.skipped:
        raise PaymentError("A skipped occurrence cannot accept a payment.")
    balance = balances(root.owner_id, {root.id: root})[root.id]
    expected = segment.expected_cents
    if balance.remaining is not None:
        if amount > balance.remaining:
            raise PaymentError("Payment exceeds the remaining obligation.")
        expected = min(expected, balance.remaining)
    completed = None
    if finish:
        if not original or db.session.get(OccurrenceCompletion, (root.id, original)):
            raise PaymentError("This occurrence is already completed or unavailable for completion.")
        completed = stage_completion(segment, original, None, exception)
    scheduled = None
    if original:
        scheduled = (exception.scheduled_date if exception else None) or (
            original if segment.repeat_unit else segment.scheduled_date
        )
    stage_payment(
        segment, root, original, scheduled, amount, expected, key, notes, completed,
        exception.overrides if exception else None,
    )


def reverse_payment(owner_id, payment_id):
    payment = db.session.scalar(db.select(Payment).where(
        Payment.id == payment_id, Payment.owner_id == owner_id, Payment.reverses_id.is_(None),
    ))
    if payment is None:
        return False
    root = lock_payment_root(owner_id, payment.reminder_id)
    if root is None:
        return False
    stage_reversal(root, payment)
    db.session.commit()
    return True
