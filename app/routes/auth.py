# app/routes/auth.py
from hmac import compare_digest
from time import time

from flask import Blueprint, abort, current_app, redirect, render_template, request, session, url_for

from ..accounts import account_exists, authenticate, create_first_account, session_token, session_user
from ..services.login_throttle import reserve_attempt

bp = Blueprint("auth", __name__)


def registration_open():
    return len(current_app.config["REGISTRATION_SETUP_CODE"]) >= 32 and not account_exists()


@bp.route("/register", methods=["GET", "POST"])
def register():
    if not registration_open():
        abort(404)
    if request.method == "GET":
        return render_template("register.html")

    retry_after = reserve_attempt(request.remote_addr or "unknown")
    if retry_after:
        return render_template("register.html", error="Too many attempts. Try again shortly."), 429, {
            "Retry-After": str(retry_after),
        }
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    code = request.form.get("setup_code", "")
    if not compare_digest(code.encode(), current_app.config["REGISTRATION_SETUP_CODE"].encode()):
        error = "Invalid setup code."
        status = 403
    elif not 1 <= len(username) <= 64 or not 12 <= len(password) <= 256:
        error = "Use a username of 1–64 characters and a password of 12–256 characters."
        status = 422
    elif password != request.form.get("confirm_password"):
        error = "Passwords must match."
        status = 422
    else:
        if not create_first_account(username, password):
            abort(404)
        return redirect(url_for("auth.login"), code=303)
    return render_template("register.html", error=error, username=username), status


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        retry_after = reserve_attempt(request.remote_addr or "unknown")
        if retry_after:
            return (
                render_template("login.html", error="Too many sign-in attempts. Try again shortly."),
                429,
                {"Retry-After": str(retry_after)},
            )
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if 1 <= len(username) <= 64 and 1 <= len(password) <= 256:
            user = authenticate(username, password)
            if user:
                session.clear()
                session.permanent = True
                session.update(user_id=user.id, account_token=session_token(user), signed_in_at=int(time()))
                return redirect(url_for("main.dashboard"))
        return render_template("login.html", error="Invalid username or password."), 401
    if current_user():
        return redirect(url_for("main.dashboard"))
    return render_template("login.html", registration_open=registration_open())


def current_user():
    issued = session.get("signed_in_at")
    lifetime = current_app.permanent_session_lifetime.total_seconds()
    if not isinstance(issued, int) or not 0 <= time() - issued < lifetime:
        return None
    return session_user(session.get("user_id"), session.get("account_token"))


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))
