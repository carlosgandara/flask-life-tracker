# app/backup.py
import os
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from time import monotonic

import click
from flask.cli import with_appcontext

from .extensions import db


@click.command("backup-db")
@click.argument("destination", type=click.Path(path_type=Path, dir_okay=False))
@with_appcontext
def backup_database(destination):
    """Write a consistent SQLite snapshot to a new file."""
    url = db.engine.url
    if db.engine.dialect.name != "sqlite" or not url.database or url.database == ":memory:":
        raise click.ClickException("A file-backed SQLite database is required.")
    try:
        snapshot_database(Path(url.database), destination)
    except (OSError, sqlite3.Error, ValueError) as error:
        raise click.ClickException(f"Backup failed ({type(error).__name__}). Check the source and destination.") from error
    click.echo(f"Backup written to {destination.resolve()}")


def open_readonly(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def snapshot_database(source_path, destination, verify=None):
    destination = destination.resolve()
    created = False
    try:
        with closing(open_readonly(source_path)) as source:
            descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            created = True
            os.close(descriptor)
            with closing(sqlite3.connect(destination)) as target:
                last_progress = monotonic()

                def bounded_wait(status, remaining, total):
                    nonlocal last_progress
                    if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                        if monotonic() - last_progress > 15:
                            raise ValueError("Database remained locked during backup.")
                    else:
                        last_progress = monotonic()

                source.backup(target, pages=128, progress=bounded_wait, sleep=.1)
                if verify:
                    return verify(target)
    except (OSError, sqlite3.Error, ValueError):
        if created:
            destination.unlink(missing_ok=True)
        raise


TABLES = (
    "users", "login_attempts", "reminders", "occurrence_exceptions", "occurrence_completions", "history_events",
    "payments", "reminder_links", "attachments", "attachment_contents", "alembic_version",
)


def database_manifest(connection):
    if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite integrity check failed.")
    if connection.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("SQLite foreign key check failed.")
    counts = {table: connection.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0] for table in TABLES}
    if counts["attachments"] != counts["attachment_contents"]:
        raise ValueError("Attachment metadata and contents differ.")
    balances = connection.execute(
        "SELECT p.reminder_id, p.currency, r.obligation_cents, "
        "sum(CASE WHEN p.reverses_id IS NULL THEN p.amount_cents ELSE -p.amount_cents END) "
        "FROM payments p JOIN reminders r ON r.id = p.reminder_id "
        "GROUP BY p.reminder_id, p.currency, r.obligation_cents ORDER BY p.reminder_id, p.currency"
    ).fetchall()
    checksums = []
    for attachment_id, size, data in connection.execute(
        "SELECT a.id, a.size_bytes, c.data FROM attachments a "
        "JOIN attachment_contents c ON a.id = c.attachment_id ORDER BY a.id"
    ):
        if size != len(data):
            raise ValueError("An attachment size does not match its metadata.")
        checksums.append((attachment_id, sha256(data).digest()))
    return counts, balances, checksums


@click.command("restore-db")
@click.argument("backup", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.argument("destination", type=click.Path(dir_okay=False, path_type=Path))
def restore_database(backup, destination):
    """Restore and verify a backup at a new database path."""
    try:
        with closing(open_readonly(backup)) as source:
            expected = database_manifest(source)

        def verify(restored):
            if database_manifest(restored) != expected:
                raise ValueError("Restored data differs from the backup.")

        snapshot_database(backup, destination, verify)
    except FileExistsError as error:
        raise click.ClickException("Restore destination already exists. Use a new file.") from error
    except (OSError, sqlite3.Error, ValueError) as error:
        raise click.ClickException(f"Restore verification failed ({type(error).__name__}).") from error
    click.echo("Restore verified: SQLite integrity, foreign keys, record counts, ledger balances and attachment SHA-256.")


@click.command("backup-rotate")
@click.argument("directory", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--keep", type=click.IntRange(min=1), default=7, show_default=True)
@with_appcontext
def rotate_backups(directory, keep):
    """Write a managed snapshot off the database directory and retain the newest copies."""
    source = Path(db.engine.url.database).resolve()
    directory = directory.resolve()
    root = Path(os.environ.get("DATABASE_STORAGE_ROOT") or source.parent).resolve()
    if directory.is_relative_to(root):
        raise click.ClickException("Use a backup directory outside the database storage root.")
    if os.name == "posix" and directory.stat().st_mode & 0o077:
        raise click.ClickException("Set backup directory permissions to 0700.")
    name = datetime.now(UTC).strftime("reminder-%Y%m%dT%H%M%S%fZ.sqlite3")
    try:
        snapshot_database(source, directory / name, database_manifest)
        managed = sorted((item for item in directory.iterdir() if not item.is_symlink() and item.is_file()
                          and re.fullmatch(r"reminder-\d{8}T\d{12}Z\.sqlite3", item.name)), reverse=True)
        for item in managed[keep:]:
            item.unlink()
    except (OSError, sqlite3.Error, ValueError) as error:
        raise click.ClickException(f"Managed backup failed ({type(error).__name__}).") from error
    click.echo(f"Verified backup written to {directory / name}")
