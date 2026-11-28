# app/accounts.py
from hashlib import sha256
from hmac import compare_digest

import click
from flask.cli import with_appcontext
from sqlalchemy import insert, literal, select
from werkzeug.security import check_password_hash, generate_password_hash

from .extensions import db
from .models import User


def session_token(user):
    return sha256(user.password_hash.encode()).hexdigest()


def authenticate(username, password):
    user = db.session.scalar(db.select(User).where(User.username == username))
    if user and check_password_hash(user.password_hash, password):
        return user
    return None


def session_user(user_id, token):
    if not isinstance(user_id, int) or not isinstance(token, str):
        return None
    user = db.session.get(User, user_id)
    if user and compare_digest(session_token(user), token):
        return user
    return None


def account_exists():
    return db.session.scalar(select(select(User.id).exists()))


def create_first_account(username, password):
    statement = insert(User).from_select(
        ["id", "username", "password_hash"],
        select(literal(1), literal(username), literal(generate_password_hash(password)))
        .where(~select(User.id).exists()),
    ).returning(User.id)
    account_id = db.session.scalar(statement)
    db.session.commit()
    return account_id is not None


@click.command("set-account")
@click.argument("username")
@with_appcontext
def set_account(username):
    """Create the personal account or reset its password."""
    username = username.strip()
    password = click.prompt("Password", hide_input=True, confirmation_prompt=True)
    if not 1 <= len(username) <= 64 or not 12 <= len(password) <= 256:
        raise click.ClickException("Use a username of 1–64 characters and a password of 12–256 characters.")
    user = db.session.get(User, 1)
    if user is None:
        user = User(id=1)
        db.session.add(user)
    user.username = username
    user.password_hash = generate_password_hash(password)
    db.session.commit()
    click.echo("Account saved.")
