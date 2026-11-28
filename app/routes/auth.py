# app/routes/auth.py
from time import time

from flask import Blueprint, current_app, redirect, render_template, request, session, url_for

from ..accounts import authenticate, session_token, session_user
from ..services.login_throttle import reserve_attempt

bp = Blueprint("auth", __name__)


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
    return render_template("login.html")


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
