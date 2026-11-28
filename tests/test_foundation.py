# tests/test_foundation.py
import re
from datetime import timedelta

import pytest
from sqlalchemy import URL
from werkzeug.security import check_password_hash

from app import create_app
from app.extensions import db
from app.models import User

PASSWORD = "example passphrase for tests"


@pytest.fixture
def application(tmp_path):
    return create_app({
        "TESTING": True,
        "SECRET_KEY": "test-only-key-not-for-production" * 2,
        "SQLALCHEMY_DATABASE_URI": URL.create("sqlite", database=str(tmp_path / "test.sqlite3")),
    })


def migrate_and_provision(application):
    runner = application.test_cli_runner()
    result = runner.invoke(args=["db", "upgrade"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(args=["set-account", "owner"], input=f"{PASSWORD}\n{PASSWORD}\n")
    assert result.exit_code == 0, result.output


def csrf_token(response):
    return re.search(r'name="csrf_token" value="([^"]+)"', response.text)[1]


def test_initial_migration_and_persistence(application):
    assert application.test_client().get("/healthz").status_code == 503
    migrate_and_provision(application)
    recreated = create_app(dict(application.config))
    assert recreated.test_client().get("/healthz").json == {"status": "ok"}
    with recreated.app_context(), db.engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
        assert connection.exec_driver_sql("PRAGMA journal_mode").scalar_one() == "delete"
        user = db.session.get(User, 1)
        assert user.password_hash != PASSWORD
        assert check_password_hash(user.password_hash, PASSWORD)
    result = recreated.test_cli_runner().invoke(args=["db", "check"])
    assert result.exit_code == 0, result.output


def test_login_logout_csrf_and_cookies(application):
    migrate_and_provision(application)
    client = application.test_client()
    assert client.get("/").location == "/login"
    assert client.post("/login").status_code == 400
    token = csrf_token(client.get("/login"))
    credentials = {"username": "owner", "csrf_token": token}
    assert client.post("/login", data={**credentials, "password": "wrong"}).status_code == 401
    response = client.post("/login", data={**credentials, "password": PASSWORD})
    assert response.location == "/"
    cookie = response.headers["Set-Cookie"]
    assert all(flag in cookie for flag in ("Secure", "HttpOnly", "SameSite=Lax"))
    dashboard = client.get("/")
    assert "Signed in as owner" in dashboard.text
    assert client.get("/logout").status_code == 405
    assert client.post("/logout").status_code == 400
    assert client.post("/logout", data={"csrf_token": csrf_token(dashboard)}).location == "/login"
    assert client.get("/").location == "/login"


def test_account_reset_invalidates_existing_session(application):
    migrate_and_provision(application)
    client = application.test_client()
    token = csrf_token(client.get("/login"))
    client.post("/login", data={"username": "owner", "password": PASSWORD, "csrf_token": token})
    assert client.get("/").status_code == 200
    new_password = "new example passphrase for tests"
    result = application.test_cli_runner().invoke(
        args=["set-account", "owner"], input=f"{new_password}\n{new_password}\n",
    )
    assert result.exit_code == 0, result.output
    assert client.get("/").location == "/login"


def test_login_rate_limit_and_window_reset(application, monkeypatch):
    from app.services import login_throttle

    migrate_and_provision(application)
    monkeypatch.setattr(login_throttle, "time", lambda: 3_000)
    client = application.test_client()
    fields = {"username": "owner", "password": "wrong", "csrf_token": csrf_token(client.get("/login"))}
    for _ in range(login_throttle.MAX_ATTEMPTS):
        assert client.post("/login", data=fields).status_code == 401
    blocked = client.post("/login", data={**fields, "password": PASSWORD})
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"] == "300"
    monkeypatch.setattr(login_throttle, "time", lambda: 3_300)
    assert client.post("/login", data={**fields, "password": PASSWORD}).status_code == 302


def test_session_expiration_and_prompt_only_password(application):
    migrate_and_provision(application)
    client = application.test_client()
    login = client.post("/login", data={
        "username": "owner", "password": PASSWORD, "csrf_token": csrf_token(client.get("/login")),
    })
    assert "Expires=" in login.headers["Set-Cookie"]
    application.config["PERMANENT_SESSION_LIFETIME"] = timedelta(seconds=-1)
    assert client.get("/").location == "/login"
    result = application.test_cli_runner().invoke(args=["set-account", "owner", "--password", PASSWORD])
    assert result.exit_code == 2


def test_session_absolute_expiration_even_after_cookie_write(application, monkeypatch):
    from app.routes import auth

    migrate_and_provision(application)
    now = 100_000
    monkeypatch.setattr(auth, "time", lambda: now)
    client = application.test_client()
    client.post("/login", data={
        "username": "owner", "password": PASSWORD, "csrf_token": csrf_token(client.get("/login")),
    })
    now += 7 * 3600
    with client.session_transaction() as session:
        session["other"] = "changed"
    assert client.get("/").status_code == 200
    now += 3600
    assert client.get("/").location == "/login"
