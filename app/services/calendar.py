# app/services/calendar.py
from calendar import Calendar
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import or_

from ..extensions import db
from ..models import Attachment, OccurrenceCompletion, OccurrenceException, Reminder
from .financial_views import occurrence_payments
from .ledger import balances
from .recurrence import rule_dates
from .reminders import owned_reminders

PACIFIC = ZoneInfo("America/Los_Angeles")


def pacific_now():
    return datetime.now(UTC).astimezone(PACIFIC)


def pacific_today(now=None):
    return (now.astimezone(PACIFIC) if now is not None else pacific_now()).date()


def pacific_time(utc_timestamp):
    return utc_timestamp.replace(tzinfo=UTC).astimezone(PACIFIC)


def month_offset(day, offset):
    year, month = divmod(day.year * 12 + day.month - 1 + offset, 12)
    return date(year, month + 1, 1)


def month_grid(month):
    days = [
        date(year, month, day) if 1 <= year <= 9999 else None
        for year, month, day, _ in Calendar(firstweekday=6).itermonthdays4(month.year, month.month)
    ]
    return [days[position:position + 7] for position in range(0, len(days), 7)]


@dataclass(frozen=True)
class Event:
    segment_id: int
    series_id: int
    original_date: date
    scheduled_date: date
    title: str
    time: str
    category: str | None
    notes: str | None
    occurrence_notes: str | None
    attachment_count: int
    recurring: bool
    skipped: bool
    completed_at: datetime | None
    completion_event_id: int | None
    expected_cents: int | None
    scheduled_expected_cents: int | None
    paid_cents: int
    currency: str
    paid_in_full: bool
    first_payment_scheduled: date | None
    plan_paid_cents: int | None
    remaining_cents: int | None
    estimated_installments: int | None

    def overdue_days(self, day):
        return (day - self.scheduled_date).days

    def is_unfinished(self, now):
        if self.skipped or self.completed_at is not None or self.paid_in_full:
            return False
        today = now.date()
        if self.scheduled_date != today:
            return self.scheduled_date < today
        if not self.time:
            return False
        cutoff = datetime.combine(today, time.fromisoformat(self.time), tzinfo=PACIFIC)
        return cutoff.astimezone(UTC) <= now.astimezone(UTC)


def calendar_events(owner_id, start, end, today=None):
    today = today or pacific_today()
    moved_series = db.select(OccurrenceException.reminder_id).where(
        OccurrenceException.scheduled_date.between(start, end),
    )
    schedules = list(db.session.scalars(owned_reminders(owner_id).where(or_(
        Reminder.scheduled_date <= end,
        Reminder.id.in_(moved_series),
        Reminder.series_id.in_(moved_series),
    ))))
    by_series = defaultdict(list)
    for schedule in schedules:
        by_series[schedule.series_id or schedule.id].append(schedule)
    if not by_series:
        return {}
    roots = {row.id: row for row in db.session.scalars(db.select(Reminder).where(
        Reminder.id.in_(by_series), Reminder.owner_id == owner_id,
    ))}
    plan_balances = balances(owner_id, {key: row for key, row in roots.items() if row.obligation_cents is not None})
    payment_totals = occurrence_payments(owner_id, by_series)
    series_query = db.select(db.func.coalesce(Reminder.series_id, Reminder.id)).where(
        Reminder.owner_id == owner_id, Reminder.deleted_at.is_(None),
    )
    attachment_counts = {
        (root_id, day): count
        for root_id, day, count in db.session.execute(db.select(
            Attachment.reminder_id, Attachment.original_date, db.func.count(Attachment.id),
        ).where(Attachment.owner_id == owner_id, Attachment.reminder_id.in_(series_query),
                or_(Attachment.original_date.is_not(None), Attachment.payment_id.is_(None)))
         .group_by(Attachment.reminder_id, Attachment.original_date))
    }
    exceptions = db.session.scalars(
        db.select(OccurrenceException).where(
            OccurrenceException.reminder_id.in_(series_query),
            or_(
                OccurrenceException.original_date.between(start, end),
                OccurrenceException.scheduled_date.between(start, end),
            ),
        )
    )
    by_exception = defaultdict(dict)
    for row in exceptions:
        by_exception[row.reminder_id][row.original_date] = row
    shifted_one_time = db.select(db.func.coalesce(Reminder.series_id, Reminder.id)).where(
        Reminder.owner_id == owner_id, Reminder.deleted_at.is_(None),
        Reminder.one_time_original_date.is_not(None), Reminder.scheduled_date.between(start, end),
    )
    completions = {
        (row.reminder_id, row.original_date): row
        for row in db.session.scalars(db.select(OccurrenceCompletion).where(
            OccurrenceCompletion.owner_id == owner_id,
            or_(
                OccurrenceCompletion.original_date.between(start, end),
                OccurrenceCompletion.reminder_id.in_(moved_series),
                OccurrenceCompletion.reminder_id.in_(shifted_one_time),
            ),
        ))
    }
    events = defaultdict(list)
    for series_id, segments in by_series.items():
        exceptions = by_exception[series_id]
        plan = plan_balances.get(series_id)
        paid_in_full = plan is not None and plan.remaining == 0
        payoff_date = pacific_time(plan.last_payment_at).date() if paid_in_full and plan.last_payment_at else None
        for segment in segments:
            dates = set(rule_dates(segment, start, end))
            for original, exception in exceptions.items():
                if exception.scheduled_date and start <= exception.scheduled_date <= end:
                    dates.update(rule_dates(segment, original, original))
            for rule_date in dates:
                exception = exceptions.get(rule_date) if segment.repeat_unit else None
                scheduled = (exception.scheduled_date if exception else None) or rule_date
                original = segment.one_time_original_date or rule_date
                if not start <= scheduled <= end:
                    continue
                overrides = (exception.overrides if exception else None) or {}
                local_time = segment.scheduled_time
                completion = completions.get((series_id, original))
                payment = payment_totals.get((series_id, original))
                if payoff_date and segment.expected_cents and scheduled > payoff_date and not (payment or completion):
                    continue
                expected = payment.expected if payment else segment.expected_cents
                scheduled_expected = expected
                if expected and not payment and plan and plan.remaining and not completion:
                    expected = min(expected, plan.remaining)
                    if scheduled >= today:
                        scheduled_expected = expected
                financial = expected is not None or payment is not None
                events[scheduled].append(Event(
                    segment.id, series_id, original, scheduled,
                    overrides.get("title", segment.title),
                    overrides.get("scheduled_time", local_time.strftime("%H:%M") if local_time else ""),
                    overrides.get("category", segment.category), segment.notes, overrides.get("notes"),
                    attachment_counts.get((series_id, original), 0) + attachment_counts.get((series_id, None), 0),
                    bool(segment.repeat_unit),
                    bool(exception and exception.skipped),
                    completion.completed_at if completion else None,
                    completion.event_id if completion else None,
                    expected, scheduled_expected, payment.paid if payment else 0,
                    payment.currency if payment else roots[series_id].currency, paid_in_full and financial,
                    payment.scheduled if payment else None,
                    plan.paid if plan and financial else None,
                    plan.remaining if plan else None, plan.installments(segment.expected_cents) if plan else None,
                ))
    for items in events.values():
        items.sort(key=lambda item: (item.time, item.title.casefold(), item.series_id, item.original_date))
    return events
