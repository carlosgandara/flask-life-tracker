# app/routes/reminders.py
from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from .auth import current_user
from ..services import completion, reminders, series
from ..extensions import db
from ..models import ReminderLink
from ..services.ledger import PaymentError, root_reminder
from ..services.reminder_details import DetailScope, stage_uploads
from ..validators.links import validate_url
from ..validators.uploads import validate_uploads
from ..services.recurrence import REPEAT_UNITS
from ..validators.reminders import CATEGORIES, NOTES_LIMIT, TITLE_LIMIT, parse_date, validate_reminder
from ..validators.money import CURRENCIES, money_text

bp = Blueprint("reminders", __name__, url_prefix="/reminders")
SCOPES = {
    "one": "This occurrence only",
    "future": "This and future occurrences",
    "series": "Entire recurring series",
}


@bp.before_request
def require_owner():
    g.reminder_owner = current_user()
    if g.reminder_owner is None:
        return redirect(url_for("auth.login"))


@bp.get("")
def index():
    category = request.args.get("category", "")
    if category and category not in CATEGORIES:
        abort(400)
    page = request.args.get("page", 1, type=int)
    if not 1 <= page <= 2_147_483_647:
        abort(404)
    pagination = reminders.list_reminders(g.reminder_owner.id, category, page)
    return render_template(
        "reminders/index.html", user=g.reminder_owner, pagination=pagination,
        categories=CATEGORIES, category=category,
    )


def owned_or_404(reminder_id):
    reminder = reminders.get_reminder(g.reminder_owner.id, reminder_id)
    if reminder is None:
        abort(404)
    return reminder


@bp.route("/new", methods=["GET", "POST"])
def create():
    return reminder_form()


@bp.route("/<int(min=1,max=2147483647):reminder_id>/edit", methods=["GET", "POST"])
def edit(reminder_id):
    reminder = owned_or_404(reminder_id)
    return reminder_form(reminder, original_occurrence(reminder))


def original_occurrence(reminder):
    value = request.args.get("occurrence")
    if value is None:
        if reminder.repeat_unit and reminders.has_occurrence(reminder, reminder.scheduled_date):
            return reminder.scheduled_date
        return None
    try:
        original = parse_date(value)
    except ValueError:
        abort(404)
    if not reminders.has_occurrence(reminder, original):
        abort(404)
    return original if reminder.repeat_unit else None


def reminder_form(reminder=None, original=None):
    values, errors = {}, {}
    scope = request.form.get("scope", "one" if request.args.get("occurrence") else "series")
    if original and scope not in SCOPES:
        abort(400)
    if request.method == "POST":
        occurrence_only = bool(original and scope == "one")
        form = request.form.copy()
        if occurrence_only and "occurrence_notes" in form:
            form["notes"] = form["occurrence_notes"]
        cleaned, values, errors = validate_reminder(form, occurrence_only=occurrence_only)
        values["occurrence_notes"] = request.form.get("occurrence_notes", "")
        if occurrence_only:
            values["notes"] = request.form.get("notes", "")
        if cleaned and original and scope == "future" and cleaned["scheduled_date"] < original:
            errors["scheduled_date"] = "Choose this occurrence date or a later date for future changes."
            cleaned = None
        if cleaned is not None:
            if reminder is None:
                add_reminder(cleaned, errors)
                if not errors:
                    flash("Reminder added.")
            else:
                try:
                    if not save_reminder(reminder, original, scope, cleaned):
                        abort(409)
                except PaymentError as error:
                    db.session.rollback()
                    errors["financial"] = str(error)
                else:
                    flash("Reminder updated.")
            if not errors:
                return redirect(url_for("reminders.index"), code=303)
    elif reminder is not None:
        plan = root_reminder(reminder)
        values = {
            "title": reminder.title,
            "scheduled_date": reminder.scheduled_date.isoformat(),
            "scheduled_time": reminder.scheduled_time.isoformat(timespec="minutes") if reminder.scheduled_time else "",
            "category": reminder.category or "",
            "notes": reminder.notes or "",
            "repeat_unit": reminder.repeat_unit or "",
            "repeat_interval": reminder.repeat_interval,
            "repeat_until": reminder.repeat_until.isoformat() if reminder.repeat_until else "",
            "expected_cents": money_text(reminder.expected_cents) if reminder.expected_cents else "",
            "obligation_cents": money_text(plan.obligation_cents) if plan.obligation_cents else "",
            "currency": plan.currency,
        }
        if original and request.args.get("occurrence"):
            values["scheduled_date"] = original.isoformat()
            exception = series.get_exception(reminder, original)
            if exception:
                overrides = dict(exception.overrides or {})
                values["occurrence_notes"] = overrides.pop("notes", "") or ""
                values.update(overrides)
                if exception.scheduled_date:
                    values["scheduled_date"] = exception.scheduled_date.isoformat()
    elif request.args.get("date"):
        try:
            values["scheduled_date"] = parse_date(request.args["date"]).isoformat()
        except ValueError:
            abort(400)
    if reminder is None and request.method == "POST":
        values["website"] = request.form.get("website", "")
    return render_template(
        "reminders/form.html", user=g.reminder_owner, reminder=reminder, values=values,
        errors=errors, categories=CATEGORIES, title_limit=TITLE_LIMIT, notes_limit=NOTES_LIMIT,
        repeat_units=REPEAT_UNITS, scopes=SCOPES if original else {}, scope=scope,
        currencies=CURRENCIES,
    ), 422 if errors else 200


def add_reminder(values, errors):
    url = request.form.get("website", "").strip()
    try:
        if url:
            validate_url(url)
    except ValueError as error:
        errors["website"] = str(error)
    try:
        uploads = validate_uploads(request.files.getlist("files"))
    except ValueError as error:
        errors["files"] = str(error)
    if errors:
        return
    reminder = reminders.stage_reminder(g.reminder_owner.id, values)
    if url:
        db.session.add(ReminderLink(owner_id=reminder.owner_id, reminder_id=reminder.id, url=url))
    if uploads:
        scope = DetailScope(reminder, reminder, None, None, None, None)
        stage_uploads(scope, uploads, None, current_app.extensions["attachment_storage"])
    db.session.commit()


def save_reminder(reminder, original, scope, values):
    if original and scope == "one":
        return series.change_occurrence(reminder, original, values)
    if original and scope == "future":
        return series.change_future(reminder, original, values)
    if original or reminder.series_id:
        displayed_date = reminder.scheduled_date
        if original and request.args.get("occurrence"):
            exception = series.get_exception(reminder, original)
            displayed_date = (exception.scheduled_date if exception else None) or original
        return series.change_series(reminder, values, displayed_date)
    return reminders.update_reminder(g.reminder_owner.id, reminder.id, values)


@bp.route("/<int(min=1,max=2147483647):reminder_id>/delete", methods=["GET", "POST"])
def delete(reminder_id):
    reminder = owned_or_404(reminder_id)
    original = original_occurrence(reminder)
    if request.method == "GET":
        return render_template(
            "reminders/delete.html", user=g.reminder_owner, reminder=reminder,
            scopes=SCOPES if original else {},
            scope="one" if request.args.get("occurrence") else "series",
        )
    scope = request.form.get("scope", "series")
    if original and scope not in SCOPES:
        abort(400)
    if original and scope == "one":
        if not series.change_occurrence(reminder, original):
            abort(409)
        flash("Occurrence skipped.")
        return redirect(url_for("reminders.index"), code=303)
    if original and scope == "future":
        if not series.change_future(reminder, original):
            abort(409)
        flash("Future occurrences stopped.")
        return redirect(url_for("reminders.index"), code=303)
    elif original:
        if not series.change_series(reminder):
            abort(409)
    elif not reminders.delete_reminder(g.reminder_owner.id, reminder_id):
        abort(404)
    flash("Reminder deleted.")
    return redirect(url_for("reminders.index"), code=303)


def occurrence_date_or_404(value):
    try:
        return parse_date(value)
    except ValueError:
        abort(404)


@bp.post("/<int(min=1,max=2147483647):reminder_id>/occurrences/<original>/complete")
def mark_completed(reminder_id, original):
    reminder = owned_or_404(reminder_id)
    original = occurrence_date_or_404(original)
    if not reminders.has_occurrence(reminder, original):
        abort(404)
    notes = request.form.get("notes", "").strip()
    if len(notes) > NOTES_LIMIT:
        abort(422, description=f"Completion notes may contain at most {NOTES_LIMIT} characters.")
    if not completion.complete(reminder, original, notes or None):
        abort(409)
    flash("Occurrence completed.")
    return completion_redirect(original)


@bp.post("/<int(min=1,max=2147483647):reminder_id>/occurrences/<original>/undo")
def undo_completed(reminder_id, original):
    original = occurrence_date_or_404(original)
    event_id = request.form.get("event_id", type=int)
    if event_id is None or event_id < 1:
        abort(400)
    if not completion.undo_completion(g.reminder_owner.id, reminder_id, original, event_id):
        abort(404)
    flash("Completion undone.")
    return completion_redirect(original)


def completion_redirect(original):
    origin = request.form.get("origin")
    if origin == "history":
        return redirect(url_for("history.index"), code=303)
    if origin == "calendar":
        try:
            day = parse_date(request.form.get("date", ""))
        except ValueError:
            day = original
        return redirect(url_for("calendar.view", view="day", date=day), code=303)
    return redirect(url_for("main.dashboard"), code=303)
