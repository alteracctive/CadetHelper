"""CadetHelper local admin dashboard (Flask)."""

from __future__ import annotations

import hashlib
import os
from functools import wraps
from typing import Any, Callable, TypeVar

from flask import (
    Flask,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

import storage
from storage import WEEKDAY_NAMES

F = TypeVar("F", bound=Callable[..., Any])


def create_app() -> Flask:
    password = (os.getenv("ADMIN_PASSWORD") or "").strip()
    if not password:
        raise SystemExit(
            "Missing ADMIN_PASSWORD in .env (required for the admin dashboard)"
        )

    secret = (os.getenv("ADMIN_SESSION_SECRET") or "").strip()
    if not secret:
        secret = hashlib.sha256(f"cadethelper-admin:{password}".encode()).hexdigest()

    app = Flask(__name__)
    app.secret_key = secret
    app.config["ADMIN_PASSWORD"] = password

    @app.context_processor
    def _inject_globals() -> dict[str, Any]:
        return {"weekday_names": WEEKDAY_NAMES}

    def login_required(view: F) -> F:
        @wraps(view)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            if not session.get("admin_ok"):
                return redirect(url_for("login", next=request.path))
            return view(*args, **kwargs)

        return wrapped  # type: ignore[return-value]

    @app.get("/login")
    def login():
        if session.get("admin_ok"):
            return redirect(url_for("overview"))
        return render_template("login.html", next=request.args.get("next") or "")

    @app.post("/login")
    def login_post():
        submitted = (request.form.get("password") or "").strip()
        nxt = (request.form.get("next") or request.args.get("next") or "").strip()
        if submitted and submitted == app.config["ADMIN_PASSWORD"]:
            session["admin_ok"] = True
            session.permanent = True
            if not nxt.startswith("/") or nxt.startswith("//"):
                nxt = url_for("overview")
            return redirect(nxt)
        flash("Incorrect password.", "error")
        return render_template("login.html", next=nxt), 401

    @app.post("/logout")
    @login_required
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.get("/")
    @login_required
    def overview():
        guilds: list[dict[str, Any]] = []
        for gid in storage.list_guild_ids():
            cfg = storage.get_guild_config(gid)
            if cfg is None:
                continue
            guilds.append({"guild_id": gid, **cfg})

        uod = storage.get_last_uod()
        threat = storage.get_last_weather_threat()
        first_uod = storage.get_first_uod_of_day()
        return render_template(
            "overview.html",
            guilds=guilds,
            uod=uod,
            first_uod=first_uod,
            threat=threat,
            uod_sub_count=len(storage.iter_uod_subscribers()),
            weather_sub_count=len(storage.iter_weather_subscribers()),
            bus_sub_count=len(storage.iter_bus_subscriptions()),
        )

    @app.get("/guilds/<int:guild_id>")
    @login_required
    def guild_detail(guild_id: int):
        cfg = storage.get_guild_config(guild_id)
        if cfg is None:
            flash(f"Guild {guild_id} not found.", "error")
            return redirect(url_for("overview"))
        return render_template(
            "guild.html",
            guild_id=guild_id,
            guild=cfg,
        )

    @app.post("/guilds/<int:guild_id>/toggles")
    @login_required
    def guild_toggles(guild_id: int):
        if storage.get_guild_config(guild_id) is None:
            flash(f"Guild {guild_id} not found.", "error")
            return redirect(url_for("overview"))
        storage.set_interactions_enabled(
            guild_id, request.form.get("interactions_enabled") == "on"
        )
        storage.set_setup_completed(
            guild_id, request.form.get("setup_completed") == "on"
        )
        storage.set_uod_change_enabled(
            guild_id, request.form.get("uod_change_enabled") == "on"
        )
        storage.set_weather_enabled(
            guild_id, request.form.get("weather_enabled") == "on"
        )
        flash("Toggles saved.", "ok")
        return redirect(url_for("guild_detail", guild_id=guild_id))

    @app.post("/guilds/<int:guild_id>/channels")
    @login_required
    def guild_channels(guild_id: int):
        if storage.get_guild_config(guild_id) is None:
            flash(f"Guild {guild_id} not found.", "error")
            return redirect(url_for("overview"))
        try:
            default_raw = (request.form.get("channel_id") or "").strip()
            if default_raw:
                storage.set_guild_channel(guild_id, int(default_raw))
            uod_raw = (request.form.get("uod_channel_id") or "").strip()
            storage.set_uod_channel(guild_id, int(uod_raw) if uod_raw else None)
            weather_raw = (request.form.get("weather_channel_id") or "").strip()
            storage.set_weather_channel(
                guild_id, int(weather_raw) if weather_raw else None
            )
        except (TypeError, ValueError):
            flash("Channel IDs must be integers (or blank to clear overrides).", "error")
            return redirect(url_for("guild_detail", guild_id=guild_id))
        flash("Channels saved.", "ok")
        return redirect(url_for("guild_detail", guild_id=guild_id))

    @app.post("/guilds/<int:guild_id>/daily")
    @login_required
    def guild_daily(guild_id: int):
        if storage.get_guild_config(guild_id) is None:
            flash(f"Guild {guild_id} not found.", "error")
            return redirect(url_for("overview"))
        kind = (request.form.get("kind") or "uod").strip()
        days = _form_weekdays(request.form.getlist("days"))
        if kind == "weather":
            storage.set_weather_daily_days(guild_id, days)
            flash("Weather daily days saved.", "ok")
        else:
            storage.set_daily_days(guild_id, days)
            flash("UOD daily days saved.", "ok")
        return redirect(url_for("guild_detail", guild_id=guild_id))

    @app.post("/guilds/<int:guild_id>/schedules/add")
    @login_required
    def guild_schedule_add(guild_id: int):
        if storage.get_guild_config(guild_id) is None:
            flash(f"Guild {guild_id} not found.", "error")
            return redirect(url_for("overview"))
        kind = (request.form.get("kind") or "uod").strip()
        try:
            weekday = int(request.form.get("weekday", ""))
            hour = int(request.form.get("hour", ""))
            minute = int(request.form.get("minute", "0"))
            if kind == "weather":
                ok = storage.add_weather_auto_schedule(
                    guild_id, weekday, hour, minute
                )
            else:
                ok = storage.add_auto_schedule(guild_id, weekday, hour, minute)
        except (TypeError, ValueError):
            flash("Invalid schedule values.", "error")
            return redirect(url_for("guild_detail", guild_id=guild_id))
        flash(
            "Schedule added." if ok else "Schedule already exists.",
            "ok" if ok else "error",
        )
        return redirect(url_for("guild_detail", guild_id=guild_id))

    @app.post("/guilds/<int:guild_id>/schedules/remove")
    @login_required
    def guild_schedule_remove(guild_id: int):
        if storage.get_guild_config(guild_id) is None:
            flash(f"Guild {guild_id} not found.", "error")
            return redirect(url_for("overview"))
        kind = (request.form.get("kind") or "uod").strip()
        try:
            weekday = int(request.form.get("weekday", ""))
            hour = int(request.form.get("hour", ""))
            minute = int(request.form.get("minute", ""))
        except (TypeError, ValueError):
            flash("Invalid schedule values.", "error")
            return redirect(url_for("guild_detail", guild_id=guild_id))
        if kind == "weather":
            ok = storage.remove_weather_auto_schedule(guild_id, weekday, hour, minute)
        else:
            ok = storage.remove_auto_schedule(guild_id, weekday, hour, minute)
        flash("Schedule removed." if ok else "Schedule not found.", "ok" if ok else "error")
        return redirect(url_for("guild_detail", guild_id=guild_id))

    @app.post("/guilds/<int:guild_id>/sleeptime/add")
    @login_required
    def guild_sleeptime_add(guild_id: int):
        if storage.get_guild_config(guild_id) is None:
            flash(f"Guild {guild_id} not found.", "error")
            return redirect(url_for("overview"))
        try:
            start_hour = int(request.form.get("start_hour", ""))
            start_minute = int(request.form.get("start_minute", "0"))
            end_hour = int(request.form.get("end_hour", ""))
            end_minute = int(request.form.get("end_minute", "0"))
        except (TypeError, ValueError):
            flash("Invalid sleeptime values.", "error")
            return redirect(url_for("guild_detail", guild_id=guild_id))
        days = _form_weekdays(request.form.getlist("days"))
        if not days:
            days = list(range(7))
        try:
            ok = storage.add_sleeptime_period(
                guild_id,
                start_hour=start_hour,
                start_minute=start_minute,
                end_hour=end_hour,
                end_minute=end_minute,
                days=days,
            )
        except ValueError:
            flash("Invalid sleeptime period.", "error")
            return redirect(url_for("guild_detail", guild_id=guild_id))
        flash(
            "Sleeptime period added." if ok else "Sleeptime period already exists.",
            "ok" if ok else "error",
        )
        return redirect(url_for("guild_detail", guild_id=guild_id))

    @app.post("/guilds/<int:guild_id>/sleeptime/remove")
    @login_required
    def guild_sleeptime_remove(guild_id: int):
        if storage.get_guild_config(guild_id) is None:
            flash(f"Guild {guild_id} not found.", "error")
            return redirect(url_for("overview"))
        try:
            start_hour = int(request.form.get("start_hour", ""))
            start_minute = int(request.form.get("start_minute", ""))
            end_hour = int(request.form.get("end_hour", ""))
            end_minute = int(request.form.get("end_minute", ""))
            days = [int(d) for d in request.form.get("days", "").split(",") if d.strip()]
        except (TypeError, ValueError):
            flash("Invalid sleeptime values.", "error")
            return redirect(url_for("guild_detail", guild_id=guild_id))
        ok = storage.remove_sleeptime_period(
            guild_id,
            start_hour=start_hour,
            start_minute=start_minute,
            end_hour=end_hour,
            end_minute=end_minute,
            days=days,
        )
        flash(
            "Sleeptime period removed." if ok else "Sleeptime period not found.",
            "ok" if ok else "error",
        )
        return redirect(url_for("guild_detail", guild_id=guild_id))

    @app.post("/guilds/<int:guild_id>/admins/add")
    @login_required
    def guild_admin_add(guild_id: int):
        if storage.get_guild_config(guild_id) is None:
            flash(f"Guild {guild_id} not found.", "error")
            return redirect(url_for("overview"))
        try:
            user_id = int((request.form.get("user_id") or "").strip())
        except (TypeError, ValueError):
            flash("User ID must be an integer.", "error")
            return redirect(url_for("guild_detail", guild_id=guild_id))
        ok = storage.add_bot_admin(guild_id, user_id)
        flash("Bot admin added." if ok else "Already a bot admin.", "ok" if ok else "error")
        return redirect(url_for("guild_detail", guild_id=guild_id))

    @app.post("/guilds/<int:guild_id>/admins/remove")
    @login_required
    def guild_admin_remove(guild_id: int):
        if storage.get_guild_config(guild_id) is None:
            flash(f"Guild {guild_id} not found.", "error")
            return redirect(url_for("overview"))
        try:
            user_id = int((request.form.get("user_id") or "").strip())
        except (TypeError, ValueError):
            flash("User ID must be an integer.", "error")
            return redirect(url_for("guild_detail", guild_id=guild_id))
        ok = storage.remove_bot_admin(guild_id, user_id)
        flash("Bot admin removed." if ok else "User was not a bot admin.", "ok" if ok else "error")
        return redirect(url_for("guild_detail", guild_id=guild_id))

    @app.get("/data")
    @login_required
    def data_browser():
        import json

        global_state = storage.get_global_state()
        subscribers = {
            "uod": storage.iter_uod_subscribers(),
            "weather": storage.iter_weather_subscribers(),
        }
        bus_subs = storage.iter_bus_subscriptions()
        routes = storage.get_bus_routes_cache()
        routes_summary: dict[str, Any]
        if routes is None:
            routes_summary = {"status": "empty or stale"}
        else:
            routes_summary = {
                "week_key": routes.get("week_key"),
                "retrieved_at": routes.get("retrieved_at"),
                "route_count": len(routes.get("routes") or []),
                "short_names": [
                    r.get("short_name") or r.get("key")
                    for r in (routes.get("routes") or [])[:40]
                ],
            }
        calendar_months = storage.list_calendar_month_summaries()
        guild_cal_ids = storage.list_guild_calendar_ids()
        guild_calendars: list[dict[str, Any]] = []
        for gid in guild_cal_ids:
            overlay = storage.get_guild_calendar(gid)
            guild_calendars.append(
                {
                    "guild_id": gid,
                    "hidden_count": len(overlay.get("hidden_ids") or []),
                    "override_count": len(overlay.get("overrides") or {}),
                    "custom_count": len(overlay.get("custom") or []),
                }
            )

        selected = (request.args.get("view") or "global").strip()
        pretty: str | None = None
        title = selected
        if selected == "global":
            pretty = json.dumps(global_state, indent=2)
            title = "global.json"
        elif selected == "subscribers":
            pretty = json.dumps(subscribers, indent=2)
            title = "subscribers.json"
        elif selected == "bus_subscriptions":
            pretty = json.dumps({"subscriptions": bus_subs}, indent=2)
            title = "bus_subscriptions.json"
        elif selected == "bus_routes":
            pretty = json.dumps(routes_summary, indent=2)
            title = "bus_routes.json (summary)"
        elif selected == "calendar":
            pretty = json.dumps({"months": calendar_months}, indent=2)
            title = "calendar.json (month summaries)"
        elif selected.startswith("guild:"):
            try:
                gid = int(selected.split(":", 1)[1])
            except ValueError:
                gid = -1
            cfg = storage.get_guild_config(gid)
            if cfg is None:
                flash(f"Guild {gid} not found.", "error")
                return redirect(url_for("data_browser"))
            pretty = json.dumps(cfg, indent=2)
            title = f"guilds/{gid}.json"
        elif selected.startswith("guild_cal:"):
            try:
                gid = int(selected.split(":", 1)[1])
            except ValueError:
                gid = -1
            pretty = json.dumps(storage.get_guild_calendar(gid), indent=2)
            title = f"guild_calendars/{gid}.json"

        return render_template(
            "data.html",
            selected=selected,
            pretty=pretty,
            title=title,
            guild_ids=storage.list_guild_ids(),
            guild_calendars=guild_calendars,
            calendar_months=calendar_months,
            routes_summary=routes_summary,
        )

    @app.get("/actions")
    @login_required
    def actions():
        return render_template("actions.html")

    @app.post("/actions/clear-bus")
    @login_required
    def actions_clear_bus():
        result = storage.clear_bus_caches()
        flash(
            "Cleared bus caches: "
            f"routes={result.get('routes_cleared')} "
            f"patterns={result.get('patterns_cleared')} "
            f"maps_removed={result.get('maps_removed')}",
            "ok",
        )
        return redirect(url_for("actions"))

    @app.post("/actions/invalidate-calendar")
    @login_required
    def actions_invalidate_calendar():
        count = storage.invalidate_calendar_cache()
        flash(f"Marked {count} calendar month(s) stale.", "ok")
        return redirect(url_for("actions"))

    return app


def _form_weekdays(raw: list[str]) -> list[int]:
    days: list[int] = []
    seen: set[int] = set()
    for item in raw:
        try:
            day = int(item)
        except (TypeError, ValueError):
            continue
        if day < 0 or day > 6 or day in seen:
            continue
        seen.add(day)
        days.append(day)
    days.sort()
    return days
