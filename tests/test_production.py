# tests/test_production.py
from contextlib import closing
from hashlib import sha256

import pytest
from sqlalchemy import URL
from werkzeug.security import generate_password_hash

from app import create_app
from app.backup import database_manifest, open_readonly
from app.extensions import db
from app.models import LoginAttempt, User
from scripts.prepare_production import production_database, runtime_check, try_migrate
from test_attachments import image_data, upload
from test_payments import make_plan, record
from test_reminders import PASSWORD, app, cli, login, token


@pytest.mark.parametrize("isolated_edge", [False, True])
def test_production_proxy_cookie_headers_and_spoofing(tmp_path, monkeypatch, isolated_edge):
    monkeypatch.setenv("APP_ENV", "production")
    application = create_app({
        "TESTING": True, "SECRET_KEY": "production-test-secret-" * 3,
        "SQLALCHEMY_DATABASE_URI": URL.create("sqlite", database=str(tmp_path / "proxy.sqlite3")),
        "TRUSTED_HOSTS": ["reminder.test"],
        "TRUSTED_PROXY_NETWORKS": "" if isolated_edge else "10.20.30.0/24",
        "TRUST_ISOLATED_HTTP_EDGE": isolated_edge,
    })
    cli(application, "db", "upgrade")
    with application.app_context():
        db.session.add(User(username="owner", password_hash=generate_password_hash(PASSWORD)))
        db.session.commit()

    url = "http://reminder.test"
    trusted = {"REMOTE_ADDR": "10.20.30.9"}
    headers = {"X-Forwarded-For": "203.0.113.77, 198.51.100.8", "X-Forwarded-Proto": "https"}
    client = application.test_client()
    assert client.get("/login", base_url=url, headers=headers, environ_overrides={"REMOTE_ADDR": "192.0.2.9"}).status_code == 400
    if isolated_edge:
        headers["X-Real-IP"] = "198.51.100.8"
        headers["X-Forwarded-For"] = "203.0.113.77"
        invalid = {**headers, "X-Real-IP": "198.51.100.8, 203.0.113.77"}
        assert client.get("/login", base_url=url, headers=invalid).status_code == 400
    assert client.get("/healthz", base_url=url).status_code == 200
    assert client.get("/healthz", base_url="http://unapproved.test").status_code == 400
    page = client.get("/login", base_url=url, headers=headers, environ_overrides=trusted)
    assert page.status_code == 200
    assert page.headers["Strict-Transport-Security"] == "max-age=31536000"
    assert page.headers["X-Frame-Options"] == "DENY"
    assert page.headers["Cache-Control"] == "private, no-store"
    assert page.headers["Referrer-Policy"] == "same-origin"
    assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
    response = client.post(
        "/login", base_url=url, headers={**headers, "Referer": "https://reminder.test/login"},
        environ_overrides=trusted, data={"username": "owner", "password": PASSWORD, "csrf_token": token(page)},
    )
    assert response.status_code == 302
    cookie = response.headers["Set-Cookie"]
    assert all(flag in cookie for flag in ("Secure", "HttpOnly", "SameSite=Lax"))
    with application.app_context():
        assert db.session.scalar(db.select(LoginAttempt.client_key)) == sha256(b"198.51.100.8").hexdigest()


def test_database_lock_returns_retryable_response(app):
    client = login(app)
    csrf = token(client.get("/reminders/new"))
    with app.app_context(), db.engine.connect() as blocker:
        assert blocker.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert blocker.exec_driver_sql("PRAGMA busy_timeout").scalar_one() == 5000
        assert blocker.exec_driver_sql("PRAGMA journal_mode").scalar_one() == "delete"
        blocker.exec_driver_sql("BEGIN IMMEDIATE")
        response = client.post("/reminders/new", data={
            "title": "Blocked reminder", "scheduled_date": "2026-11-28", "csrf_token": csrf,
        })
        blocker.rollback()
    assert response.status_code == 503 and response.headers["Retry-After"] == "5"
    assert "Try again shortly" in response.text and "Traceback" not in response.text


def test_restore_populated_backup_and_restart(tmp_path, monkeypatch):
    live, archive, recovery = [tmp_path / name for name in ("live", "archive", "recovery")]
    for path in (live, archive, recovery):
        path.mkdir(mode=0o700)
    active_db, restored_db = live / "reminder.sqlite3", recovery / "restored.sqlite3"
    monkeypatch.setenv("DATABASE_PATH", str(active_db))
    monkeypatch.setenv("DATABASE_STORAGE_ROOT", str(live))
    settings = {"TESTING": True, "SECRET_KEY": "restore-fixture-only-" * 4}
    application = create_app(settings)
    cli(application, "db", "upgrade")
    with application.app_context():
        db.session.add(User(username="owner", password_hash=generate_password_hash(PASSWORD)))
        db.session.commit()
    client = login(application)
    make_plan(client, start="2027-11-01")
    assert record(client, "2027-11-01", "25", finish=True).status_code == 303
    assert record(client, "2027-12-01", "10", "independent").status_code == 303
    sample = image_data("PNG")
    assert upload(client, "/details/1?payment=1", ("receipt.png", sample)).status_code == 303
    detail = "/details/1"
    csrf = token(client.get(detail))
    assert client.post(detail, data={"action": "notes", "notes": "Preserve this", "csrf_token": csrf}).status_code == 303
    assert client.post(detail, data={
        "action": "add_link", "url": "https://example.test/", "csrf_token": csrf,
    }).status_code == 303
    unrelated = archive / "manual.sqlite3"
    unrelated.touch()
    cli(application, "backup-rotate", str(archive), "--keep", "1")
    cli(application, "backup-rotate", str(archive), "--keep", "1")
    managed = list(archive.glob("reminder-*.sqlite3"))
    assert len(managed) == 1 and unrelated.exists()
    cli(application, "restore-db", str(managed[0]), str(restored_db))
    with closing(open_readonly(restored_db)) as restored, closing(open_readonly(active_db)) as active:
        counts, balances, checksums = database_manifest(restored)
        assert (counts, balances, checksums) == database_manifest(active)
        assert tuple(counts[name] for name in ("users", "reminders", "occurrence_completions", "payments",
                                                "reminder_links", "attachments", "attachment_contents")) == (1, 1, 1, 2, 1, 1, 1)
        assert balances == [(1, "USD", 30000, 3500)]
        assert checksums == [(1, sha256(sample).digest())]
    assert application.test_cli_runner().invoke(args=["restore-db", str(managed[0]), str(active_db)]).exit_code == 1
    live_restart = login(create_app(settings))
    assert live_restart.get("/attachments/1/download").data == sample
    assert "USD 265.00 remaining" in live_restart.get("/").text
    monkeypatch.setenv("DATABASE_PATH", str(restored_db))
    restarted = create_app(settings)
    cli(restarted, "db", "check")
    restored_client = login(restarted)
    assert restored_client.get("/attachments/1/download").data == sample
    assert "Preserve this" in restored_client.get(detail).text
    assert "USD 265.00 remaining" in restored_client.get("/").text


def test_populated_current_schema_preflight_keeps_data(app, monkeypatch):
    client = login(app)
    make_plan(client)
    runtime_check()
    path, root = production_database()
    try_migrate(app, path, root, initialized=False)
    assert "Payment plan" in client.get("/reminders").text
    monkeypatch.setenv("DATABASE_PATH", "relative.sqlite3")
    try:
        production_database()
    except ValueError as error:
        assert "absolute" in str(error)
    else:
        raise AssertionError("relative production database accepted")


def test_unexpected_exception_does_not_log_private_values(tmp_path, caplog):
    application = create_app({
        "SECRET_KEY": "exception-fixture-only-" * 4,
        "SQLALCHEMY_DATABASE_URI": URL.create("sqlite", database=str(tmp_path / "errors.sqlite3")),
    })

    @application.get("/failure")
    def failed_request():
        raise RuntimeError("private synthetic secret")

    response = application.test_client().get("/failure")
    assert response.status_code == 500
    assert "An unexpected error occurred" in response.text
    assert "private synthetic secret" not in response.text + caplog.text
    assert "failed_request (RuntimeError)" in caplog.text
