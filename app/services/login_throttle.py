# app/services/login_throttle.py
from hashlib import sha256
from time import time

from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import LoginAttempt

WINDOW_SECONDS = 300
MAX_ATTEMPTS = 10


def reserve_attempt(address):
    now = int(time())
    window = now // WINDOW_SECONDS
    client_key = sha256(address.encode()).hexdigest()
    db.session.execute(db.delete(LoginAttempt).where(LoginAttempt.window < window))
    key = {"client_key": client_key, "window": window}
    try:
        with db.session.begin_nested():
            db.session.add(LoginAttempt(**key, count=0))
            db.session.flush()
    except IntegrityError:
        # Another request can create this bucket first.
        pass
    result = db.session.execute(
        db.update(LoginAttempt).filter_by(**key)
        .where(LoginAttempt.count < MAX_ATTEMPTS)
        .values(count=LoginAttempt.count + 1)
    )
    db.session.commit()
    return 0 if result.rowcount else WINDOW_SECONDS - now % WINDOW_SECONDS
