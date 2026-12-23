"""CadetHelper public landing page and /invite redirect (Flask)."""

from __future__ import annotations

from flask import Flask, jsonify, make_response, redirect, render_template
from werkzeug.middleware.proxy_fix import ProxyFix

from site_port import DISCORD_INVITE_URL


def create_app() -> Flask:
    app = Flask(__name__)
    # Respect X-Forwarded-* headers when served behind Cloudflare Tunnel.
    app.wsgi_app = ProxyFix(  # type: ignore[method-assign]
        app.wsgi_app,
        x_for=1,
        x_proto=1,
        x_host=1,
        x_prefix=1,
    )

    @app.get("/")
    def landing():
        return render_template("landing.html", invite_url=DISCORD_INVITE_URL)

    @app.get("/invite")
    @app.get("/invite/")
    def invite_redirect():
        response = make_response(redirect(DISCORD_INVITE_URL, code=302))
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/healthz")
    def healthz():
        return jsonify({"status": "ok"}), 200

    return app
