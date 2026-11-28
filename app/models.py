# app/models.py
from datetime import UTC, date, datetime, time

from sqlalchemy.orm import Mapped, mapped_column

from .extensions import db


class User(db.Model):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(db.String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(db.String(255))


def utc_now():
    return datetime.now(UTC).replace(tzinfo=None)


class LoginAttempt(db.Model):
    __tablename__ = "login_attempts"

    client_key: Mapped[str] = mapped_column(db.String(64), primary_key=True)
    window: Mapped[int] = mapped_column(primary_key=True, index=True)
    count: Mapped[int] = mapped_column()


class Reminder(db.Model):
    __tablename__ = "reminders"
    __table_args__ = (
        db.Index("ix_reminders_owner_deleted_date", "owner_id", "deleted_at", "scheduled_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(db.ForeignKey("users.id"))
    title: Mapped[str] = mapped_column(db.String(120))
    scheduled_date: Mapped[date] = mapped_column()
    scheduled_time: Mapped[time | None] = mapped_column()
    category: Mapped[str | None] = mapped_column(db.String(24))
    notes: Mapped[str | None] = mapped_column(db.Text)
    created_at: Mapped[datetime] = mapped_column(default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(default=utc_now, onupdate=utc_now)
    deleted_at: Mapped[datetime | None] = mapped_column()
    repeat_unit: Mapped[str | None] = mapped_column(db.String(8))
    repeat_interval: Mapped[int] = mapped_column(default=1, server_default="1")
    repeat_until: Mapped[date | None] = mapped_column()
    schedule_end: Mapped[date | None] = mapped_column()
    anchor_day: Mapped[int | None] = mapped_column()
    one_time_original_date: Mapped[date | None] = mapped_column()
    expected_cents: Mapped[int | None] = mapped_column(db.BigInteger)
    obligation_cents: Mapped[int | None] = mapped_column(db.BigInteger)
    currency: Mapped[str] = mapped_column(db.String(3), default="USD", server_default="USD")
    series_id: Mapped[int | None] = mapped_column(
        db.ForeignKey("reminders.id", name="fk_reminders_series_id"), index=True,
    )


class OccurrenceException(db.Model):
    __tablename__ = "occurrence_exceptions"

    reminder_id: Mapped[int] = mapped_column(db.ForeignKey("reminders.id"), primary_key=True)
    original_date: Mapped[date] = mapped_column(primary_key=True)
    scheduled_date: Mapped[date | None] = mapped_column(index=True)
    skipped: Mapped[bool] = mapped_column(default=False)
    overrides: Mapped[dict | None] = mapped_column(db.JSON)


class OccurrenceCompletion(db.Model):
    __tablename__ = "occurrence_completions"

    reminder_id: Mapped[int] = mapped_column(db.ForeignKey("reminders.id"), primary_key=True)
    original_date: Mapped[date] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(db.ForeignKey("users.id"), index=True)
    scheduled_date: Mapped[date] = mapped_column()
    completed_at: Mapped[datetime] = mapped_column(default=utc_now)
    event_id: Mapped[int] = mapped_column(db.ForeignKey("history_events.id"), unique=True)


class HistoryEvent(db.Model):
    __tablename__ = "history_events"
    __table_args__ = (
        db.Index("ix_history_events_owner_time", "owner_id", "occurred_at", "id"),
        db.Index("ix_history_events_reminder_original", "reminder_id", "original_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(db.ForeignKey("users.id"))
    reminder_id: Mapped[int] = mapped_column(db.ForeignKey("reminders.id"))
    kind: Mapped[str] = mapped_column(db.String(24))
    original_date: Mapped[date] = mapped_column()
    scheduled_date: Mapped[date] = mapped_column()
    previous_date: Mapped[date | None] = mapped_column()
    occurred_at: Mapped[datetime | None] = mapped_column(default=utc_now)
    title: Mapped[str] = mapped_column(db.String(120))
    category: Mapped[str | None] = mapped_column(db.String(24))
    notes: Mapped[str | None] = mapped_column(db.Text)


class Payment(db.Model):
    __tablename__ = "payments"
    __table_args__ = (
        db.CheckConstraint("amount_cents > 0", name="ck_payment_amount"),
        db.CheckConstraint("expected_cents IS NULL OR expected_cents > 0", name="ck_payment_expected"),
        db.UniqueConstraint("owner_id", "idempotency_key", name="uq_payment_owner_key"),
        db.Index("ix_payments_owner_time", "owner_id", "paid_at"),
        db.Index("ix_payments_owner_series_occurrence", "owner_id", "reminder_id", "original_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(db.ForeignKey("users.id"))
    reminder_id: Mapped[int] = mapped_column(db.ForeignKey("reminders.id"))
    original_date: Mapped[date | None] = mapped_column()
    scheduled_date: Mapped[date | None] = mapped_column()
    amount_cents: Mapped[int] = mapped_column(db.BigInteger)
    expected_cents: Mapped[int | None] = mapped_column(db.BigInteger)
    obligation_cents: Mapped[int | None] = mapped_column(db.BigInteger)
    currency: Mapped[str] = mapped_column(db.String(3))
    paid_at: Mapped[datetime] = mapped_column()
    notes: Mapped[str | None] = mapped_column(db.Text)
    idempotency_key: Mapped[str] = mapped_column(db.String(64))
    reverses_id: Mapped[int | None] = mapped_column(db.ForeignKey("payments.id"), unique=True)
    completion_event_id: Mapped[int | None] = mapped_column(db.ForeignKey("history_events.id"), unique=True)
    event_id: Mapped[int] = mapped_column(db.ForeignKey("history_events.id"), unique=True)


class ReminderLink(db.Model):
    __tablename__ = "reminder_links"
    __table_args__ = (db.Index("ix_reminder_links_scope", "owner_id", "reminder_id", "original_date", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(db.ForeignKey("users.id"))
    reminder_id: Mapped[int] = mapped_column(db.ForeignKey("reminders.id"))
    original_date: Mapped[date | None] = mapped_column()
    label: Mapped[str | None] = mapped_column(db.String(120))
    url: Mapped[str] = mapped_column(db.String(2048))
    created_at: Mapped[datetime] = mapped_column(default=utc_now)


class Attachment(db.Model):
    __tablename__ = "attachments"
    __table_args__ = (
        db.Index("ix_attachments_scope", "owner_id", "reminder_id", "original_date", "id"),
        db.Index("ix_attachments_payment", "payment_id", "owner_id", "id"),
        db.CheckConstraint("size_bytes BETWEEN 1 AND 5242880", name="ck_attachment_size"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(db.ForeignKey("users.id"))
    reminder_id: Mapped[int] = mapped_column(db.ForeignKey("reminders.id"))
    original_date: Mapped[date | None] = mapped_column()
    payment_id: Mapped[int | None] = mapped_column(db.ForeignKey("payments.id"))
    filename: Mapped[str] = mapped_column(db.String(180))
    content_type: Mapped[str] = mapped_column(db.String(32))
    size_bytes: Mapped[int] = mapped_column()
    description: Mapped[str | None] = mapped_column(db.Text)
    created_at: Mapped[datetime] = mapped_column(default=utc_now)


class AttachmentContent(db.Model):
    __tablename__ = "attachment_contents"

    attachment_id: Mapped[int] = mapped_column(
        db.ForeignKey("attachments.id", ondelete="CASCADE"), primary_key=True,
    )
    data: Mapped[bytes] = mapped_column(db.LargeBinary)
