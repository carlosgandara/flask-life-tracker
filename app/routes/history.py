# app/routes/history.py
from datetime import UTC, datetime, time

from flask import Blueprint, abort, redirect, render_template, request, url_for

from ..extensions import db
from ..models import HistoryEvent, OccurrenceCompletion, Payment
from ..services.calendar import PACIFIC
from ..services.financial_views import balances_after_payments
from ..services.history import EVENT_LABELS
from ..validators.reminders import CATEGORIES, TITLE_LIMIT, parse_date
from .auth import current_user

bp = Blueprint("history", __name__, url_prefix="/history")


@bp.get("")
def index():
    user = current_user()
    if user is None:
        return redirect(url_for("auth.login"))
    filters = {key: request.args.get(key, "").strip() for key in ("kind", "category", "title", "start", "end", "series")}
    query = db.select(HistoryEvent).where(HistoryEvent.owner_id == user.id)
    if filters["series"]:
        series_id = request.args.get("series", type=int)
        if series_id is None or not 1 <= series_id <= 2_147_483_647:
            abort(400)
        query = query.where(HistoryEvent.reminder_id == series_id)
    for key, choices in (("kind", EVENT_LABELS), ("category", CATEGORIES)):
        if filters[key]:
            if filters[key] not in choices:
                abort(400)
            query = query.where(getattr(HistoryEvent, key) == filters[key])
    if len(filters["title"]) > TITLE_LIMIT:
        abort(400)
    if filters["title"]:
        query = query.where(HistoryEvent.title.icontains(filters["title"], autoescape=True))
    try:
        start = utc_edge(filters["start"], time.min) if filters["start"] else None
        end = utc_edge(filters["end"], time.max) if filters["end"] else None
    except (ValueError, OverflowError):
        abort(400)
    if start and end and end < start:
        abort(400)
    if start:
        query = query.where(HistoryEvent.occurred_at >= start)
    if end:
        query = query.where(HistoryEvent.occurred_at <= end)
    page = request.args.get("page", 1, type=int)
    if not 1 <= page <= 2_147_483_647:
        abort(404)
    records = db.paginate(query.order_by(
        HistoryEvent.occurred_at.desc().nulls_last(), HistoryEvent.id.desc(),
    ), page=page, per_page=25)
    completed = [(row.reminder_id, row.original_date) for row in records.items if row.kind == "completed"]
    current = {}
    if completed:
        current = {
            (row.reminder_id, row.original_date): row.event_id
            for row in db.session.scalars(db.select(OccurrenceCompletion).where(
                OccurrenceCompletion.owner_id == user.id,
                db.tuple_(OccurrenceCompletion.reminder_id, OccurrenceCompletion.original_date).in_(completed),
            ))
        }
    ids = [row.id for row in records.items if row.kind in ("payment_recorded", "payment_reversed")]
    payments = {}
    reversed_ids = set()
    if ids:
        payments = {row.event_id: row for row in db.session.scalars(db.select(Payment).where(
            Payment.owner_id == user.id, Payment.event_id.in_(ids),
        ))}
        if payments:
            reversed_ids = set(db.session.scalars(db.select(Payment.reverses_id).where(
                Payment.owner_id == user.id, Payment.reverses_id.in_([row.id for row in payments.values()]),
            )))
    return render_template(
        "history/index.html", user=user, records=records, filters=filters,
        labels=EVENT_LABELS, categories=CATEGORIES, current=current, payments=payments, reversed_ids=reversed_ids,
        remaining=balances_after_payments(user.id, payments.values()),
    )


def utc_edge(value, wall_time):
    return datetime.combine(parse_date(value), wall_time, PACIFIC).astimezone(UTC).replace(tzinfo=None)
