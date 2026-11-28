# app/routes/main.py
from flask import Blueprint, abort, current_app, redirect, render_template, request, url_for
from sqlalchemy.exc import SQLAlchemyError

from ..extensions import db
from ..models import User
from ..services.calendar import month_grid, month_offset, pacific_now
from ..services.dashboard import dashboard_schedule, page_items
from ..services.financial_views import installment_plans
from ..services.monthly_finances import monthly_summary
from ..services.unfinished import carry_forward
from ..validators.reminders import parse_date
from .calendar import shifted
from .auth import current_user

bp = Blueprint("main", __name__)


@bp.get("/")
def dashboard():
    user = current_user()
    if user is None:
        return redirect(url_for("auth.login"))
    now = pacific_now()
    today = now.date()
    try:
        anchor = parse_date(request.args["date"]) if "date" in request.args else today
    except ValueError:
        abort(400)
    months = [
        month for offset in range(3) if (month := shifted(lambda: month_offset(anchor, offset)))
    ]
    grids = [month_grid(month) for month in months]
    dates = [day for grid in grids for week in grid for day in week if day]
    plans = installment_plans(user.id, today)
    scheduled, unfinished, upcoming = dashboard_schedule(user.id, now, min(dates), max(dates))
    due_today = [event for event in scheduled.get(today, []) if not event.is_unfinished(now)]
    pages = {key: request.args.get(key, 1, type=int) for key in ("unfinished", "due", "upcoming", "plans")}
    if any(not 1 <= value <= 2_147_483_647 for value in pages.values()):
        abort(404)
    queues = {
        key: page_items(items, pages[key])
        for key, items in (
            ("unfinished", unfinished), ("due", due_today), ("upcoming", upcoming), ("plans", plans),
        )
    }
    return render_template(
        "dashboard.html", user=user, now=now, today=today, months=months, grids=grids,
        events=scheduled, carried=carry_forward(user.id, min(dates), max(dates), today, scheduled=scheduled),
        queues=queues, pages=pages, anchor=anchor,
        totals={"unfinished": len(unfinished), "due": len(due_today), "upcoming": len(upcoming), "plans": len(plans)},
        summary=monthly_summary(user.id, today, today, plans, scheduled), summary_month=today,
        previous=shifted(lambda: month_offset(anchor, -1)),
        following=shifted(lambda: month_offset(anchor, 1)),
    )


@bp.get("/settings")
def settings():
    user = current_user()
    if user is None:
        return redirect(url_for("auth.login"))
    return render_template("settings.html", user=user)


@bp.get("/healthz")
def health():
    try:
        db.session.execute(db.select(User.id).limit(1))
    except SQLAlchemyError:
        current_app.logger.error("Database health check failed")
        return {"status": "unavailable"}, 503
    return {"status": "ok"}
