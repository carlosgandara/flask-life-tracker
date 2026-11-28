# app/security.py
import ipaddress
import sqlite3

from flask import abort, request, render_template
from sqlalchemy.exc import OperationalError
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from .extensions import db


def init_security(app):
    networks = tuple(ipaddress.ip_network(value.strip(), strict=False)
                     for value in app.config["TRUSTED_PROXY_NETWORKS"].split(",") if value.strip())
    if any(network.prefixlen == 0 for network in networks):
        raise RuntimeError("TRUSTED_PROXY_NETWORKS must identify specific proxy networks.")
    hops = app.config["TRUSTED_PROXY_HOPS"]
    if not 1 <= hops <= 5:
        raise RuntimeError("TRUSTED_PROXY_HOPS must be between 1 and 5.")
    isolated_edge = app.config["TRUST_ISOLATED_HTTP_EDGE"]
    if isolated_edge and networks:
        raise RuntimeError("Choose either an isolated HTTP edge or trusted proxy networks.")
    if isolated_edge:
        direct = app.wsgi_app

        def isolated_http_edge(environ, start_response):
            if environ.get("HTTP_X_FORWARDED_PROTO") == "https":
                try:
                    client = ipaddress.ip_address(environ.get("HTTP_X_REAL_IP", ""))
                except ValueError:
                    return direct(environ, start_response)
                environ = dict(environ, REMOTE_ADDR=str(client))
                environ["wsgi.url_scheme"] = "https"
            return direct(environ, start_response)

        app.wsgi_app = isolated_http_edge
    elif networks:
        direct = app.wsgi_app
        proxied = ProxyFix(direct, x_for=hops, x_proto=hops, x_host=0, x_port=0, x_prefix=0)

        def trusted_proxy(environ, start_response):
            try:
                peer = ipaddress.ip_address(environ.get("REMOTE_ADDR", ""))
            except ValueError:
                return direct(environ, start_response)
            return (proxied if any(peer in network for network in networks) else direct)(environ, start_response)

        app.wsgi_app = trusted_proxy

    @app.before_request
    def require_https():
        if app.config["REQUIRE_HTTPS"] and not request.is_secure and request.endpoint != "main.health":
            abort(400, description="Use the HTTPS address for this application.")

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
        )
        if response.mimetype == "text/html":
            response.headers["Cache-Control"] = "private, no-store"
        if app.config["REQUIRE_HTTPS"] and request.is_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    @app.errorhandler(Exception)
    def handle_error(error):
        if isinstance(error, HTTPException):
            return error
        if isinstance(error, OperationalError) and isinstance(error.orig, sqlite3.Error):
            code = getattr(error.orig, "sqlite_errorcode", 0) & 255
            if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                db.session.rollback()
                app.logger.warning("SQLite lock contention on %s", request.endpoint)
                return render_template(
                    "error.html", message="The database is busy. Try again shortly.",
                ), 503, {"Retry-After": "5"}
        if app.testing:
            raise error
        db.session.rollback()
        app.logger.error("Request failed on %s (%s)", request.endpoint, type(error).__name__)
        return render_template("error.html", message="An unexpected error occurred."), 500
