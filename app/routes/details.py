# app/routes/details.py
from io import BytesIO

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, send_file, url_for

from ..extensions import db
from ..models import Attachment, ReminderLink
from ..services.reminder_details import attachment_query, get_scope, remove_attachment, stage_uploads, update_notes
from ..validators.links import validate_url
from ..validators.reminders import NOTES_LIMIT, TITLE_LIMIT, parse_date
from ..validators.uploads import IMAGE_TYPES, download_name, validate_uploads
from .auth import current_user

bp = Blueprint("details", __name__)


@bp.before_request
def require_owner():
    g.details_owner = current_user()
    if g.details_owner is None:
        return redirect(url_for("auth.login"))


def requested_scope(reminder_id):
    original, payment = None, None
    try:
        if "occurrence" in request.args:
            original = parse_date(request.args["occurrence"])
        if "payment" in request.args:
            payment = int(request.args["payment"])
            if not 1 <= payment <= 2_147_483_647 or original is not None:
                raise ValueError
    except ValueError:
        abort(404)
    scope = get_scope(g.details_owner.id, reminder_id, original, payment)
    if scope is None:
        abort(404)
    return scope


def scope_args(scope):
    return {
        "reminder_id": scope.root.id,
        "occurrence": scope.original if scope.payment is None else None,
        "payment": scope.payment.id if scope.payment else None,
    }


def render_details(scope, error=None):
    page = request.args.get("page", 1, type=int)
    if not 1 <= page <= 2_147_483_647:
        abort(404)
    links = list(db.session.scalars(
        db.select(ReminderLink).where(*scope.matches(ReminderLink)).order_by(ReminderLink.id)
    )) if not scope.payment else []
    series_links = []
    if scope.original and not scope.payment:
        series_links = list(db.session.scalars(db.select(ReminderLink).where(
            ReminderLink.owner_id == scope.root.owner_id, ReminderLink.reminder_id == scope.root.id,
            ReminderLink.original_date.is_(None),
        ).order_by(ReminderLink.id)))
    return render_template(
        "reminders/details.html", user=g.details_owner, scope=scope, scope_args=scope_args(scope),
        links=links, series_links=series_links, error=error,
        attachments=db.paginate(attachment_query(scope), page=page, per_page=15),
    ), 422 if error else 200


@bp.route("/details/<int(min=1,max=2147483647):reminder_id>", methods=["GET", "POST"])
def view(reminder_id):
    scope = requested_scope(reminder_id)
    if request.method == "GET":
        return render_details(scope)
    if scope.payment:
        abort(400)
    action = request.form.get("action")
    try:
        if action == "notes":
            notes = request.form.get("notes", "").strip()
            if len(notes) > NOTES_LIMIT:
                raise ValueError(f"Use {NOTES_LIMIT} characters or fewer.")
            if not update_notes(scope, notes or None):
                abort(404)
        elif action == "add_link":
            url = validate_url(request.form.get("url", "").strip())
            label = request.form.get("label", "").strip()
            if len(label) > TITLE_LIMIT:
                raise ValueError(f"Link labels may contain at most {TITLE_LIMIT} characters.")
            db.session.add(ReminderLink(
                owner_id=scope.root.owner_id, reminder_id=scope.root.id, original_date=scope.original,
                label=label or None, url=url,
            ))
            db.session.commit()
        elif action == "remove_link":
            link_id = request.form.get("link_id", type=int)
            if link_id is None or not 1 <= link_id <= 2_147_483_647:
                abort(404)
            result = db.session.execute(db.delete(ReminderLink).where(
                *scope.matches(ReminderLink), ReminderLink.id == link_id,
            ))
            if not result.rowcount:
                abort(404)
            db.session.commit()
        else:
            abort(400)
    except ValueError as error:
        return render_details(scope, str(error))
    return redirect(url_for("details.view", **scope_args(scope)), code=303)


@bp.post("/details/<int(min=1,max=2147483647):reminder_id>/upload")
def upload(reminder_id):
    scope = requested_scope(reminder_id)
    description = request.form.get("description", "").strip()
    try:
        if len(description) > NOTES_LIMIT:
            raise ValueError(f"Descriptions may contain at most {NOTES_LIMIT} characters.")
        uploads = validate_uploads(request.files.getlist("files"), required=True)
    except ValueError as error:
        return render_details(scope, str(error))
    stage_uploads(scope, uploads, description or None, current_app.extensions["attachment_storage"])
    db.session.commit()
    flash("Attachment added." if len(uploads) == 1 else f"{len(uploads)} attachments added.")
    return redirect(url_for("details.view", **scope_args(scope)), code=303)


def owned_attachment(attachment_id):
    attachment = db.session.scalar(db.select(Attachment).where(
        Attachment.owner_id == g.details_owner.id, Attachment.id == attachment_id,
    ))
    if attachment is None:
        abort(404)
    return attachment


@bp.get("/attachments/<int(min=1,max=2147483647):attachment_id>/<any(preview,download):mode>")
def serve(attachment_id, mode):
    attachment = owned_attachment(attachment_id)
    if mode == "preview" and attachment.content_type not in IMAGE_TYPES.values():
        abort(404)
    data = current_app.extensions["attachment_storage"].read(attachment.id)
    if data is None:
        abort(404)
    response = send_file(
        BytesIO(data), mimetype=attachment.content_type, as_attachment=mode == "download",
        download_name=download_name(attachment.filename, attachment.content_type), conditional=False, etag=False,
    )
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "default-src 'none'; sandbox"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    return response


@bp.post("/attachments/<int(min=1,max=2147483647):attachment_id>/remove")
def remove(attachment_id):
    attachment = owned_attachment(attachment_id)
    scope = get_scope(attachment.owner_id, attachment.reminder_id, attachment.original_date, attachment.payment_id)
    if not remove_attachment(attachment, current_app.extensions["attachment_storage"]):
        abort(404)
    flash("Attachment removed.")
    return redirect(url_for("details.view", **scope_args(scope)), code=303)
