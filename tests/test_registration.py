# tests/test_registration.py
from app import create_app
from app.accounts import create_first_account
from app.extensions import db
from app.models import User
from test_reminders import PASSWORD, cli, token


def test_first_account_registration(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "registration.sqlite3"))
    monkeypatch.delenv("REGISTRATION_SETUP_CODE", raising=False)
    app = create_app({"TESTING": True, "SECRET_KEY": "test-" * 10})
    cli(app, "db", "upgrade")
    client = app.test_client()
    assert client.get("/register").status_code == 404
    assert "Create your account" not in client.get("/login").text

    code = "setup-for-test-" * 3
    app.config["REGISTRATION_SETUP_CODE"] = code
    assert "Create your account" in client.get("/login").text
    csrf = token(client.get("/register"))
    fields = {"username": "carlos", "password": PASSWORD, "confirm_password": PASSWORD, "setup_code": code}
    assert client.post("/register", data=fields).status_code == 400
    fields["csrf_token"] = csrf
    assert client.post("/register", data={**fields, "setup_code": "wrong"}).status_code == 403
    assert client.post("/register", data={**fields, "password": "short"}).status_code == 422
    assert client.post("/register", data={**fields, "confirm_password": "wrong"}).status_code == 422
    response = client.post("/register", data=fields)
    assert response.status_code == 303
    assert response.location == "/login"
    assert client.get("/register").status_code == 404
    assert client.post("/register", data=fields).status_code == 404
    assert "Create your account" not in client.get("/login").text

    with app.app_context():
        assert not create_first_account("other", PASSWORD)
        user = db.session.scalars(db.select(User)).one()
        assert (user.id, user.username) == (1, "carlos")
        assert user.password_hash != PASSWORD

    response = client.post("/login", data={
        "username": "carlos", "password": PASSWORD, "csrf_token": token(client.get("/login")),
    })
    assert response.location == "/"
