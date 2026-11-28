# tests/test_payments.py
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Barrier

import pytest

from app import create_app
from app.extensions import db
from app.models import HistoryEvent, OccurrenceCompletion, Payment, Reminder
from app.services.calendar import calendar_events
from app.services.financial_views import installment_plans
from app.services.monthly_finances import monthly_summary
from test_completion import action_url, clock, post_action
from test_reminders import app, cli, login, submit, token


def payment_path(original=None, segment=1):
    url = f"/payments/record/{segment}"
    return f"{url}?occurrence={original}" if original else url


def record(client, original, amount, key="first", *, segment=1, finish=False, notes=""):
    return submit(
        client, payment_path(original, segment), amount=amount, idempotency_key=f"{key:0<24}",
        action="complete" if finish else "payment", notes=notes,
    )


def make_plan(client, total="300", expected="25", start="2027-11-01", repeat="month", **fields):
    assert submit(
        client, title="Payment plan", scheduled_date=start, repeat_unit=repeat,
        expected_cents=expected, obligation_cents=total, **fields,
    ).status_code == 303


def test_one_time_payment_records_cents_currency_and_note(app, clock):
    client = login(app)
    make_plan(client, total="", expected="19.95", repeat="", start="2028-01-04", currency="CAD")
    day = client.get("/calendar?view=day&date=2028-01-04").text
    assert "Expected CAD 19.95" in day and "Record payment" in day
    assert record(client, "2028-01-04", "19.95", notes="Paid offline").status_code == 303
    with app.app_context():
        row = db.session.scalar(db.select(Payment))
        assert (row.owner_id, row.reminder_id, row.original_date) == (1, 1, date(2028, 1, 4))
        assert (row.amount_cents, row.expected_cents, row.currency, row.notes) == (1995, 1995, "CAD", "Paid offline")
        assert db.session.scalar(db.select(OccurrenceCompletion)) is None
    assert "Paid offline" in client.get("/history").text


def test_unlimited_bill_partial_and_additional_payments(app, clock):
    client = login(app)
    make_plan(client, total="", expected="85")
    assert record(client, "2027-11-01", "30", "partial").status_code == 303
    day = client.get("/calendar?view=day&date=2027-11-01").text
    assert "Partial payment" in day and "Mark as completed" in day
    assert record(client, "2027-11-01", "60", "extra").status_code == 303
    with app.app_context():
        dates = calendar_events(1, date(2027, 11, 1), date(2028, 2, 1), today=date(2028, 1, 4))
        assert dates[date(2027, 11, 1)][0].paid_cents == 9000
        assert dates[date(2027, 12, 1)][0].paid_cents == 0
        assert dates[date(2028, 2, 1)][0].expected_cents == 8500
        assert installment_plans(1, date(2028, 1, 4)) == []


def test_installment_totals_are_ledger_derived(app, clock):
    client = login(app)
    make_plan(client)
    with app.app_context():
        assert installment_plans(1, date(2028, 1, 4))[0].balance.remaining == 30000
    for index, occurrence in enumerate(("2027-11-01", "2027-12-01", "2028-01-01", "2028-02-01", "2028-03-01")):
        assert record(client, occurrence, "25", f"regular{index}").status_code == 303
    with app.app_context():
        plan = installment_plans(1, date(2028, 1, 4))[0]
        assert (plan.balance.paid, plan.balance.remaining, plan.estimated) == (12500, 17500, 7)
    assert "7 estimated installments" in client.get("/").text
    assert "Balance after transaction USD 175.00" in client.get("/history").text


def test_adjusted_final_payment_suppression_and_restore(app, clock):
    client = login(app)
    make_plan(client, total="50", expected="25", start="2028-01-01")
    assert record(client, "2028-01-01", "40", "extra").status_code == 303
    future = "/calendar?view=day&date=2028-02-01"
    assert "Expected USD 10.00" in client.get(future).text
    assert record(client, "2028-02-01", "10.01", "over").status_code == 409
    assert record(client, "2028-02-01", "10", "final").status_code == 303
    assert "PAID IN FULL" in client.get("/").text
    assert "Payment plan" not in client.get("/calendar?view=day&date=2028-03-01").text
    assert "Payment plan" in client.get(future).text
    assert "Payment plan" in client.get("/calendar?view=day&date=2028-01-01").text
    with app.app_context():
        last = db.session.scalar(db.select(Payment).where(Payment.id == 2))
        assert last.expected_cents == 1000
        assert db.session.get(Reminder, 1).repeat_unit == "month"
    reverse = "/payments/2/reverse"
    assert post_action(client, reverse).status_code == 303
    assert post_action(client, reverse).status_code == 303
    assert "PAID IN FULL" not in client.get("/").text
    assert "Payment plan" in client.get("/calendar?view=day&date=2028-03-01").text
    with app.app_context():
        rows = list(db.session.scalars(db.select(Payment).order_by(Payment.id)))
        assert len(rows) == 3 and rows[-1].reverses_id == 2
        assert installment_plans(1, date(2028, 1, 4))[0].balance.remaining == 1000


def test_atomic_payment_completion_undo_keeps_independent_payment(app, clock):
    client = login(app)
    make_plan(client, total="75")
    original = "2027-11-01"
    assert record(client, original, "5", "independent").status_code == 303
    assert record(client, original, "100", "reject", finish=True).status_code == 409
    with app.app_context():
        assert db.session.scalar(db.select(OccurrenceCompletion)) is None
    assert record(client, original, "20", "linked", finish=True).status_code == 303
    assert record(client, original, "20", "linked", finish=True).status_code == 303
    assert record(client, original, "21", "linked", finish=True).status_code == 409
    with app.app_context():
        completion = db.session.scalar(db.select(OccurrenceCompletion))
        linked = db.session.scalar(db.select(Payment).where(Payment.completion_event_id == completion.event_id))
        event_id, linked_id = completion.event_id, linked.id
    undo = action_url(original, "undo")
    assert post_action(client, undo, event_id=event_id).status_code == 303
    assert post_action(client, undo, event_id=event_id).status_code == 303
    with app.app_context():
        assert db.session.scalar(db.select(OccurrenceCompletion)) is None
        assert db.session.scalar(db.select(Payment.reverses_id).where(Payment.reverses_id.is_not(None))) == linked_id
        assert installment_plans(1, date(2028, 1, 4))[0].balance.paid == 500
    assert "Payment reversed" in client.get("/history").text
    assert "Completion undone" in client.get("/history").text


def test_undo_plain_completion_does_not_reverse_any_payments(app, clock):
    client = login(app)
    make_plan(client)
    assert record(client, "2027-11-01", "10").status_code == 303
    assert post_action(client, action_url("2027-11-01")).status_code == 303
    with app.app_context():
        event_id = db.session.scalar(db.select(OccurrenceCompletion.event_id))
    assert post_action(client, action_url("2027-11-01", "undo"), event_id=event_id).status_code == 303
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count()).select_from(Payment)) == 1


def test_manual_reversal_keeps_completion_and_undo_does_not_reverse_twice(app, clock):
    client = login(app)
    make_plan(client, total="25")
    original = "2027-11-01"
    assert record(client, original, "25", finish=True).status_code == 303
    assert post_action(client, "/payments/1/reverse").status_code == 303
    with app.app_context():
        current = db.session.get(OccurrenceCompletion, (1, date(2027, 11, 1)))
        event_id = current.event_id
        assert installment_plans(1, date(2028, 1, 4))[0].balance.remaining == 2500
    assert post_action(client, action_url(original, "undo"), event_id=event_id).status_code == 303
    with app.app_context():
        assert db.session.get(OccurrenceCompletion, (1, date(2027, 11, 1))) is None
        assert db.session.scalar(db.select(db.func.count()).select_from(Payment)) == 2


def test_concurrent_payments_cannot_overdraw_plan(app, clock):
    owner = login(app)
    make_plan(owner, total="25")
    clients = [login(app), login(app)]
    csrf = [token(client.get("/reminders/new")) for client in clients]
    barrier = Barrier(2)

    def pay(index):
        barrier.wait(timeout=5)
        return clients[index].post(payment_path("2027-11-01"), data={
            "csrf_token": csrf[index], "idempotency_key": (f"parallel{index}").ljust(24, "0"), "amount": "20",
        }).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(pay, range(2))) == [303, 409]
    with app.app_context():
        assert db.session.scalar(db.select(db.func.sum(Payment.amount_cents))) == 2000


def test_future_amount_changes_keep_historical_expectations(app, clock):
    client = login(app)
    make_plan(client, total="", expected="25")
    record(client, "2027-11-01", "10")
    assert submit(
        client, "/reminders/1/edit?occurrence=2028-01-01", scope="future", title="Changed bill",
        scheduled_date="2028-01-01", repeat_unit="month", expected_cents="40",
    ).status_code == 303
    with app.app_context():
        today = date(2028, 1, 4)
        months = [date(2027, 11, 1), date(2027, 12, 1), date(2028, 1, 1)]
        summaries = [dict(monthly_summary(1, month, today, []))["USD"] for month in months]
        assert [summary.expected for summary in summaries] == [2500, 2500, 4000]
        assert [summary.outstanding for summary in summaries] == [1500, 2500, 4000]


@pytest.mark.parametrize(("before", "after", "previous", "current"), [
    ("2028-01-01T07:59:59+00:00", "2028-01-01T08:00:00+00:00", date(2027, 12, 1), date(2028, 1, 1)),
    ("2028-07-01T06:59:59+00:00", "2028-07-01T07:00:00+00:00", date(2028, 6, 1), date(2028, 7, 1)),
])
def test_monthly_actuals_follow_pacific_month_boundaries(app, clock, before, after, previous, current):
    client = login(app)
    make_plan(client, start=previous.isoformat())
    clock(before)
    assert record(client, previous.isoformat(), "10", "before").status_code == 303
    clock(after)
    assert record(client, current.isoformat(), "12", "after").status_code == 303
    with app.app_context():
        plans = installment_plans(1, current)
        earlier = dict(monthly_summary(1, previous, current, plans))["USD"]
        later = dict(monthly_summary(1, current, current, plans))["USD"]
        assert (earlier.expected, earlier.actual, earlier.outstanding) == (2500, 1000, 1500)
        assert (later.expected, later.actual, later.outstanding, later.installments) == (2500, 1200, 1300, 27800)
    assert post_action(client, "/payments/1/reverse").status_code == 303
    with app.app_context():
        later = dict(monthly_summary(1, current, current, installment_plans(1, current)))["USD"]
        assert later.actual == 200 and later.installments == 28800


def test_unassociated_payment_ownership_and_cancelled_history(app, clock):
    client = login(app)
    other = login(app, "other")
    make_plan(client, total="100")
    assert other.get(payment_path("2027-11-01")).status_code == 404
    assert post_action(other, payment_path("2027-11-01"), amount="5").status_code == 404
    assert record(client, None, "15").status_code == 303
    assert post_action(other, "/payments/1/reverse").status_code == 404
    assert "Transaction #1" not in other.get("/history?series=1").text
    assert submit(client, "/reminders/1/delete", scope="series").status_code == 303
    assert "Additional plan payment" in client.get("/history?series=1").text
    assert post_action(client, "/payments/1/reverse").status_code == 303
    with app.app_context():
        assert db.session.get(Payment, 1).original_date is None
        assert db.session.get(Payment, 2).reverses_id == 1


def test_payment_validation_rejects_bad_money_and_invalid_term_changes(app, clock):
    client = login(app)
    assert submit(client, title="Bad money", scheduled_date="2028-01-01", expected_cents="1.001").status_code == 422
    make_plan(client, total="100", repeat="")
    assert record(client, "2027-11-01", "20").status_code == 303
    assert record(client, "2027-11-01", "0.001", "invalid").status_code == 422
    for total, code in (("19", "USD"), ("100", "CAD")):
        response = submit(
            client, "/reminders/1/edit", title="Edited", scheduled_date="2027-11-01",
            expected_cents="25", obligation_cents=total, currency=code,
        )
        assert response.status_code == 422
    with app.app_context():
        row = db.session.get(Reminder, 1)
        assert (row.title, row.obligation_cents, row.currency) == ("Payment plan", 10000, "USD")


def test_phase_four_migration_preserves_populated_history(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "phase-four.sqlite3"))
    application = create_app({"TESTING": True, "SECRET_KEY": "upgrade-test-" * 4})
    cli(application, "db", "upgrade", "b5f5bb59f054")
    with application.app_context(), db.engine.begin() as connection:
        connection.exec_driver_sql("INSERT INTO users VALUES (1, 'old', 'unused')")
        connection.exec_driver_sql(
            "INSERT INTO reminders (id, owner_id, title, scheduled_date, created_at, updated_at) "
            "VALUES (11, 1, 'Prior reminder', '2027-11-01', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        )
        connection.exec_driver_sql(
            "INSERT INTO history_events (id, owner_id, reminder_id, kind, original_date, scheduled_date, occurred_at, title) "
            "VALUES (8, 1, 11, 'completed', '2027-11-01', '2027-11-01', CURRENT_TIMESTAMP, 'Prior reminder')"
        )
        connection.exec_driver_sql(
            "INSERT INTO occurrence_completions VALUES (11, '2027-11-01', 1, '2027-11-01', CURRENT_TIMESTAMP, 8)"
        )
    cli(application, "db", "upgrade")
    cli(application, "db", "check")
    with application.app_context():
        row = db.session.get(Reminder, 11)
        assert row.currency == "USD" and row.expected_cents is None and row.obligation_cents is None
        assert db.session.get(OccurrenceCompletion, (11, date(2027, 11, 1))).event_id == 8
        assert db.session.get(HistoryEvent, 8).kind == "completed"
        assert db.session.scalar(db.select(Payment)) is None
