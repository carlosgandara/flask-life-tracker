# config.py
import os
from datetime import timedelta
from pathlib import Path

from sqlalchemy import URL


def settings(instance_path):
    production = os.environ.get("APP_ENV", "production") != "development"
    default_database = Path(instance_path) / "reminder.sqlite3"
    database = Path(os.environ.get("DATABASE_PATH") or default_database)
    return {
        "SECRET_KEY": os.environ.get("SECRET_KEY"),
        "REGISTRATION_SETUP_CODE": os.environ.get("REGISTRATION_SETUP_CODE", ""),
        "SQLALCHEMY_DATABASE_URI": URL.create("sqlite", database=str(database.resolve())),
        "SQLALCHEMY_ENGINE_OPTIONS": {"hide_parameters": True},
        "SESSION_COOKIE_SECURE": production,
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        "TRUSTED_HOSTS": [host.strip() for host in os.environ.get("TRUSTED_HOSTS", "").split(",") if host.strip()] or None,
        "TRUSTED_PROXY_NETWORKS": os.environ.get("TRUSTED_PROXY_NETWORKS", ""),
        "TRUSTED_PROXY_HOPS": int(os.environ.get("TRUSTED_PROXY_HOPS", "1")),
        "TRUST_ISOLATED_HTTP_EDGE": os.environ.get("TRUST_ISOLATED_HTTP_EDGE") == "1",
        "REQUIRE_HTTPS": os.environ.get("APP_ENV") == "production",
        "PERMANENT_SESSION_LIFETIME": timedelta(hours=8),
        "SESSION_REFRESH_EACH_REQUEST": False,
        "DEBUG": False,
        "MAX_CONTENT_LENGTH": 64 * 1024,
        "ATTACHMENT_REQUEST_LIMIT": int(os.environ.get("ATTACHMENT_REQUEST_LIMIT", 16 * 1024 * 1024)),
    }
