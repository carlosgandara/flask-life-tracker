# scripts/concurrent_probe.py
"""Measure mixed authenticated requests against a temporary SQLite database."""
import argparse
import json
import os
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO
from math import ceil
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter, time

from PIL import Image
from sqlalchemy import URL

from app import create_app
from app.extensions import db
from app.models import Attachment, AttachmentContent, Reminder
from app.routes import calendar, main
from app.services.calendar import PACIFIC
from scripts.benchmark import TODAY, seed


def peak_rss_bytes():
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("faults", wintypes.DWORD),
                        ("peak_working_set", ctypes.c_size_t), ("remaining", ctypes.c_size_t * 7)]

        information = Counters()
        information.size = ctypes.sizeof(information)
        if ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(-1), ctypes.byref(information), information.size):
            return information.peak_working_set
        return None
    import resource
    import sys

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)


def probe(folder, workers, rounds):
    app = create_app({
        "TESTING": True, "SECRET_KEY": "concurrency-probe-fixture-" * 3,
        "SQLALCHEMY_DATABASE_URI": URL.create("sqlite", database=str(Path(folder) / "probe.sqlite3")),
    })
    migration = app.test_cli_runner().invoke(args=["db", "upgrade"])
    if migration.exit_code:
        raise RuntimeError(migration.output) from migration.exception
    photo = BytesIO()
    with Image.new("RGB", (32, 32), "#234567") as image:
        image.save(photo, format="PNG")
    data = photo.getvalue()
    with app.app_context():
        stamp = seed(100)
        engine = db.engine
        db.session.execute(db.insert(Reminder), [
            dict(id=101 + index, owner_id=1, title=f"Probe {index}", scheduled_date=TODAY,
                 expected_cents=2500, obligation_cents=10000) for index in range(rounds * 2)
        ])
        db.session.add(Attachment(id=1, owner_id=1, reminder_id=101, filename="probe.png",
                                  content_type="image/png", size_bytes=len(data)))
        db.session.flush()
        db.session.add(AttachmentContent(attachment_id=1, data=data))
        db.session.commit()

    def task(work):
        operation, index = work
        client = app.test_client()
        with client.session_transaction() as session:
            session.update(user_id=1, account_token=stamp, signed_in_at=int(time()))
        csrf = None
        if operation in {"complete", "payment", "upload"}:
            csrf = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/reminders/new").text)[1]
        start = perf_counter()
        if operation == "dashboard":
            response = client.get("/")
        elif operation == "calendar":
            response = client.get(f"/calendar?view=month&date={TODAY}")
        elif operation == "complete":
            response = client.post(f"/reminders/{101 + index}/occurrences/{TODAY}/complete", data={"csrf_token": csrf})
        elif operation == "payment":
            response = client.post(f"/payments/record/{101 + rounds + index}?occurrence={TODAY}", data={
                "csrf_token": csrf, "amount": "25.00", "idempotency_key": f"probe-payment-{index:08}",
            })
        elif operation == "upload":
            response = client.post("/details/101/upload", data={"csrf_token": csrf, "files": (BytesIO(data), "probe.png")})
        else:
            response = client.get("/attachments/1/download")
            if response.status_code == 200:
                assert response.data == data
        return operation, (perf_counter() - start) * 1000, response.status_code

    main.pacific_now = calendar.pacific_now = lambda: datetime.combine(TODAY, datetime.min.time(), tzinfo=PACIFIC)
    names = ("dashboard", "calendar", "complete", "payment", "upload", "download")
    work = [(name, index) for index in range(rounds) for name in names]
    before = perf_counter()
    results = defaultdict(list)
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for operation, elapsed, status in pool.map(task, work):
                results[operation].append((elapsed, status))
    finally:
        engine.dispose()
    duration = perf_counter() - before
    report = {}
    for operation, entries in results.items():
        times = sorted(elapsed for elapsed, _ in entries)
        report[operation] = {
            "median_ms": round(median(times), 1), "p95_ms": round(times[ceil(.95 * len(times)) - 1], 1),
            "statuses": {code: sum(status == code for _, status in entries) for _, code in entries},
        }
    print(json.dumps({
        "workers": workers, "measured_requests": len(work), "seconds_including_setup_requests": round(duration, 2),
        "measured_requests_per_second": round(len(work) / duration, 2),
        "sqlite_lock_errors": sum(status == 503 for entries in results.values() for _, status in entries),
        "peak_process_rss_bytes": peak_rss_bytes(), "operations": report,
    }, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--rounds", type=int, default=10)
    args = parser.parse_args()
    if min(args.workers, args.rounds) < 1:
        parser.error("workers and rounds must be positive")
    with TemporaryDirectory(prefix="reminder-concurrent-") as temp:
        probe(temp, args.workers, args.rounds)
