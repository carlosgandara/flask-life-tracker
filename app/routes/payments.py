# app/routes/payments.py
import re
from secrets import token_urlsafe

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from ..extensions import db
from ..models import OccurrenceCompletion
from ..services.financial_views import occurrence_payments
from ..services.ledger import PaymentError, balances, root_reminder
from ..services.payments import record_payment, reverse_payment
from ..services.reminders import get_reminder, has_occurrence
from ..services.series import get_exception
from ..validators.money import money_text, parse_cents
from ..validators.reminders import NOTES_LIMIT, parse_date
from .auth import current_user

bp = Blueprint("payments", __name__, url_prefix="/payments")


@bp.route("/record/<int(min=1,max=2147483647):reminder_id>", methods=["GET", "POST"])
def record(reminder_id):
    user = current_user()
    if user is None:
        return redirect(url_for("auth.login"))
    segment = get_reminder(user.id, reminder_id)
    if segment is None:
        abort(404)
    root = root_reminder(segment)
    original = None
    if "occurrence" in request.args:
        try:
            original = parse_date(request.args["occurrence"])
        except ValueError:
            abort(404)
        if not has_occurrence(segment, original):
            abort(404)
    if not segment.expected_cents or (original is None and root.obligation_cents is None):
        abort(404)

    balance = balances(user.id, {root.id: root})[root.id]
    existing = occurrence_payments(user.id, {root.id}, original).get((root.id, original)) if original else None
    scheduled = segment.scheduled_date
    if original and segment.repeat_unit:
        exception = get_exception(segment, original)
        if exception and exception.skipped:
            abort(409)
        scheduled = (exception.scheduled_date if exception else None) or original
    expected = existing.expected if existing else segment.expected_cents
    can_complete = original is not None and db.session.get(OccurrenceCompletion, (root.id, original)) is None
    if not existing and balance.remaining:
        expected = min(expected, balance.remaining)
    suggested = max(0, expected - (existing.paid if existing else 0))
    if balance.remaining is not None:
        suggested = min(suggested, balance.remaining)
    values = {"idempotency_key": token_urlsafe(24), "amount": money_text(suggested) if suggested else "", "notes": ""}
    error, status = None, 200
    if request.method == "POST":
        values = {key: request.form.get(key, "").strip() for key in values}
        finish = request.form.get("action") == "complete"
        try:
            if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", values["idempotency_key"]):
                raise ValueError("Reload the payment form before submitting.")
            if len(values["notes"]) > NOTES_LIMIT:
                raise ValueError(f"Payment notes may contain at most {NOTES_LIMIT} characters.")
            amount = parse_cents(values["amount"])
            record_payment(segment, original, amount, values["idempotency_key"], values["notes"] or None, finish)
        except PaymentError as failure:
            error, status = str(failure), 409
        except ValueError as failure:
            error, status = str(failure), 422
        else:
            flash("Payment recorded." if not finish else "Payment recorded and occurrence completed.")
            return redirect(url_for("history.index", series=root.id), code=303)
    return render_template(
        "reminders/payment.html", user=user, reminder=segment, scheduled=scheduled, original=original,
        balance=balance, expected=expected, error=error, values=values,
        can_complete=can_complete,
    ), status


@bp.post("/<int(min=1,max=2147483647):payment_id>/reverse")
def reverse(payment_id):
    user = current_user()
    if user is None:
        return redirect(url_for("auth.login"))
    if not reverse_payment(user.id, payment_id):
        abort(404)
    flash("Payment reversed.")
    return redirect(url_for("history.index"), code=303)
