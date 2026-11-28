# scripts/prepare_production.py
import argparse
import os
import platform
import sqlite3
import stat
import struct
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from flask_migrate import upgrade

from app import create_app
from app.backup import open_readonly, snapshot_database
from app.extensions import db


def production_database():
    raw = os.environ.get("DATABASE_PATH")
    if not raw or not Path(raw).is_absolute():
        raise ValueError("Set DATABASE_PATH to an absolute file path on persistent storage.")
    path = Path(raw).resolve()
    root = Path(os.environ.get("DATABASE_STORAGE_ROOT") or path.parent).resolve()
    if not path.is_relative_to(root) or not path.parent.is_dir() or not os.access(path.parent, os.W_OK | os.X_OK):
        raise ValueError("The database parent must exist and be writable inside DATABASE_STORAGE_ROOT.")
    return path, root


def runtime_check():
    expected = Path(".python-version").read_text().strip()
    if platform.python_implementation() != "CPython" or platform.python_version() != expected or struct.calcsize("P") != 8:
        raise ValueError(f"Production requires 64-bit CPython {expected}.")
    print(f"CPython {expected}, SQLite {sqlite3.sqlite_version}", flush=True)


def try_migrate(app, path, root, initialized):
    with app.app_context(), db.engine.connect() as connection:
        if connection.exec_driver_sql("PRAGMA journal_mode").scalar_one() != "delete":
            raise ValueError("Production requires SQLite DELETE journaling. Inspect the database before switching modes.")
        revisions = MigrationContext.configure(connection).get_current_heads()
        target = ScriptDirectory.from_config(app.extensions["migrate"].migrate.get_config()).get_heads()
    if set(revisions) == set(target):
        return
    if not initialized:
        with closing(open_readonly(path)) as source:
            if not revisions and not source.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1"
            ).fetchone():
                raise ValueError("The database is empty. Inspect it and use explicit initialization for a new deployment.")
        directory = os.environ.get("PRE_MIGRATION_BACKUP_DIR")
        backup = Path(directory).resolve() if directory else None
        if not backup or not backup.is_dir() or backup.is_relative_to(root) or backup.stat().st_mode & 0o077:
            raise ValueError("Set PRE_MIGRATION_BACKUP_DIR to a private (0700) directory outside the database storage root.")
        name = datetime.now(UTC).strftime("pre-migration-%Y%m%dT%H%M%S%fZ.sqlite3")
        snapshot_database(path, backup / name)
        print(f"Pre-migration backup written to {backup / name}", flush=True)
    print("Applying SQLite migrations before starting workers.", flush=True)
    with app.app_context():
        upgrade()


def prepare(initialize=False):
    import fcntl

    runtime_check()
    if os.environ.get("APP_ENV") != "production":
        raise ValueError("Set APP_ENV=production for the production start command.")
    if not os.environ.get("TRUSTED_HOSTS", "").strip():
        raise ValueError("Set TRUSTED_HOSTS to the approved hostnames.")
    path, root = production_database()
    app = create_app()
    if not app.config["TRUSTED_HOSTS"] or app.debug:
        raise ValueError("Production requires trusted hostnames and disabled debug mode.")
    with path.with_name(path.name + ".migration.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        initialized = False
        if not path.exists() and initialize:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(descriptor)
            initialized = True
        if not path.is_file():
            raise ValueError("The database file is unavailable. Check the volume and path, or explicitly initialize a new database.")
        if stat.S_IMODE(path.stat().st_mode) & 0o077 or not os.access(path, os.R_OK | os.W_OK):
            raise ValueError("The database must be readable and writable by the service user only. Set permissions to 0600.")
        try_migrate(app, path, root, initialized)


def main():
    parser = argparse.ArgumentParser(description="Check and prepare the production SQLite database.")
    parser.add_argument("--initialize", action="store_true")
    options = parser.parse_args()
    try:
        prepare(options.initialize)
    except (ValueError, RuntimeError) as error:
        sys.exit(f"Production startup failed: {error}")
    except (OSError, sqlite3.Error) as error:
        sys.exit(f"Production storage or migration preparation failed ({type(error).__name__}). Check permissions and mount.")


if __name__ == "__main__":
    main()
