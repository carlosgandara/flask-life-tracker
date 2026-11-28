# app/services/monthly_finances.py
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from calendar import monthrange

from ..extensions import db
from ..models import Payment
from .calendar import PACIFIC, calendar_events
from .ledger import signed_amount


@dataclass
class MonthlyAmounts:
    expected: int = 0
    actual: int = 0
    outstanding: int = 0
    installments: int = 0


def utc_month_start(day):
    return datetime.combine(day, time.min, PACIFIC).astimezone(UTC).replace(tzinfo=None)


def monthly_summary(owner_id, anchor, today, plans, scheduled=None):
    first = anchor.replace(day=1)
    last = date(anchor.year, anchor.month, monthrange(anchor.year, anchor.month)[1])
    amounts = defaultdict(MonthlyAmounts)
    display = calendar_events(owner_id, first, last, today=today) if scheduled is None else scheduled
    included = set()
    for day, occurrences in display.items():
        if not first <= day <= last:
            continue
        for event in occurrences:
            if event.skipped or event.scheduled_expected_cents is None:
                continue
            if event.first_payment_scheduled and not first <= event.first_payment_scheduled <= last:
                continue
            key = (event.series_id, event.original_date)
            if key in included:
                continue
            included.add(key)
            bucket = amounts[event.currency]
            bucket.expected += event.scheduled_expected_cents
            if not event.paid_in_full:
                bucket.outstanding += max(0, event.expected_cents - event.paid_cents)

    # A cancelled or moved occurrence can still have a payment snapshot for this month.
    first_payment = db.select(db.func.min(Payment.id)).where(
        Payment.owner_id == owner_id, Payment.original_date.is_not(None), Payment.reverses_id.is_(None),
    ).group_by(Payment.reminder_id, Payment.original_date)
    snapshots = db.session.scalars(db.select(Payment).where(
        Payment.id.in_(first_payment), Payment.scheduled_date.between(first, last),
    ))
    for row in snapshots:
        if (row.reminder_id, row.original_date) not in included and row.expected_cents is not None:
            amounts[row.currency].expected += row.expected_cents

    activity = db.select(Payment.currency, db.func.sum(signed_amount())).where(
        Payment.owner_id == owner_id, Payment.paid_at >= utc_month_start(first),
    )
    if last != date.max:
        activity = activity.where(Payment.paid_at < utc_month_start(last + timedelta(days=1)))
    for currency, paid in db.session.execute(activity.group_by(Payment.currency)):
        amounts[currency].actual = int(paid)
    for plan in plans:
        amounts[plan.balance.currency].installments += plan.balance.remaining
    return sorted(amounts.items())
