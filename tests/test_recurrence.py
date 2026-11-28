# tests/test_recurrence.py
from datetime import UTC, date, datetime, timedelta

import pytest

from app import create_app
from app.extensions import db
from app.models import OccurrenceException, Reminder
from app.services.calendar import PACIFIC, calendar_events
from app.services.recurrence import occurrence_dates
from test_reminders import app, cli, login, submit, token


@pytest.fixture(autouse=True)
def calendar_today(monkeypatch):
    # These Phase 3 cases exercise future schedules independently of Phase 4 carry-forward.
    monkeypatch.setattr("app.routes.calendar.pacific_now", lambda: datetime(2026, 11, 28, tzinfo=PACIFIC))
    monkeypatch.setattr("app.routes.main.pacific_now", lambda: datetime(2026, 11, 28, tzinfo=PACIFIC))


@pytest.mark.parametrize(("anchor", "end", "unit", "interval", "expected"), [
    ("2026-01-01", "2026-01-05", None, 1, ["2026-01-01"]),
    ("2026-01-01", "2026-01-05", "day", 1,
     ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04", "2026-01-05"]),
    ("2026-01-01", "2026-01-16", "week", 1, ["2026-01-01", "2026-01-08", "2026-01-15"]),
    ("2026-01-01", "2026-01-16", "week", 2, ["2026-01-01", "2026-01-15"]),
    ("2028-01-31", "2028-04-30", "month", 1, ["2028-01-31", "2028-02-29", "2028-03-31", "2028-04-30"]),
    ("2027-01-31", "2027-02-28", "month", 1, ["2027-01-31", "2027-02-28"]),
    ("2027-01-31", "2027-07-31", "month", 3, ["2027-01-31", "2027-04-30", "2027-07-31"]),
    ("2028-02-29", "2032-03-01", "year", 2, ["2028-02-29", "2030-02-28", "2032-02-29"]),
])
def test_rule_dates(anchor, end, unit, interval, expected):
    first, last = date.fromisoformat(anchor), date.fromisoformat(end)
    assert list(occurrence_dates(first, first, last, unit, interval)) == list(map(date.fromisoformat, expected))


def test_bounded_range_and_inclusive_end():
    first = date(1900, 1, 31)
    assert list(occurrence_dates(first, date(2099, 2, 1), date(2099, 4, 30), "month",
                                 until=date(2099, 3, 31))) == [date(2099, 2, 28), date(2099, 3, 31)]


def test_pacific_date_and_dst():
    winter = datetime(2026, 1, 1, 7, 59, tzinfo=UTC)
    summer = datetime(2026, 7, 1, 7, 0, tzinfo=UTC)
    assert winter.astimezone(PACIFIC).date() == date(2025, 12, 31)
    assert winter.astimezone(PACIFIC).utcoffset() == timedelta(hours=-8)
    assert summer.astimezone(PACIFIC).date() == date(2026, 7, 1)
    assert summer.astimezone(PACIFIC).utcoffset() == timedelta(hours=-7)


def test_calendar_views_and_virtual_occurrences(app):
    client = login(app)
    result = submit(client, title="Monthly bill", scheduled_date="2027-01-31", repeat_unit="month")
    assert result.status_code == 303
    dashboard = client.get("/?date=2026-11-28").text
    assert all(month in dashboard for month in ("November 2026", "December 2026", "January 2027"))
    yearly = client.get("/calendar?view=year&date=2027-02-01").text
    assert all(month in yearly for month in ("January", "February", "December"))
    assert "Monthly bill" in client.get("/calendar?view=month&date=2027-02-01").text
    assert "Monthly bill" in client.get("/calendar?view=week&date=2027-02-28").text
    assert 'value="2027-02-28"' in client.get("/reminders/new?date=2027-02-28").text
    assert client.get("/calendar?date=invalid").status_code == 400
    assert "Monthly bill" not in login(app, "other").get("/calendar?date=2027-02-01").text
    with app.app_context():
        assert len(list(db.session.scalars(db.select(Reminder)))) == 1
        assert db.session.scalar(db.select(OccurrenceException)) is None


def test_reschedule_skip_split_and_stop(app):
    client = login(app)
    submit(client, title="Original", scheduled_date="2027-01-31", repeat_unit="month")
    edit = "/reminders/1/edit?occurrence=2027-02-28"
    assert submit(client, edit, scope="one", title="Moved", scheduled_date="2026-12-30").status_code == 303
    assert "Moved" in client.get("/calendar?view=day&date=2026-12-30").text
    assert "Original" not in client.get("/calendar?view=day&date=2027-02-28").text
    delete = "/reminders/1/delete?occurrence=2027-01-31"
    assert submit(client, delete, scope="one").status_code == 303
    assert "Skipped" in client.get("/calendar?view=day&date=2027-01-31").text
    assert submit(
        client, "/reminders/1/edit?occurrence=2027-04-30",
        scope="future", title="New schedule", scheduled_date="2027-04-30", repeat_unit="month",
    ).status_code == 303
    with app.app_context():
        items = calendar_events(1, date(2027, 3, 1), date(2027, 6, 1))
        assert items[date(2027, 3, 31)][0].title == "Original"
        assert items[date(2027, 5, 31)][0].title == "New schedule"
        new_segment = items[date(2027, 5, 31)][0].segment_id
        assert items[date(2027, 5, 31)][0].series_id == 1
    assert submit(
        client, f"/reminders/{new_segment}/delete?occurrence=2027-05-31", scope="future",
    ).status_code == 303
    assert "New schedule" not in client.get("/calendar?view=day&date=2027-05-31").text
    assert "New schedule" in client.get("/calendar?view=day&date=2027-04-30").text


def test_series_conversion_validation_and_ownership(app):
    client = login(app)
    assert submit(
        client, title="Invalid", scheduled_date="2027-02-01", repeat_unit="day",
        repeat_interval="0", repeat_until="2027-01-31",
    ).status_code == 422
    submit(client, title="Recurring", scheduled_date="2027-02-01", repeat_unit="day")
    route = "/reminders/1/edit?occurrence=2027-02-02"
    other = login(app, "other")
    assert other.post(route, data={"csrf_token": token(other.get("/reminders/new"))}).status_code == 404
    assert submit(
        client, route, scope="series", title="Single", scheduled_date="2027-02-02",
    ).status_code == 303
    assert "Single" in client.get("/calendar?view=day&date=2027-02-01").text
    assert "Single" not in client.get("/calendar?view=day&date=2027-02-02").text


def test_phase_two_reminder_survives_upgrade(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "phase-two.sqlite3"))
    application = create_app({"TESTING": True, "SECRET_KEY": "migration-test-" * 4})
    cli(application, "db", "upgrade", "91bf372e1c8a")
    with application.app_context(), db.engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO users (id, username, password_hash) VALUES (1, 'owner', 'unused')"
        )
        connection.exec_driver_sql(
            "INSERT INTO reminders (id, owner_id, title, scheduled_date, created_at, updated_at) "
            "VALUES (17, 1, 'Saved reminder', '2027-06-01', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        )
    cli(application, "db", "upgrade")
    cli(application, "db", "check")
    with application.app_context():
        events = calendar_events(1, date(2027, 6, 1), date(2027, 6, 30))
        assert set(events) == {date(2027, 6, 1)}
        assert events[date(2027, 6, 1)][0].series_id == 17
        assert events[date(2027, 6, 1)][0].title == "Saved reminder"
