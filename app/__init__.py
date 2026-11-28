# app/__init__.py
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, render_template, request
from flask_wtf.csrf import CSRFError
from sqlalchemy import event

from config import settings
from .accounts import set_account
from .backup import backup_database, restore_database, rotate_backups
from .extensions import configure_sqlite, csrf, db, migrate
from .routes import auth, calendar, details, history, main, payments, reminders
from .services.attachment_storage import SQLiteAttachmentStorage
from .security import init_security
from .services.calendar import pacific_time
from .validators.money import money_text


def create_app(test_config=None):
    load_dotenv()
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_mapping(settings(app.instance_path))
    if test_config is not None:
        app.config.update(test_config)
    secret = app.config["SECRET_KEY"]
    if not secret or len(secret) < 32:
        raise RuntimeError("Set SECRET_KEY to a random value of at least 32 characters.")

    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    db.init_app(app)
    migrate.init_app(app, db)
    app.extensions["attachment_storage"] = SQLiteAttachmentStorage()

    @app.before_request
    def attachment_request_limit():
        if request.endpoint in ("details.upload", "reminders.create"):
            request.max_content_length = app.config["ATTACHMENT_REQUEST_LIMIT"]

    init_security(app)
    csrf.init_app(app)
    with app.app_context():
        if db.engine.dialect.name == "sqlite":
            event.listen(db.engine, "connect", configure_sqlite)

    app.register_blueprint(auth.bp)
    app.register_blueprint(main.bp)
    app.register_blueprint(calendar.bp)
    app.register_blueprint(details.bp)
    app.register_blueprint(history.bp)
    app.register_blueprint(payments.bp)
    app.register_blueprint(reminders.bp)
    app.add_template_filter(pacific_time)
    app.add_template_filter(money_text)
    app.cli.add_command(set_account)
    app.cli.add_command(backup_database)
    app.cli.add_command(restore_database)
    app.cli.add_command(rotate_backups)

    @app.errorhandler(CSRFError)
    def csrf_error(_):
        return render_template("error.html", message="Refresh the page and submit the form again."), 400

    @app.errorhandler(413)
    def request_too_large(_):
        return render_template("error.html", message="The request exceeds the upload limit."), 413

    return app
