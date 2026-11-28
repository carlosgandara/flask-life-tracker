# tests/test_attachments.py
import sqlite3
from contextlib import closing
from datetime import date
from io import BytesIO
from struct import pack
from zlib import crc32

import pytest
from PIL import Image
from pypdf import PdfWriter
from sqlalchemy import event

from app import create_app
from app.extensions import db
from app.models import Attachment, AttachmentContent, HistoryEvent, Payment, Reminder, ReminderLink
from app.validators.uploads import FILE_LIMIT
from test_completion import clock, post_action
from test_payments import make_plan, record
from test_reminders import app, cli, login, submit, token


DETAIL = "/details/1"
DAY = "/details/1?occurrence=2028-01-04"
RECEIPT = "/details/1?payment=1"


def setup_reminder(client, repeat=""):
    assert submit(client, title="Private reminder", scheduled_date="2028-01-04", repeat_unit=repeat).status_code == 303


def upload(client, detail, *files, description=""):
    parts = detail.split("?", 1)
    path = parts[0] + "/upload" + ("?" + parts[1] if len(parts) == 2 else "")
    csrf = token(client.get(detail))
    return client.post(path, data={
        "csrf_token": csrf, "files": [(BytesIO(content), name) for name, content in files],
        "description": description,
    }, content_type="multipart/form-data")


def image_data(kind):
    output = BytesIO()
    with Image.new("RGB", (8, 5), "#113355") as image:
        image.save(output, format=kind)
    return output.getvalue()


def pdf_data():
    output = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.write(output)
    return output.getvalue()


def test_series_and_occurrence_notes_are_independent_and_escaped(app, clock):
    client = login(app)
    setup_reminder(client, "day")
    assert submit(client, DETAIL, action="notes", notes="Shared <script>series</script>").status_code == 303
    assert submit(client, DAY, action="notes", notes="Date-specific <img>").status_code == 303
    assert submit(client, DETAIL, action="notes", notes="New shared <svg>").status_code == 303
    html = client.get(DAY).text
    assert "New shared &lt;svg&gt;" in html and "Date-specific &lt;img&gt;" in html
    assert "Date-specific" not in client.get("/details/1?occurrence=2028-01-05").text
    assert "Shared &lt;script&gt;series&lt;/script&gt;" in client.get("/history").text
    day = client.get("/calendar?view=day&date=2028-01-04").text
    assert "New shared &lt;svg&gt;" in day and "Date-specific &lt;img&gt;" in day
    assert submit(client, DAY, action="notes", notes="").status_code == 303
    assert "New shared" in client.get(DAY).text and "Date-specific" not in client.get(DAY).text


def test_multiple_scoped_links_and_removal(app, clock):
    client = login(app)
    setup_reminder(client, "day")
    for label, url in (("First", "https://example.com/one?x=1&y=2"), ("", "http://example.net/two")):
        assert submit(client, DETAIL, action="add_link", label=label, url=url).status_code == 303
    assert submit(client, DAY, action="add_link", label="<Private>", url="https://example.com/date").status_code == 303
    html = client.get(DAY).text
    assert all(part in html for part in ("First", "http://example.net/two", "&lt;Private&gt;", "noopener noreferrer", "x=1&amp;y=2"))
    assert "&lt;Private&gt;" not in client.get("/details/1?occurrence=2028-01-05").text
    assert submit(client, DAY, action="remove_link", link_id=1).status_code == 404
    assert submit(client, DETAIL, action="remove_link", link_id=1).status_code == 303
    with app.app_context():
        rows = list(db.session.scalars(db.select(ReminderLink).order_by(ReminderLink.id)))
        assert [(row.owner_id, row.original_date) for row in rows] == [(1, None), (1, date(2028, 1, 4))]


@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "data:text/html,hello", "file:///not-a-website", "//example.org",
    "https://", "https://user@example.org", "https://example.org/%0aother", "https://example.org:99999",
])
def test_rejects_unsafe_or_invalid_links(app, clock, url):
    client = login(app)
    setup_reminder(client)
    assert submit(client, DETAIL, action="add_link", url=url).status_code == 422
    with app.app_context():
        assert db.session.scalar(db.select(ReminderLink)) is None


def test_valid_image_and_pdf_upload_and_byte_integrity(app, clock):
    client = login(app)
    setup_reminder(client)
    files = [
        ("../receipt.jpeg", image_data("JPEG"), "image/jpeg"),
        ("screenshot.png", image_data("PNG"), "image/png"),
        ("another.webp", image_data("WEBP"), "image/webp"),
        ("document.html", pdf_data(), "application/pdf"),
    ]
    assert upload(client, DAY, *((name, data) for name, data, _ in files), description="Description <tag>").status_code == 303
    html = client.get(DAY).text
    assert "receipt.jpeg" in html and "../receipt" not in html and "Description &lt;tag&gt;" in html
    assert 'capture="environment"' in html
    assert "4 attachments" in client.get("/calendar?view=month&date=2028-01-04").text
    for number, (_, data, mime) in enumerate(files, 1):
        response = client.get(f"/attachments/{number}/download")
        assert response.status_code == 200 and response.data == data and response.mimetype == mime
        assert response.headers["Content-Disposition"].startswith("attachment")
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert "no-store" in response.headers["Cache-Control"]
    assert "document.pdf" in client.get("/attachments/4/download").headers["Content-Disposition"]
    assert client.get("/attachments/4/preview").status_code == 404
    preview = client.get("/attachments/1/preview")
    assert preview.data == files[0][1] and preview.headers["Content-Disposition"].startswith("inline")


@pytest.mark.parametrize(("filename", "data"), [
    ("wrong.png", b"<script>private content</script>"), ("image.svg", b'<svg xmlns="http://www.w3.org/2000/svg"/>'),
    ("run.exe", b"MZ executable"), ("damaged.pdf", b"%PDF-1.7\nnot a PDF\n%%EOF"),
    ("damaged.png", b"\x89PNG\r\n\x1a\n"), ("large.png", b"x" * (FILE_LIMIT + 1)),
])
def test_invalid_and_oversized_files_do_not_persist(app, clock, filename, data):
    client = login(app)
    setup_reminder(client)
    response = upload(client, DETAIL, ("valid.png", image_data("PNG")), (filename, data))
    assert response.status_code == 422
    with app.app_context():
        assert db.session.scalar(db.select(Attachment)) is None
        assert db.session.scalar(db.select(AttachmentContent)) is None


def test_dimensions_and_total_request_limit(app, clock):
    client = login(app)
    setup_reminder(client)
    png = image_data("PNG")
    png_header = b"IHDR" + pack(">II", 11_000, 5) + png[24:29]
    oversized = png[:12] + png_header + pack(">I", crc32(png_header)) + png[33:]
    response = upload(client, DETAIL, ("too-wide.png", oversized))
    assert response.status_code == 422 and "dimensions" in response.text
    app.config["ATTACHMENT_REQUEST_LIMIT"] = 1024
    response = upload(client, DETAIL, ("one.png", b"x" * 1500))
    assert response.status_code == 413


def test_authentication_isolation_and_attachment_removal(app, clock):
    owner, other = login(app), login(app, "other")
    setup_reminder(owner)
    data = image_data("PNG")
    assert upload(owner, DETAIL, ("private.png", data)).status_code == 303
    for mode in ("preview", "download"):
        path = f"/attachments/1/{mode}"
        assert app.test_client().get(path).location == "/login"
        assert other.get(path).status_code == 404
    assert other.get(DETAIL).status_code == 404
    csrf = token(other.get("/reminders/new"))
    assert other.post(DETAIL + "/upload", data={
        "csrf_token": csrf, "files": (BytesIO(data), "intruder.png"),
    }).status_code == 404
    assert other.post("/attachments/1/remove", data={"csrf_token": csrf}).status_code == 404
    assert "Confirm removal" in owner.get(DETAIL).text
    assert owner.post("/attachments/1/remove").status_code == 400
    assert post_action(owner, "/attachments/1/remove").status_code == 303
    assert owner.get("/attachments/1/download").status_code == 404
    with app.app_context():
        assert db.session.get(Attachment, 1) is None and db.session.get(AttachmentContent, 1) is None
        audit = db.session.scalar(db.select(HistoryEvent).where(HistoryEvent.kind == "attachment_removed"))
        assert audit.owner_id == 1 and audit.notes is None
    assert upload(owner, DETAIL, ("replacement.png", data)).status_code == 303
    assert owner.get("/attachments/1/download").status_code == 404


def test_receipt_preserved_after_completion_reversal_and_series_cancellation(app, clock):
    client = login(app)
    make_plan(client, start="2028-01-04")
    assert record(client, "2028-01-04", "25", finish=True).status_code == 303
    receipt = pdf_data()
    assert upload(client, RECEIPT, ("payment.pdf", receipt)).status_code == 303
    assert upload(client, DAY, ("personal.png", image_data("PNG"))).status_code == 303
    assert "personal.png" not in client.get(RECEIPT).text
    assert "Transaction attachments" in client.get("/history?kind=payment_recorded").text
    assert post_action(client, "/payments/1/reverse").status_code == 303
    assert submit(client, "/reminders/1/delete", scope="series").status_code == 303
    assert client.get("/attachments/1/download").data == receipt
    assert "personal.png" in client.get(DAY).text
    assert "payment.pdf" in client.get(RECEIPT).text
    with app.app_context():
        row = db.session.get(Attachment, 1)
        assert row.payment_id == 1 and row.original_date == date(2028, 1, 4)
        assert db.session.get(Payment, 2).reverses_id == row.payment_id


def test_rescheduled_skipped_attachments_share_stable_occurrence_scope(app, clock):
    client = login(app)
    setup_reminder(client, "month")
    assert upload(client, DAY, ("specific.png", image_data("PNG"))).status_code == 303
    assert submit(
        client, "/reminders/1/edit?occurrence=2028-01-04",
        scope="one", title="Moved", scheduled_date="2028-01-06",
    ).status_code == 303
    assert "1 attachment" in client.get("/calendar?view=day&date=2028-01-06").text
    assert submit(client, "/reminders/1/delete?occurrence=2028-01-04", scope="one").status_code == 303
    assert "specific.png" in client.get(DAY).text
    assert "specific.png" not in client.get("/details/1?occurrence=2028-02-04").text


def test_metadata_queries_are_lazy_and_backup_includes_blob(app, clock, tmp_path):
    client = login(app)
    setup_reminder(client)
    data = image_data("PNG")
    assert upload(client, DETAIL, ("kept.png", data)).status_code == 303
    statements = []

    def capture(_, __, statement, *args):
        statements.append(statement.lower())

    with app.app_context():
        engine = db.engine
    event.listen(engine, "before_cursor_execute", capture)
    try:
        for path in ("/", "/calendar?view=month&date=2028-01-04", "/reminders", "/history", DETAIL):
            assert client.get(path).status_code == 200
        assert any("attachments" in statement for statement in statements)
        assert all("attachment_contents" not in statement for statement in statements)
        assert client.get("/attachments/1/download").data == data
        assert any("attachment_contents.data" in statement for statement in statements)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    backup = tmp_path / "blob-backup.sqlite3"
    cli(app, "backup-db", str(backup))
    with closing(sqlite3.connect(backup)) as connection:
        assert connection.execute("SELECT data FROM attachment_contents").fetchone() == (data,)


def test_attachment_list_is_paginated(app, clock):
    client = login(app)
    setup_reminder(client)
    data = image_data("PNG")
    assert upload(client, DETAIL, *((f"file-{index:02}.png", data) for index in range(9))).status_code == 303
    assert upload(client, DETAIL, *((f"file-{index:02}.png", data) for index in range(9, 18))).status_code == 303
    first = client.get(DETAIL).text
    second = client.get(DETAIL + "?page=2").text
    assert "Page 1 of 2" in first and "Page 2 of 2" in second
    assert "file-17.png" in first and "file-00.png" not in first
    assert "file-00.png" in second and "file-17.png" not in second


def test_upgrade_from_populated_phase_five_database(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "phase-five.sqlite3"))
    application = create_app({"TESTING": True, "SECRET_KEY": "migration-test-" * 4})
    cli(application, "db", "upgrade", "5a0c2c699bc1")
    with application.app_context(), db.engine.begin() as connection:
        connection.exec_driver_sql("INSERT INTO users VALUES (1, 'owner', 'unused')")
        connection.exec_driver_sql(
            "INSERT INTO reminders (id, owner_id, title, scheduled_date, created_at, updated_at, notes, expected_cents) "
            "VALUES (1, 1, 'Prior plan', '2028-01-04', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 'Keep my notes', 2500)"
        )
        connection.exec_driver_sql(
            "INSERT INTO history_events (id, owner_id, reminder_id, kind, original_date, scheduled_date, occurred_at, title) "
            "VALUES (1, 1, 1, 'payment_recorded', '2028-01-04', '2028-01-04', CURRENT_TIMESTAMP, 'Prior plan')"
        )
        connection.exec_driver_sql(
            "INSERT INTO payments (id, owner_id, reminder_id, original_date, scheduled_date, amount_cents, expected_cents, "
            "currency, paid_at, idempotency_key, event_id) "
            "VALUES (1, 1, 1, '2028-01-04', '2028-01-04', 2500, 2500, 'USD', CURRENT_TIMESTAMP, 'old-payment', 1)"
        )
    cli(application, "db", "upgrade")
    cli(application, "db", "check")
    with application.app_context():
        assert db.session.get(Reminder, 1).notes == "Keep my notes"
        assert db.session.get(Payment, 1).amount_cents == 2500
        assert db.session.get(HistoryEvent, 1).kind == "payment_recorded"
        assert db.session.scalar(db.select(Attachment)) is None
