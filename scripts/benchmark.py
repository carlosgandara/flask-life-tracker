# scripts/benchmark.py
"""Run from the repository root with python -m scripts.benchmark."""
import argparse
import json
import platform
import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter, time

from sqlalchemy import URL, event

from app import create_app
from app.accounts import session_token
from app.extensions import db
from app.models import HistoryEvent, OccurrenceCompletion, Payment, Reminder, User
from app.routes import calendar, main
from app.services.calendar import PACIFIC

TODAY = date(2026, 11, 28)
NOW = datetime(2026, 11, 28, 19, tzinfo=UTC).replace(tzinfo=None)
PATHS = {"dashboard": "/", "calendar": "/calendar?view=month&date=2026-11-28", "history": "/history"}


def seed(size):
    owner = User(id=1, username="benchmark", password_hash="synthetic")
    db.session.add(owner)
    db.session.flush()
    schedules, actions, completions, payments = [], [], [], []
    for key in range(1, size + 1):
        due = TODAY + timedelta(days=(key % 150) - 100)
        expected = 2500 if key % 4 == 0 else None
        schedule = dict(id=key, owner_id=1, title=f"Synthetic reminder {key}", scheduled_date=due,
                        repeat_unit=(None, "week", "month", "year")[key % 4], repeat_interval=1,
                        expected_cents=expected, obligation_cents=30000 if key % 8 == 0 else None)
        schedules.append(schedule)
        if key % 5 == 0 and due <= TODAY:
            actions.append(dict(id=key, owner_id=1, reminder_id=key, kind="completed",
                                original_date=due, scheduled_date=due, title=schedule["title"], occurred_at=NOW))
            completions.append(dict(reminder_id=key, owner_id=1, original_date=due, scheduled_date=due,
                                    completed_at=NOW, event_id=key))
        if expected and due <= TODAY and key % 3 == 0:
            event_id = size + key
            actions.append(dict(id=event_id, owner_id=1, reminder_id=key, kind="payment_recorded",
                                original_date=due, scheduled_date=due, title=schedule["title"], occurred_at=NOW))
            payments.append(dict(owner_id=1, reminder_id=key, original_date=due, scheduled_date=due,
                                 amount_cents=2500, expected_cents=expected, currency="USD", paid_at=NOW,
                                 idempotency_key=f"benchmark-{key}", event_id=event_id))
    for model, rows in ((Reminder, schedules), (HistoryEvent, actions), (OccurrenceCompletion, completions), (Payment, payments)):
        if rows:
            db.session.execute(db.insert(model), rows)
    db.session.commit()
    return session_token(owner)


def measure(size, runs):
    with TemporaryDirectory(prefix="reminder-benchmark-") as folder:
        app = create_app({
            "TESTING": True, "SECRET_KEY": "benchmark-secret-local-only-" * 2,
            "SQLALCHEMY_DATABASE_URI": URL.create("sqlite", database=str(Path(folder) / "bench.sqlite3")),
        })
        result = app.test_cli_runner().invoke(args=["db", "upgrade"])
        if result.exit_code:
            raise RuntimeError(result.output) from result.exception
        with app.app_context():
            stamp = seed(size)
            engine = db.engine
        client = app.test_client()
        with client.session_transaction() as cookie:
            cookie.update(user_id=1, account_token=stamp, signed_in_at=int(time()))

        def count(_, __, sql, *args):
            statements.append(sql)

        rows = {}
        statements = []
        event.listen(engine, "before_cursor_execute", count)
        try:
            for label, path in PATHS.items():
                samples = []
                for index in range(runs + 1):
                    statements.clear()
                    start = perf_counter()
                    response = client.get(path)
                    elapsed = perf_counter() - start
                    assert response.status_code == 200
                    assert all("attachment_contents" not in sql.lower() for sql in statements)
                    assert all(sql.lstrip().split()[0].upper() in {"SELECT", "WITH"} for sql in statements), statements
                    if index:
                        samples.append(elapsed * 1000)
                rows[label] = dict(median_ms=round(median(samples), 1), queries=len(statements), bytes=len(response.data))
        finally:
            event.remove(engine, "before_cursor_execute", count)
            engine.dispose()
        return rows


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", nargs="+", type=int, default=[100, 1000, 10000])
    parser.add_argument("--runs", type=int, default=3)
    args = parser.parse_args()
    if args.runs < 1 or min(args.sizes) < 1:
        parser.error("sizes and runs must be positive")
    main.pacific_now = calendar.pacific_now = lambda: NOW.replace(tzinfo=UTC).astimezone(PACIFIC)
    print(json.dumps({"system": platform.platform(), "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
                      "runs": args.runs, "warmup": 1}), flush=True)
    for size in args.sizes:
        print(json.dumps({"series": size, **measure(size, args.runs)}), flush=True)


if __name__ == "__main__":
    run()
