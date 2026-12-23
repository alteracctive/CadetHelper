"""CadetHelper public site, documentation pages, and /invite redirect."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from threading import Lock

from flask import Flask, jsonify, make_response, redirect, render_template, request
from werkzeug.middleware.proxy_fix import ProxyFix

from site_port import DISCORD_CLIENT_ID, DISCORD_INVITE_URL, DISCORD_PERMISSIONS

_AVATAR_OK_TTL_SECONDS = 3600
_AVATAR_ERR_TTL_SECONDS = 300
_avatar_lock = Lock()
_avatar_cache: dict[str, float | str | None] = {"expires_at": 0.0, "url": None}


def get_bot_avatar_url() -> str | None:
    """Best-effort lookup of the bot's Discord icon via the public app RPC endpoint."""
    override = (os.getenv("DISCORD_AVATAR_URL") or "").strip()
    if override:
        return override

    now = time.monotonic()
    with _avatar_lock:
        expires_at = float(_avatar_cache["expires_at"] or 0.0)
        cached = _avatar_cache["url"]
        if now < expires_at:
            return cached if isinstance(cached, str) else None

    url: str | None = None
    ttl = _AVATAR_ERR_TTL_SECONDS
    endpoint = f"https://discord.com/api/v10/applications/{DISCORD_CLIENT_ID}/rpc"
    req = urllib.request.Request(
        endpoint,
        headers={"User-Agent": "CadetHelper/1.0", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        icon = str(payload.get("icon") or "").strip()
        if icon:
            ext = "gif" if icon.startswith("a_") else "png"
            url = (
                f"https://cdn.discordapp.com/app-icons/"
                f"{DISCORD_CLIENT_ID}/{icon}.{ext}?size=128"
            )
        ttl = _AVATAR_OK_TTL_SECONDS
    except (OSError, urllib.error.URLError, ValueError, TypeError):
        url = None
        ttl = _AVATAR_ERR_TTL_SECONDS

    with _avatar_lock:
        _avatar_cache["expires_at"] = time.monotonic() + ttl
        _avatar_cache["url"] = url
    return url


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

    @app.context_processor
    def _inject_site_globals() -> dict[str, object]:
        return {
            "invite_url": DISCORD_INVITE_URL,
            "client_id": DISCORD_CLIENT_ID,
            "permissions_int": DISCORD_PERMISSIONS,
            "bot_avatar_url": get_bot_avatar_url(),
            "active_path": request.path,
        }

    @app.get("/")
    def home():
        return render_template("home.html")

    @app.get("/commands")
    def commands_doc():
        return render_template("commands.html")

    @app.get("/setup")
    def setup_doc():
        return render_template("setup.html")

    @app.get("/add")
    def invite_page():
        return render_template("invite.html")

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
