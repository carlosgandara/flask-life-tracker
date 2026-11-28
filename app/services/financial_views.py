# app/services/financial_views.py
from dataclasses import dataclass
from datetime import date

from sqlalchemy import case

from ..extensions import db
from ..models import Payment, Reminder
from .ledger import Balance, balances, signed_amount


@dataclass(frozen=True)
class OccurrencePayment:
    expected: int | None
    paid: int
    currency: str
    scheduled: date | None


def occurrence_payments(owner_id, root_ids, original=None):
    if not root_ids:
        return {}
    query = db.select(
        Payment.reminder_id, Payment.original_date,
        db.func.sum(signed_amount()).label("paid"),
        db.func.min(case((Payment.reverses_id.is_(None), Payment.id))).label("first_id"),
    ).where(
        Payment.owner_id == owner_id, Payment.reminder_id.in_(root_ids), Payment.original_date.is_not(None),
    )
    if original is not None:
        query = query.where(Payment.original_date == original)
    groups = query.group_by(Payment.reminder_id, Payment.original_date).subquery()
    return {
        (series_id, original): OccurrencePayment(expected, int(paid), currency, scheduled)
        for series_id, original, expected, paid, currency, scheduled in db.session.execute(db.select(
            groups.c.reminder_id, groups.c.original_date, Payment.expected_cents, groups.c.paid,
            Payment.currency, Payment.scheduled_date,
        ).join(Payment, Payment.id == groups.c.first_id))
    }


def balances_after_payments(owner_id, payments):
    limited = {row.id: row.reminder_id for row in payments if row.obligation_cents is not None}
    if not limited:
        return {}
    running = db.select(
        Payment.id, (Payment.obligation_cents - db.func.sum(signed_amount()).over(
            partition_by=Payment.reminder_id, order_by=Payment.id,
        )).label("remaining"),
    ).where(Payment.owner_id == owner_id, Payment.reminder_id.in_(set(limited.values()))).subquery()
    return {key: int(remaining) for key, remaining in db.session.execute(db.select(
        running.c.id, running.c.remaining,
    ).where(running.c.id.in_(limited)))}


@dataclass(frozen=True)
class PlanView:
    reminder_id: int
    series_id: int
    title: str
    expected: int | None
    balance: Balance

    @property
    def estimated(self):
        return self.balance.installments(self.expected)

    @property
    def progress_hundredths(self):
        return (10000 * self.balance.paid + self.balance.total // 2) // self.balance.total


def installment_plans(owner_id, today):
    roots = {row.id: row for row in db.session.scalars(db.select(Reminder).where(
        Reminder.owner_id == owner_id, Reminder.deleted_at.is_(None), Reminder.series_id.is_(None),
        Reminder.obligation_cents.is_not(None),
    ))}
    summaries = balances(owner_id, roots)
    if not roots:
        return []
    revisions = list(db.session.scalars(db.select(Reminder).where(
        Reminder.owner_id == owner_id, Reminder.deleted_at.is_(None), Reminder.series_id.in_(roots),
    ).order_by(Reminder.scheduled_date, Reminder.id)))
    selected = dict(roots)
    for revision in revisions:
        current = selected[revision.series_id]
        if revision.scheduled_date <= today or current.schedule_end is not None:
            selected[revision.series_id] = revision
    return [
        PlanView(row.id, key, row.title, row.expected_cents, summaries[key])
        for key, row in selected.items()
    ]
