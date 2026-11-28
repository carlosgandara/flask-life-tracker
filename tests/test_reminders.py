# tests/test_reminders.py
import re
import sqlite3
from contextlib import closing
from datetime import date, time

import pytest
from sqlalchemy import URL
from werkzeug.security import generate_password_hash

from app import create_app
from app.extensions import db
from app.models import Reminder, User

PASSWORD = "phase two test passphrase"
NEW_URL = "/reminders/new"


def token(response):
    return re.search(r'name="csrf_token" value="([^"]+)"', response.text)[1]


def cli(app, *args):
    result = app.test_cli_runner().invoke(args=list(args))
    assert result.exit_code == 0, (result.output, result.exception)


@pytest.fixture
def app(tmp_path, monkeypatch):
    database = tmp_path / "reminders.sqlite3"
    monkeypatch.setenv("DATABASE_PATH", str(database))
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_ID", "unused-environment")
    application = create_app({"TESTING": True, "SECRET_KEY": "test-" * 10})
    assert application.config["SQLALCHEMY_DATABASE_URI"] == URL.create("sqlite", database=str(database))
    cli(application, "db", "upgrade", "2b41d4456a60")
    with application.app_context():
        password_hash = generate_password_hash(PASSWORD)
        db.session.add_all([
            User(id=1, username="owner", password_hash=password_hash),
            User(id=2, username="other", password_hash=password_hash),
        ])
        db.session.commit()
    cli(application, "db", "upgrade")
    return application


def login(app, username="owner"):
    client = app.test_client()
    response = client.post("/login", data={
        "username": username, "password": PASSWORD, "csrf_token": token(client.get("/login")),
    })
    assert response.location == "/"
    return client


def submit(client, path=NEW_URL, **fields):
    return client.post(path, data={**fields, "csrf_token": token(client.get(path))})


def test_create_read_edit_and_delete(app):
    client = login(app)
    assert "No reminders yet" in client.get("/reminders").text
    response = submit(client, title="  Annual checkup  ", scheduled_date="2028-02-29", owner_id=2)
    assert response.status_code == 303
    with app.app_context():
        reminder = db.session.scalar(db.select(Reminder))
        reminder_id = reminder.id
        assert (reminder.title, reminder.owner_id, reminder.scheduled_date) == (
            "Annual checkup", 1, date(2028, 2, 29),
        )
        assert reminder.scheduled_time is reminder.category is reminder.notes is None
    edit_url = f"/reminders/{reminder_id}/edit"
    delete_url = f"/reminders/{reminder_id}/delete"
    assert "Annual checkup" in client.get(edit_url).text
    assert submit(
        client, edit_url, title="Pay insurance", scheduled_date="2028-03-01",
        scheduled_time="09:30", category="bill", notes="Review <receipt>",
    ).status_code == 303
    listing = client.get("/reminders?category=bill").text
    assert "Pay insurance" in listing and "9:30 AM Pacific" in listing
    assert "Review &lt;receipt&gt;" in listing
    assert "Pay insurance" not in client.get("/reminders?category=personal").text
    assert "Delete reminder?" in client.get(delete_url).text
    assert "Pay insurance" in client.get("/reminders").text
    assert client.post(delete_url).status_code == 400
    assert submit(client, delete_url).status_code == 303
    assert "Pay insurance" not in client.get("/reminders").text
    assert client.get(edit_url).status_code == 404
    with app.app_context():
        reminder = db.session.get(Reminder, reminder_id)
        assert reminder.deleted_at is not None
        assert reminder.scheduled_time == time(9, 30)


def test_invalid_input_does_not_create_or_update(app):
    client = login(app)
    assert client.post(NEW_URL).status_code == 400
    response = submit(
        client, title="   ", scheduled_date="2026-02-29", scheduled_time="24:01",
        category="invalid", notes="x" * 4001,
    )
    assert response.status_code == 422
    for field in ("title", "scheduled_date", "scheduled_time", "category", "notes"):
        assert f'id="{field}-error"' in response.text
    with app.app_context():
        assert db.session.scalar(db.select(Reminder)) is None
    assert submit(client, title="Keep this", scheduled_date="2026-12-01").status_code == 303
    assert submit(
        client, "/reminders/1/edit", title="x" * 121, scheduled_date="20261201",
    ).status_code == 422
    assert "Keep this" in client.get("/reminders").text


def test_non_owner_and_anonymous_access(app):
    owner = login(app)
    other = login(app, "other")
    assert submit(owner, title="Private", scheduled_date="2026-12-01").status_code == 303
    assert "Private" not in other.get("/reminders").text
    other_token = token(other.get(NEW_URL))
    anonymous = app.test_client()
    anonymous_token = token(anonymous.get("/login"))
    for path in ("/reminders", NEW_URL, "/reminders/1/edit", "/reminders/1/delete"):
        assert anonymous.get(path).location == "/login"
    for path in (NEW_URL, "/reminders/1/edit", "/reminders/1/delete"):
        assert anonymous.post(path, data={"csrf_token": anonymous_token}).location == "/login"
    for path in ("/reminders/1/edit", "/reminders/1/delete"):
        assert other.get(path).status_code == 404
        assert other.post(path, data={
            "csrf_token": other_token, "title": "Changed", "scheduled_date": "2026-12-02",
        }).status_code == 404
    assert "Private" in owner.get("/reminders").text


def test_backup_can_be_restored_from_another_location(app, tmp_path, monkeypatch):
    client = login(app)
    assert submit(client, title="In the backup", scheduled_date="2026-12-01").status_code == 303
    destination = tmp_path / "transfer.sqlite3"
    cli(app, "backup-db", str(destination))
    duplicate = app.test_cli_runner().invoke(args=["backup-db", str(destination)])
    assert duplicate.exit_code != 0
    with closing(sqlite3.connect(destination)) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    monkeypatch.setenv("DATABASE_PATH", str(destination))
    restored = create_app({"TESTING": True, "SECRET_KEY": "restore-test-" * 4})
    cli(restored, "db", "check")
    assert "In the backup" in login(restored).get("/reminders").text
