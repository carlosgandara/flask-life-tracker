# tests/test_dashboard.py
from datetime import date, timedelta
from io import BytesIO

from app.extensions import db
from app.models import Attachment, Reminder, ReminderLink
from test_attachments import image_data
from test_completion import clock
from test_reminders import app, login, submit, token


def test_dashboard_queues_and_current_month_finance(app, clock):
    client = login(app)
    for title, due, amount, currency in [
        ("Old open task", "2027-08-01", "", "USD"),
        ("Today task", "2028-01-04", "", "USD"),
        ("Upcoming USD", "2028-01-08", "25", "USD"),
        ("Upcoming CAD", "2028-01-09", "35", "CAD"),
        ("Outside upcoming window", "2028-01-19", "", "USD"),
    ]:
        assert submit(client, title=title, scheduled_date=due, expected_cents=amount, currency=currency).status_code == 303
    response = client.get("/?date=2028-08-01")
    assert response.status_code == 200
    body = response.text
    assert all(text in body for text in ("Old open task", "UNFINISHED", "Today task", "Upcoming USD", "Upcoming CAD"))
    assert "Outside upcoming window" not in body
    assert "Payments in January 2028" in body and "Payments in August 2028" not in body
    assert "USD 25.00" in body and "CAD 35.00" in body
    assert "/reminders/new?date=2028-01-04" in body
    assert client.get("/settings").status_code == 200


def test_large_queues_are_paginated_without_losing_old_occurrences(app, clock):
    client = login(app)
    with app.app_context():
        db.session.execute(db.insert(Reminder), [
            {"owner_id": 1, "scheduled_date": date(2027, 12, 1) + timedelta(days=index), "title": f"Queue item {index:02}"}
            for index in range(20)
        ])
        db.session.commit()
    first = client.get("/").text
    second = client.get("/?unfinished=2").text
    assert "Queue item 00" in first and "Queue item 19" not in first
    assert "Queue item 00" not in second and "Queue item 19" in second
    assert "Unfinished reminders <span class=\"total\">20" in first
    assert "Queue item 19" in client.get("/calendar?view=day&date=2028-01-04&page=2").text


def test_create_with_optional_link_and_attachment_is_atomic(app, clock):
    client = login(app)
    path = "/reminders/new?date=2028-01-04"
    csrf = token(client.get(path))

    def create(url, file):
        return client.post(path, data={
            "csrf_token": csrf, "title": "With optional details", "scheduled_date": "2028-01-04",
            "website": url, "files": (BytesIO(file), "reference.png"),
        }, content_type="multipart/form-data")
    invalid = create("javascript:alert(1)", b"invalid image")
    assert invalid.status_code == 422 and 'id="website-error"' in invalid.text and 'id="files-error"' in invalid.text
    with app.app_context():
        assert db.session.scalar(db.select(Reminder)) is None
    assert create("https://example.org/", image_data("PNG")).status_code == 303
    with app.app_context():
        assert db.session.scalar(db.select(ReminderLink)).url == "https://example.org/"
        assert db.session.scalar(db.select(Attachment)).filename == "reference.png"
