# app/routes/calendar.py
from datetime import date, timedelta

from flask import Blueprint, abort, redirect, render_template, request, url_for

from ..services.calendar import calendar_events, month_grid, month_offset, pacific_now
from ..services.dashboard import page_items
from ..services.unfinished import carry_forward
from ..validators.reminders import parse_date
from .auth import current_user

bp = Blueprint("calendar", __name__, url_prefix="/calendar")


@bp.get("")
def view():
    user = current_user()
    if user is None:
        return redirect(url_for("auth.login"))
    now = pacific_now()
    today = now.date()
    try:
        anchor = parse_date(request.args["date"]) if "date" in request.args else today
    except ValueError:
        abort(400)
    mode = request.args.get("view", "month")
    if mode == "year":
        months = [date(anchor.year, month, 1) for month in range(1, 13)]
        grids = [month_grid(month) for month in months]
        days = []
        start, end = months[0], date(anchor.year, 12, 31)
        previous = shifted(lambda: date(anchor.year - 1, 1, 1))
        following = shifted(lambda: date(anchor.year + 1, 1, 1))
    elif mode == "month":
        months = [anchor.replace(day=1)]
        grids = [month_grid(months[0])]
        days = []
        actual = [day for week in grids[0] for day in week if day]
        start, end = actual[0], actual[-1]
        previous = shifted(lambda: month_offset(anchor, -1))
        following = shifted(lambda: month_offset(anchor, 1))
    elif mode in ("week", "day"):
        days = [anchor] if mode == "day" else [
            day for offset in range(7)
            if (day := shifted(lambda: anchor + timedelta(days=offset - (anchor.weekday() + 1) % 7)))
        ]
        months, grids = [], []
        start, end = days[0], days[-1]
        step = timedelta(days=7 if mode == "week" else 1)
        previous = shifted(lambda: anchor - step)
        following = shifted(lambda: anchor + step)
    else:
        abort(400)
    scheduled = calendar_events(user.id, date.min if start <= today else start, end, today=today)
    carried = carry_forward(user.id, start, end, today, detailed=bool(days), scheduled=scheduled)
    page = request.args.get("page", 1, type=int)
    if not 1 <= page <= 2_147_483_647:
        abort(404)
    agenda = {}
    for day in days:
        items = [(event, True) for event in carried.get(day, [])]
        items.extend((event, False) for event in scheduled.get(day, []))
        agenda[day] = page_items(items, page if mode == "day" else 1, 15 if mode == "day" else 5)
    return render_template(
        "calendar/view.html", user=user, now=now, today=today, anchor=anchor, mode=mode,
        months=months, grids=grids, days=days, events=scheduled, carried=carried, agenda=agenda, page=page,
        previous=previous, following=following,
    )


def shifted(operation):
    try:
        return operation()
    except (ValueError, OverflowError):
        return None
