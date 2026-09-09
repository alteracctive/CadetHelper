"""CadetHelper local admin dashboard (Flask)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from functools import wraps
from typing import Any, Callable, TypeVar

from flask import (
    Flask,
    Response,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    stream_with_context,
    url_for,
)

import storage
from admin_state import (
    ADMIN_LOG_PATH,
    BOT_LOG_PATH,
    MAX_WEATHER_LOOKAHEAD_MINUTES,
    MAX_WEATHER_MIN_DBZ,
    MAX_WEATHER_THREAT_RANGE_MILES,
    MIN_UOD_POLL_MINUTES,
    MIN_WEATHER_LOOKAHEAD_MINUTES,
    MIN_WEATHER_MIN_DBZ,
    MIN_WEATHER_POLL_MINUTES,
    MIN_WEATHER_THREAT_RANGE_MILES,
    RADAR_CACHE_PATH,
    WEATHER_LOOKAHEAD_STEP_MINUTES,
    WEATHER_MIN_DBZ_STEP,
    WEATHER_THREAT_RANGE_STEP_MILES,
    bot_uptime_seconds,
    clamp_lookahead_minutes,
    clamp_min_dbz,
    clamp_threat_range_miles,
    enqueue_admin_command,
    format_lookahead_minutes,
    format_min_dbz,
    format_threat_range_miles,
    format_uptime,
    get_admin_command_results,
    get_bot_profile,
    list_data_tree,
    poll_countdown_payload,
    read_log_tail,
    save_bot_profile,
)
from config import configure_admin_file_logging, format_ct_with_utc
from metrics import usage_buckets
from storage import WEEKDAY_NAMES

F = TypeVar("F", bound=Callable[..., Any])
admin_log = logging.getLogger("cadethelper.admin")


def create_app() -> Flask:
    configure_admin_file_logging()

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
    app.jinja_env.filters["ct_time"] = format_ct_with_utc
    app.jinja_env.filters["lookahead_label"] = format_lookahead_minutes
    app.jinja_env.filters["range_miles"] = format_threat_range_miles
    app.jinja_env.filters["min_dbz"] = format_min_dbz

    @app.context_processor
    def _inject_globals() -> dict[str, Any]:
        return {
            "weekday_names": WEEKDAY_NAMES,
            "nav_tab": None,
        }

    def login_required(view: F) -> F:
        @wraps(view)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            if not session.get("admin_ok"):
                return redirect(url_for("login", next=request.path))
            return view(*args, **kwargs)

        return wrapped  # type: ignore[return-value]

    def _log(msg: str, *args: Any) -> None:
        admin_log.info(msg, *args)

    @app.get("/login")
    def login():
        if session.get("admin_ok"):
            return redirect(url_for("dashboard"))
        return render_template("login.html", next=request.args.get("next") or "")

    @app.post("/login")
    def login_post():
        submitted = (request.form.get("password") or "").strip()
        nxt = (request.form.get("next") or request.args.get("next") or "").strip()
        if submitted and submitted == app.config["ADMIN_PASSWORD"]:
            session["admin_ok"] = True
            session.permanent = True
            _log("Admin login ok")
            if not nxt.startswith("/") or nxt.startswith("//"):
                nxt = url_for("dashboard")
            return redirect(nxt)
        _log("Admin login failed")
        flash("Incorrect password.", "error")
        return render_template("login.html", next=nxt), 401

    @app.post("/logout")
    @login_required
    def logout():
        _log("Admin logout")
        session.clear()
        return redirect(url_for("login"))

    @app.get("/")
    @login_required
    def dashboard():
        uod = storage.get_last_uod()
        first_uod = storage.get_first_uod_of_day()
        threat = storage.get_last_weather_threat()
        usage = usage_buckets()
        poll_eta = poll_countdown_payload()
        return render_template(
            "dashboard.html",
            nav_tab="dashboard",
            uptime=format_uptime(bot_uptime_seconds()),
            uod=uod,
            first_uod=first_uod,
            threat=threat,
            poll_eta=poll_eta,
            guild_count=len(storage.list_guild_ids()),
            subscriber_count=len(storage.list_subscriber_profiles()),
            action_count=int(usage.get("total") or 0),
            usage_json=json.dumps(usage),
        )

    @app.get("/media/radar.gif")
    @login_required
    def radar_gif():
        if not RADAR_CACHE_PATH.exists():
            flash("No radar GIF cached yet. Use Actions → Refresh radar, or wait for a weather post.", "error")
            return redirect(url_for("dashboard"))
        return send_file(RADAR_CACHE_PATH, mimetype="image/gif")

    @app.get("/guilds")
    @login_required
    def guilds():
        rows: list[dict[str, Any]] = []
        for gid in storage.list_guild_ids():
            cfg = storage.get_guild_config(gid)
            if cfg is None:
                continue
            usage = usage_buckets(guild_id=gid)
            rows.append(
                {
                    "guild_id": gid,
                    **cfg,
                    "usage_json": json.dumps(usage),
                    "action_count": int(usage.get("total") or 0),
                }
            )
        return render_template("guilds.html", nav_tab="guilds", guilds=rows)

    @app.get("/guilds/<int:guild_id>")
    @login_required
    def guild_detail(guild_id: int):
        cfg = storage.get_guild_config(guild_id)
        if cfg is None:
            flash(f"Guild {guild_id} not found.", "error")
            return redirect(url_for("guilds"))
        usage = usage_buckets(guild_id=guild_id)
        return render_template(
            "guild_detail.html",
            nav_tab="guilds",
            guild_id=guild_id,
            guild=cfg,
            usage_json=json.dumps(usage),
        )

    @app.post("/guilds/<int:guild_id>/toggles")
    @login_required
    def guild_toggles(guild_id: int):
        if storage.get_guild_config(guild_id) is None:
            flash(f"Guild {guild_id} not found.", "error")
            return redirect(url_for("guilds"))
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
        _log("Updated guild %s toggles", guild_id)
        flash("Toggles saved.", "ok")
        return redirect(url_for("guild_detail", guild_id=guild_id))

    @app.post("/guilds/<int:guild_id>/channels")
    @login_required
    def guild_channels(guild_id: int):
        if storage.get_guild_config(guild_id) is None:
            flash(f"Guild {guild_id} not found.", "error")
            return redirect(url_for("guilds"))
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
        _log("Updated guild %s channels", guild_id)
        flash("Channels saved.", "ok")
        return redirect(url_for("guild_detail", guild_id=guild_id))

    @app.post("/guilds/<int:guild_id>/daily")
    @login_required
    def guild_daily(guild_id: int):
        if storage.get_guild_config(guild_id) is None:
            flash(f"Guild {guild_id} not found.", "error")
            return redirect(url_for("guilds"))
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
            return redirect(url_for("guilds"))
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
            return redirect(url_for("guilds"))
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
        flash(
            "Schedule removed." if ok else "Schedule not found.",
            "ok" if ok else "error",
        )
        return redirect(url_for("guild_detail", guild_id=guild_id))

    @app.post("/guilds/<int:guild_id>/sleeptime/add")
    @login_required
    def guild_sleeptime_add(guild_id: int):
        if storage.get_guild_config(guild_id) is None:
            flash(f"Guild {guild_id} not found.", "error")
            return redirect(url_for("guilds"))
        try:
            start_hour = int(request.form.get("start_hour", ""))
            start_minute = int(request.form.get("start_minute", "0"))
            end_hour = int(request.form.get("end_hour", ""))
            end_minute = int(request.form.get("end_minute", "0"))
        except (TypeError, ValueError):
            flash("Invalid sleeptime values.", "error")
            return redirect(url_for("guild_detail", guild_id=guild_id))
        days = _form_weekdays(request.form.getlist("days")) or list(range(7))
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
            return redirect(url_for("guilds"))
        try:
            start_hour = int(request.form.get("start_hour", ""))
            start_minute = int(request.form.get("start_minute", ""))
            end_hour = int(request.form.get("end_hour", ""))
            end_minute = int(request.form.get("end_minute", ""))
            days = [
                int(d) for d in request.form.get("days", "").split(",") if d.strip()
            ]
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
            return redirect(url_for("guilds"))
        try:
            user_id = int((request.form.get("user_id") or "").strip())
        except (TypeError, ValueError):
            flash("User ID must be an integer.", "error")
            return redirect(url_for("guild_detail", guild_id=guild_id))
        ok = storage.add_bot_admin(guild_id, user_id)
        flash(
            "Bot admin added." if ok else "Already a bot admin.",
            "ok" if ok else "error",
        )
        return redirect(url_for("guild_detail", guild_id=guild_id))

    @app.post("/guilds/<int:guild_id>/admins/remove")
    @login_required
    def guild_admin_remove(guild_id: int):
        if storage.get_guild_config(guild_id) is None:
            flash(f"Guild {guild_id} not found.", "error")
            return redirect(url_for("guilds"))
        try:
            user_id = int((request.form.get("user_id") or "").strip())
        except (TypeError, ValueError):
            flash("User ID must be an integer.", "error")
            return redirect(url_for("guild_detail", guild_id=guild_id))
        ok = storage.remove_bot_admin(guild_id, user_id)
        flash(
            "Bot admin removed." if ok else "User was not a bot admin.",
            "ok" if ok else "error",
        )
        return redirect(url_for("guild_detail", guild_id=guild_id))

    @app.get("/subscribers")
    @login_required
    def subscribers():
        return render_template(
            "subscribers.html",
            nav_tab="subscribers",
            subscribers=storage.list_subscriber_profiles(),
        )

    @app.get("/subscribers/<int:user_id>")
    @login_required
    def subscriber_detail(user_id: int):
        profile = storage.get_subscriber_profile(user_id)
        if profile is None:
            flash(f"Subscriber {user_id} not found.", "error")
            return redirect(url_for("subscribers"))
        bus = storage.get_bus_subscriptions_for_user(user_id)
        usage = usage_buckets(user_id=user_id)
        return render_template(
            "subscriber_detail.html",
            nav_tab="subscribers",
            profile=profile,
            bus=bus,
            usage_json=json.dumps(usage),
        )

    @app.post("/subscribers/<int:user_id>/block")
    @login_required
    def subscriber_block(user_id: int):
        blocked = request.form.get("blocked") == "on"
        storage.set_dm_blocked(user_id, blocked)
        _log("Subscriber %s blocked=%s", user_id, blocked)
        flash("Block setting saved.", "ok")
        return redirect(url_for("subscriber_detail", user_id=user_id))

    @app.get("/data")
    @login_required
    def data_browser():
        tree = list_data_tree()
        selected = (request.args.get("path") or "").strip()
        content: str | None = None
        title = selected or "data/"
        if selected and selected not in {".", "data"}:
            candidate = (storage.DATA_DIR / selected).resolve()
            root = storage.DATA_DIR.resolve()
            try:
                candidate.relative_to(root)
            except ValueError:
                flash("Invalid path.", "error")
                return redirect(url_for("data_browser"))
            if candidate.is_file():
                title = selected
                if candidate.stat().st_size <= 1_000_000:
                    try:
                        content = candidate.read_text(encoding="utf-8")
                    except (OSError, UnicodeDecodeError):
                        content = "(binary or unreadable file)"
                else:
                    content = f"(file too large: {candidate.stat().st_size} bytes)"
        return render_template(
            "data.html",
            nav_tab="data",
            tree=tree,
            selected=selected,
            content=content,
            title=title,
        )

    @app.get("/actions")
    @login_required
    def actions():
        profile = get_bot_profile()
        return render_template(
            "actions.html",
            nav_tab="actions",
            profile=profile,
            calendar_keywords=storage.get_calendar_emoji_rules(),
            results=get_admin_command_results(8),
            weather_range_min=MIN_WEATHER_THREAT_RANGE_MILES,
            weather_range_max=MAX_WEATHER_THREAT_RANGE_MILES,
            weather_range_step=WEATHER_THREAT_RANGE_STEP_MILES,
            weather_lookahead_min=MIN_WEATHER_LOOKAHEAD_MINUTES,
            weather_lookahead_max=MAX_WEATHER_LOOKAHEAD_MINUTES,
            weather_lookahead_step=WEATHER_LOOKAHEAD_STEP_MINUTES,
            weather_dbz_min=MIN_WEATHER_MIN_DBZ,
            weather_dbz_max=MAX_WEATHER_MIN_DBZ,
            weather_dbz_step=WEATHER_MIN_DBZ_STEP,
        )

    @app.post("/actions/clear-bus")
    @login_required
    def actions_clear_bus():
        removed = storage.clear_bus_map_cache()
        _log("Cleared bus map cache: maps_removed=%s", removed)
        flash(
            f"Cleared {removed} cached route map{'s' if removed != 1 else ''}.",
            "ok",
        )
        return redirect(url_for("actions"))

    @app.post("/actions/invalidate-calendar")
    @login_required
    def actions_invalidate_calendar():
        count = storage.invalidate_calendar_cache()
        _log("Invalidated %s calendar months", count)
        flash(f"Marked {count} calendar month(s) stale.", "ok")
        return redirect(url_for("actions"))

    @app.post("/actions/calendar-keyword-add")
    @login_required
    def actions_calendar_keyword_add():
        emoji = (request.form.get("emoji") or "").strip()
        keywords = (request.form.get("keywords") or "").strip()
        rule = storage.add_calendar_emoji_rule(emoji, keywords)
        if rule is None:
            flash("Need a non-empty emoji and at least one keyword.", "error")
            return redirect(url_for("actions"))
        _log("Added calendar emoji rule %s → %s", rule["id"], rule["emoji"])
        flash(f"Added emoji rule {rule['emoji']}.", "ok")
        return redirect(url_for("actions"))

    @app.post("/actions/calendar-keyword-update")
    @login_required
    def actions_calendar_keyword_update():
        rule_id = (request.form.get("rule_id") or "").strip()
        emoji = (request.form.get("emoji") or "").strip()
        keywords = (request.form.get("keywords") or "").strip()
        if not storage.update_calendar_emoji_rule(
            rule_id, emoji=emoji, keywords=keywords
        ):
            flash("Could not update that keyword rule.", "error")
            return redirect(url_for("actions"))
        _log("Updated calendar emoji rule %s", rule_id)
        flash("Updated emoji keyword rule.", "ok")
        return redirect(url_for("actions"))

    @app.post("/actions/calendar-keyword-delete")
    @login_required
    def actions_calendar_keyword_delete():
        rule_id = (request.form.get("rule_id") or "").strip()
        if not storage.remove_calendar_emoji_rule(rule_id):
            flash("Keyword rule not found.", "error")
            return redirect(url_for("actions"))
        _log("Deleted calendar emoji rule %s", rule_id)
        flash("Deleted emoji keyword rule.", "ok")
        return redirect(url_for("actions"))

    @app.post("/actions/force-uod")
    @login_required
    def actions_force_uod():
        cmd_id = enqueue_admin_command("force_uod")
        _log("Queued force_uod %s", cmd_id)
        flash(f"Queued forced UOD update (id {cmd_id}). Bot will process within ~5s.", "ok")
        return redirect(url_for("actions"))

    @app.post("/actions/uod-polling")
    @login_required
    def actions_uod_polling():
        raw_minutes = (request.form.get("uod_poll_minutes") or "").strip()
        try:
            minutes = int(raw_minutes)
        except ValueError:
            flash("UOD poll interval must be an integer.", "error")
            return redirect(url_for("actions"))
        if minutes < MIN_UOD_POLL_MINUTES:
            flash(f"UOD poll interval must be at least {MIN_UOD_POLL_MINUTES} minutes.", "error")
            return redirect(url_for("actions"))
        night = request.form.get("uod_night_slowdown") == "1"
        overclock = request.form.get("uod_weather_overclock") == "1"
        save_bot_profile(
            uod_poll_minutes=minutes,
            uod_night_slowdown=night,
            uod_weather_overclock=overclock,
        )
        cmd_id = enqueue_admin_command("apply_polling_settings")
        _log(
            "Saved UOD polling minutes=%s night=%s overclock=%s; queued %s",
            minutes,
            night,
            overclock,
            cmd_id,
        )
        flash(
            f"Saved UOD polling ({minutes} min"
            f"{'; night slowdown' if night else ''}"
            f"{'; weather overclock' if overclock else ''}).",
            "ok",
        )
        return redirect(url_for("actions"))

    @app.post("/actions/refresh-radar")
    @login_required
    def actions_refresh_radar():
        cmd_id = enqueue_admin_command("refresh_radar")
        _log("Queued refresh_radar %s", cmd_id)
        flash(f"Queued radar refresh (id {cmd_id}).", "ok")
        return redirect(url_for("actions"))

    @app.post("/actions/weather-polling")
    @login_required
    def actions_weather_polling():
        raw_minutes = (request.form.get("weather_poll_minutes") or "").strip()
        raw_range = (request.form.get("weather_threat_range_miles") or "").strip()
        raw_lookahead = (request.form.get("weather_lookahead_minutes") or "").strip()
        raw_dbz = (request.form.get("weather_min_dbz") or "").strip()
        try:
            minutes = int(raw_minutes)
        except ValueError:
            flash("Weather poll interval must be an integer.", "error")
            return redirect(url_for("actions"))
        try:
            range_miles = float(raw_range)
        except ValueError:
            flash("Detection range must be a number.", "error")
            return redirect(url_for("actions"))
        try:
            lookahead = int(float(raw_lookahead))
        except ValueError:
            flash("Alert window must be a number of minutes.", "error")
            return redirect(url_for("actions"))
        try:
            min_dbz = int(float(raw_dbz))
        except ValueError:
            flash("Minimum reflectivity must be a number of dBZ.", "error")
            return redirect(url_for("actions"))
        if minutes < MIN_WEATHER_POLL_MINUTES:
            flash(
                f"Weather poll interval must be at least {MIN_WEATHER_POLL_MINUTES} minutes.",
                "error",
            )
            return redirect(url_for("actions"))
        if range_miles < MIN_WEATHER_THREAT_RANGE_MILES:
            flash(
                f"Detection range must be at least {MIN_WEATHER_THREAT_RANGE_MILES} mile(s).",
                "error",
            )
            return redirect(url_for("actions"))
        if range_miles > MAX_WEATHER_THREAT_RANGE_MILES:
            flash(
                f"Detection range must be at most {MAX_WEATHER_THREAT_RANGE_MILES:g} mile(s).",
                "error",
            )
            return redirect(url_for("actions"))
        if lookahead < MIN_WEATHER_LOOKAHEAD_MINUTES:
            flash(
                f"Alert window must be at least {MIN_WEATHER_LOOKAHEAD_MINUTES} minutes.",
                "error",
            )
            return redirect(url_for("actions"))
        if lookahead > MAX_WEATHER_LOOKAHEAD_MINUTES:
            flash(
                f"Alert window must be at most {MAX_WEATHER_LOOKAHEAD_MINUTES} minutes.",
                "error",
            )
            return redirect(url_for("actions"))
        if min_dbz < MIN_WEATHER_MIN_DBZ:
            flash(
                f"Minimum reflectivity must be at least {MIN_WEATHER_MIN_DBZ} dBZ.",
                "error",
            )
            return redirect(url_for("actions"))
        if min_dbz > MAX_WEATHER_MIN_DBZ:
            flash(
                f"Minimum reflectivity must be at most {MAX_WEATHER_MIN_DBZ} dBZ.",
                "error",
            )
            return redirect(url_for("actions"))
        range_miles = clamp_threat_range_miles(range_miles)
        lookahead = clamp_lookahead_minutes(lookahead)
        min_dbz = clamp_min_dbz(min_dbz)
        night = request.form.get("weather_night_slowdown") == "1"
        confirm = request.form.get("weather_confirm_double_check") == "1"
        save_bot_profile(
            weather_poll_minutes=minutes,
            weather_threat_range_miles=range_miles,
            weather_lookahead_minutes=lookahead,
            weather_min_dbz=min_dbz,
            weather_night_slowdown=night,
            weather_confirm_double_check=confirm,
        )
        cmd_id = enqueue_admin_command("apply_polling_settings")
        _log(
            "Saved weather polling minutes=%s range=%s lookahead=%s dbz=%s night=%s confirm=%s; queued %s",
            minutes,
            range_miles,
            lookahead,
            min_dbz,
            night,
            confirm,
            cmd_id,
        )
        flash(
            f"Saved weather polling ({minutes} min, {format_threat_range_miles(range_miles)} mi, "
            f"{format_lookahead_minutes(lookahead).lower()} window, {format_min_dbz(min_dbz)}"
            f"{'; night slowdown' if night else ''}"
            f"{'; double-check confirm' if confirm else ''}).",
            "ok",
        )
        return redirect(url_for("actions"))

    @app.post("/actions/activity")
    @login_required
    def actions_activity():
        name = (request.form.get("activity_name") or "").strip()[:128]
        if not name:
            flash("Activity name required.", "error")
            return redirect(url_for("actions"))
        save_bot_profile(activity_name=name)
        cmd_id = enqueue_admin_command("set_activity", {"activity_name": name})
        _log("Queued set_activity %s → %s", cmd_id, name)
        flash(f"Queued activity update (Watching {name}).", "ok")
        return redirect(url_for("actions"))

    @app.post("/actions/activity-overrides")
    @login_required
    def actions_activity_overrides():
        uod_on = request.form.get("override_uod") == "1"
        weather_on = request.form.get("override_weather") == "1"
        save_bot_profile(
            activity_override_uod=uod_on,
            activity_override_weather=weather_on,
        )
        cmd_id = enqueue_admin_command(
            "set_activity_overrides",
            {"uod": uod_on, "weather": weather_on},
        )
        _log(
            "Queued set_activity_overrides %s uod=%s weather=%s",
            cmd_id,
            uod_on,
            weather_on,
        )
        flash("Queued activity override update.", "ok")
        return redirect(url_for("actions"))

    @app.post("/actions/description")
    @login_required
    def actions_description():
        description = (request.form.get("description") or "")[:400]
        save_bot_profile(description=description)
        cmd_id = enqueue_admin_command("set_description", {"description": description})
        _log("Queued set_description %s", cmd_id)
        flash("Queued bot description update.", "ok")
        return redirect(url_for("actions"))

    @app.get("/logs")
    @login_required
    def logs():
        return render_template(
            "logs.html",
            nav_tab="logs",
            bot_tail=read_log_tail(BOT_LOG_PATH),
            admin_tail=read_log_tail(ADMIN_LOG_PATH),
        )

    @app.get("/api/logs/tail")
    @login_required
    def api_logs_tail():
        source = (request.args.get("source") or "bot").strip()
        path = BOT_LOG_PATH if source == "bot" else ADMIN_LOG_PATH
        return jsonify({"source": source, "text": read_log_tail(path)})

    @app.get("/api/logs/stream")
    @login_required
    def api_logs_stream():
        source = (request.args.get("source") or "bot").strip()
        path = BOT_LOG_PATH if source == "bot" else ADMIN_LOG_PATH

        @stream_with_context
        def generate():
            pos = path.stat().st_size if path.exists() else 0
            # Send current tail first.
            yield f"data: {json.dumps({'text': read_log_tail(path)})}\n\n"
            while True:
                try:
                    if path.exists():
                        size = path.stat().st_size
                        if size < pos:
                            pos = 0
                        if size > pos:
                            with path.open("rb") as f:
                                f.seek(pos)
                                chunk = f.read().decode("utf-8", errors="replace")
                                pos = f.tell()
                            if chunk:
                                yield f"data: {json.dumps({'append': chunk})}\n\n"
                except OSError:
                    pass
                time.sleep(1)

        return Response(generate(), mimetype="text/event-stream")

    @app.get("/api/usage")
    @login_required
    def api_usage():
        guild_raw = request.args.get("guild_id")
        user_raw = request.args.get("user_id")
        guild_id = int(guild_raw) if guild_raw else None
        user_id = int(user_raw) if user_raw else None
        return jsonify(usage_buckets(guild_id=guild_id, user_id=user_id))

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
