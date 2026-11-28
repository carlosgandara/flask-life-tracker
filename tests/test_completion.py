# tests/test_completion.py
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from threading import Barrier

import pytest

from app import create_app, models
from app.extensions import db
from app.models import HistoryEvent, OccurrenceCompletion, OccurrenceException, Reminder
from app.routes import calendar, main
from app.services.calendar import PACIFIC, calendar_events
from app.services.unfinished import carry_forward
from test_reminders import app, cli, login, submit, token


@pytest.fixture
def clock(monkeypatch):
    instant = datetime(2028, 1, 4, 8, 30, tzinfo=UTC)

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz)

    def now():
        return instant.astimezone(PACIFIC)

    def set_time(value):
        nonlocal instant
        instant = datetime.fromisoformat(value)

    monkeypatch.setattr(models, "datetime", FixedDatetime)
    monkeypatch.setattr(calendar, "pacific_now", now)
    monkeypatch.setattr(main, "pacific_now", now)
    return set_time


def action_url(original, action="complete", reminder_id=1):
    return f"/reminders/{reminder_id}/occurrences/{original}/{action}"


def post_action(client, path, **fields):
    csrf = token(client.get("/reminders/new"))
    return client.post(path, data={"csrf_token": csrf, **fields})


def test_one_time_completion_and_undo(app, clock):
    client = login(app)
    submit(client, title="One time", scheduled_date="2027-10-01", category="personal")
    dashboard = client.get("/").text
    assert all(text in dashboard for text in ("UNFINISHED", "Original due 2027-10-01", "95 days overdue"))
    path = action_url("2027-10-01")
    assert client.post(path).status_code == 400
    assert post_action(client, path, notes="Task complete").status_code == 303
    assert "One time" not in client.get("/").text
    assert "Completed" in client.get("/calendar?view=day&date=2027-10-01").text
    assert "12:30 AM PST" in client.get("/history").text
    assert "Task complete" in client.get("/history?kind=completed&category=personal&title=One").text
    assert "Task complete" not in client.get("/history?start=2028-01-05").text
    with app.app_context():
        current = db.session.get(OccurrenceCompletion, (1, date(2027, 10, 1)))
        assert current.owner_id == 1 and current.scheduled_date == date(2027, 10, 1)
        assert current.completed_at == datetime(2028, 1, 4, 8, 30)
        event_id = current.event_id
    assert post_action(client, action_url("2027-10-01", "undo"), event_id=event_id).status_code == 303
    assert "95 days overdue" in client.get("/").text
    with app.app_context():
        assert db.session.get(OccurrenceCompletion, (1, date(2027, 10, 1))) is None
        assert list(db.session.scalars(db.select(HistoryEvent.kind).order_by(HistoryEvent.id))) == [
            "completed", "completion_reversed",
        ]


def test_timed_due_status_at_pacific_cutoff(app, clock):
    clock("2028-01-04T22:59:59+00:00")
    client = login(app)
    submit(client, title="Timed reminder", scheduled_date="2028-01-04", scheduled_time="15:00")
    submit(client, title="Date-only reminder", scheduled_date="2028-01-04")
    calendar_url = "/calendar?view=day&date=2028-01-04"
    assert client.get(calendar_url).text.count("due-status") == 2

    clock("2028-01-04T23:00:00+00:00")
    page = client.get("/").text
    unfinished = page.split('id="unfinished"', 1)[1].split('id="due"', 1)[0]
    due = page.split('id="due"', 1)[1].split('id="upcoming"', 1)[0]
    assert "Timed reminder" in unfinished and "Due time passed" in unfinished
    assert "Timed reminder" not in due and "Date-only reminder" in due
    assert "1 unfinished" in page
    assert "unfinished-status" in client.get(calendar_url).text
    assert post_action(client, action_url("2028-01-04")).status_code == 303
    assert "completed-status" in client.get(calendar_url).text


def test_timed_status_does_not_reset_when_pacific_clocks_fall_back(app, clock):
    clock("2028-11-05T08:29:00+00:00")
    client = login(app)
    submit(client, title="Repeated hour", scheduled_date="2028-11-05", scheduled_time="01:30")
    calendar_url = "/calendar?view=day&date=2028-11-05"
    assert "due-status" in client.get(calendar_url).text
    clock("2028-11-05T09:15:00+00:00")
    assert "unfinished-status" in client.get(calendar_url).text


def test_independent_recurring_occurrences_and_carry_across_year(app, clock):
    clock("2028-01-01T09:00:00+00:00")
    client = login(app)
    submit(client, title="Phone bill", scheduled_date="2027-11-01", repeat_unit="month")
    dashboard = client.get("/").text
    assert "Original due 2027-11-01" in dashboard and "Original due 2027-12-01" in dashboard
    assert "Scheduled today" in dashboard and 'occurrences/2028-01-01/complete' in dashboard
    assert post_action(client, action_url("2027-11-01")).status_code == 303
    dashboard = client.get("/").text
    assert "Original due 2027-11-01" not in dashboard
    assert "Original due 2027-12-01" in dashboard
    assert "unfinished" not in client.get("/calendar?view=day&date=2028-01-02").text
    with app.app_context():
        carry = carry_forward(1, date(2027, 12, 31), date(2028, 1, 3), date(2028, 1, 1), detailed=True)
        assert [item.original_date for item in carry[date(2027, 12, 31)]] == [
            date(2027, 11, 1), date(2027, 12, 1),
        ]
        assert [item.original_date for item in carry[date(2028, 1, 1)]] == [date(2027, 12, 1)]
        assert date(2028, 1, 2) not in carry
        assert db.session.scalar(db.select(db.func.count()).select_from(Reminder)) == 1
        assert db.session.scalar(db.select(db.func.count()).select_from(OccurrenceException)) == 0


def test_reschedule_snapshot_and_future_edits_preserve_history(app, clock):
    client = login(app)
    submit(client, title="Monthly", scheduled_date="2027-11-15", repeat_unit="month")
    assert submit(
        client, "/reminders/1/edit?occurrence=2027-11-15", scope="one",
        title="Moved November", scheduled_date="2027-12-25",
    ).status_code == 303
    assert "Original due 2027-11-15" in client.get("/").text
    assert post_action(client, action_url("2027-11-15")).status_code == 303
    assert submit(client, "/reminders/1/delete?occurrence=2027-12-15", scope="one").status_code == 303
    assert submit(
        client, "/reminders/1/edit?occurrence=2028-01-15", scope="future",
        title="New monthly", scheduled_date="2028-01-15", repeat_unit="week",
    ).status_code == 303
    assert submit(client, "/reminders/1/delete?occurrence=2027-11-15", scope="series").status_code == 303
    history = client.get("/history").text
    assert all(label in history for label in ("Rescheduled", "Completed", "Skipped", "Future schedule updated", "Cancelled"))
    with app.app_context():
        saved = db.session.get(OccurrenceCompletion, (1, date(2027, 11, 15)))
        assert saved.scheduled_date == date(2027, 12, 25)
        assert db.session.get(HistoryEvent, saved.event_id).title == "Moved November"
        event_id = saved.event_id
    assert post_action(client, action_url("2027-11-15", "undo"), event_id=event_id, origin="history").status_code == 303
    assert "Completion undone" in client.get("/history").text


def test_skip_stops_carry_from_its_pacific_date(app, clock):
    client = login(app)
    submit(client, title="Skip this", scheduled_date="2027-12-31", repeat_unit="month")
    assert submit(
        client, "/reminders/1/delete?occurrence=2027-12-31", scope="one",
    ).status_code == 303
    before = client.get("/calendar?view=day&date=2028-01-03").text
    after = client.get("/calendar?view=day&date=2028-01-04").text
    assert "Skip this" in before and "UNFINISHED" in before
    assert "Skip this" not in after


def test_one_time_reschedule_keeps_identity_and_undo_restores_pending(app, clock):
    client = login(app)
    submit(client, title="One time", scheduled_date="2027-12-01")
    assert submit(client, "/reminders/1/edit", title="One time", scheduled_date="2028-01-20").status_code == 303
    assert post_action(client, action_url("2028-01-20")).status_code == 404
    assert post_action(client, action_url("2027-12-01")).status_code == 303
    with app.app_context():
        row = db.session.get(OccurrenceCompletion, (1, date(2027, 12, 1)))
        assert row.scheduled_date == date(2028, 1, 20)
        event_id = row.event_id
    assert post_action(client, action_url("2027-12-01", "undo"), event_id=event_id).status_code == 303
    day = client.get("/calendar?view=day&date=2028-01-20").text
    assert "One time" in day and "Mark as completed" in day and "UNFINISHED" not in day


def test_duplicate_and_concurrent_completion_and_stale_undo(app, clock):
    owner = login(app)
    submit(owner, title="Concurrent", scheduled_date="2027-12-01")
    peers = [login(app), login(app)]
    tokens = [token(client.get("/reminders/new")) for client in peers]
    barrier = Barrier(2)
    complete = action_url("2027-12-01")

    def send(index):
        barrier.wait(timeout=5)
        return peers[index].post(complete, data={"csrf_token": tokens[index]}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(send, range(2))) == [303, 303]
    assert post_action(owner, complete).status_code == 303
    with app.app_context():
        assert db.session.scalar(db.select(db.func.count()).select_from(OccurrenceCompletion)) == 1
        event_ids = list(db.session.scalars(db.select(HistoryEvent.id)))
        assert len(event_ids) == 1
    undo = action_url("2027-12-01", "undo")
    assert post_action(owner, undo, event_id=event_ids[0]).status_code == 303
    assert post_action(owner, undo, event_id=event_ids[0]).status_code == 303
    assert post_action(owner, complete).status_code == 303
    assert post_action(owner, undo, event_id=event_ids[0]).status_code == 303
    with app.app_context():
        assert db.session.get(OccurrenceCompletion, (1, date(2027, 12, 1))).event_id != event_ids[0]
        assert list(db.session.scalars(db.select(HistoryEvent.kind).order_by(HistoryEvent.id))) == [
            "completed", "completion_reversed", "completed",
        ]


def test_owner_only_completion_reversal_and_history(app, clock):
    owner = login(app)
    other = login(app, "other")
    submit(owner, title="Private completion", scheduled_date="2027-12-01")
    assert post_action(other, action_url("2027-12-01")).status_code == 404
    assert post_action(owner, action_url("2027-12-01")).status_code == 303
    with app.app_context():
        event_id = db.session.scalar(db.select(OccurrenceCompletion.event_id))
    assert post_action(other, action_url("2027-12-01", "undo"), event_id=event_id).status_code == 404
    assert "Private completion" not in other.get("/history").text
    assert app.test_client().get("/history").location == "/login"


def test_history_paginates_in_reverse_event_order(app, clock):
    client = login(app)
    submit(client, title="Paged series", scheduled_date="2027-12-01", repeat_unit="day")
    with app.app_context():
        db.session.add_all([
            HistoryEvent(
                owner_id=1, reminder_id=1, kind="skipped", original_date=date(2027, 12, day),
                scheduled_date=date(2027, 12, day), title=f"Entry {day:02}",
            )
            for day in range(1, 28)
        ])
        db.session.commit()
    first = client.get("/history?kind=skipped").text
    second = client.get("/history?kind=skipped&page=2").text
    assert "Page 1 of 2" in first and "Page 2 of 2" in second
    assert first.index("Entry 27") < first.index("Entry 26")
    assert "Entry 01" not in first and "Entry 01" in second and "Entry 27" not in second


@pytest.mark.parametrize(("due", "before", "after"), [
    ("2027-12-31", "2028-01-01T07:59:59+00:00", "2028-01-01T08:00:00+00:00"),
    ("2028-07-01", "2028-07-02T06:59:59+00:00", "2028-07-02T07:00:00+00:00"),
])
def test_overdue_starts_at_pacific_midnight(app, clock, due, before, after):
    clock(before)
    client = login(app)
    submit(client, title="Boundary", scheduled_date=due)
    assert "Due today" in client.get("/").text
    assert "UNFINISHED" not in client.get("/").text
    clock(after)
    assert "1 day overdue" in client.get("/").text


def test_populated_phase_three_upgrade(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "phase-three.sqlite3"))
    application = create_app({"TESTING": True, "SECRET_KEY": "upgrade-test-" * 4})
    cli(application, "db", "upgrade", "846c0aa349f1")
    with application.app_context(), db.engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO users (id, username, password_hash) VALUES (1, 'owner', 'unused')"
        )
        connection.exec_driver_sql(
            "INSERT INTO reminders (id, owner_id, title, scheduled_date, repeat_unit, created_at, updated_at) "
            "VALUES (11, 1, 'Prior series', '2027-11-01', 'month', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        )
        connection.exec_driver_sql(
            "INSERT INTO reminders (id, owner_id, title, scheduled_date, series_id, created_at, updated_at) "
            "VALUES (12, 1, 'Prior revision', '2028-01-01', 11, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        )
        connection.exec_driver_sql(
            "INSERT INTO occurrence_exceptions (reminder_id, original_date, scheduled_date, skipped, overrides) "
            "VALUES (11, '2027-11-01', '2027-11-03', 0, '{\"title\": \"Prior move\"}'), "
            "(11, '2027-12-01', NULL, 1, NULL)"
        )
    cli(application, "db", "upgrade")
    cli(application, "db", "check")
    with application.app_context():
        assert db.session.get(Reminder, 12).series_id == 11
        rows = list(db.session.scalars(db.select(HistoryEvent).order_by(HistoryEvent.original_date)))
        assert [(row.kind, row.title, row.occurred_at) for row in rows] == [
            ("rescheduled", "Prior move", None), ("skipped", "Prior series", None),
        ]
        events = calendar_events(1, date(2027, 11, 1), date(2027, 12, 31))
        assert events[date(2027, 11, 3)][0].title == "Prior move"
        assert events[date(2027, 12, 1)][0].skipped
