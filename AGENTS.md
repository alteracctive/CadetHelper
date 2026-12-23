# AGENTS.md — context for AI coding agents working on CadetHelper

Read this file before changing CadetHelper code. Prefer these conventions over inventing new patterns.

## What this project is

CadetHelper is a **multi-server Discord bot** (Python + `discord.py`) that polls the Texas A&M Corps of Cadets WordPress REST API for Uniform of the Day (UOD) changes and posts a maroon embed to each configured guild channel. It can also post opt-in rain/thunder alerts for Texas A&M main campus using the National Weather Service API, and optional personal Aggie Spirit bus ETA DMs via the public Ride Systems tracker.

It does **not** scrape authenticated intranet pages or handle SSO/login cookies. Public Aggie Spirit fetches use only the tracker’s anonymous CSRF cookie + token (same as the website).

## Architecture

| Piece | Role |
|-------|------|
| `bot.py` | Entry point: loads cogs, runs the client |
| `client.py` | Shared `commands.Bot` instance |
| `config.py` | Env/token, constants, logging (`cadethelper`) |
| `uod.py` | WP REST fetch + UOD embed builder |
| `events.py` | Tribe Events REST fetch + calendar month/day embeds |
| `weather.py` | NWS hourly fetch + rain/thunder threat detection (HRRR ≥ min dBZ) + Corps flag status + IEM HRRR forecast radar GIF + embeds |
| `bus.py` | Aggie Spirit (Ride Systems) routes/stops/next ETAs + bus DM embed |
| `certs/` | Bundled intermediate/root CA PEMs (`SSLcomTLSIssuingRSACAR1.pem`, `SSLcomTLSRSARootCA2022.pem`, `InCommonRSAOVSSLCA3.pem`) for Aggie Spirit TLS (server omits the chain) |
| `posting.py` | Channel resolve/permissions, send + broadcast (UOD + weather channels and DM subscribers) |
| `embeds.py` | Shared embed helpers (e.g. widen layout) |
| `views.py` | Ephemeral UI panels (`/setup` wizard, `/uod daily`, `/uod auto`, `/weather daily`, `/weather auto`, `/sleeptime`, `/help` tabs, `/subscriptions`, `/calendar`, `/bus eta`, `/bus map`, `/bus subscribe`, `/bus unsubscribe`) |
| `cogs/admin.py` | `/setup`, `/sleeptime` |
| `cogs/uod_cmds.py` | `/help`, `/uod` group (`show`, `announce`, `subscribe`, `channel`, `enable`, `daily`, `auto`), `/uod_forced` |
| `cogs/weather_cmds.py` | `/weather` group (`enable`, `channel`, `show`, `subscribe`, `daily`, `auto`), `/weather_alert` |
| `cogs/bus_cmds.py` | `/bus` group (`eta`, `map`, `subscribe`, `unsubscribe`), `/bus_forced` |
| `cogs/subscriptions.py` | `/subscriptions` (personal UOD/weather/bus DM panel; works in DMs) |
| `cogs/calendar_cmds.py` | `/calendar`, `/calendar_forced`, `/calendar_admin` |
| `cogs/utility.py` | `/ping`, `/link`, `/uptime` |
| `cogs/lifecycle.py` | `on_ready` / guild join-remove, hybrid slash-command sync (DM globals + guild) |
| `cogs/polling.py` | UOD change poll + Central Time auto-post (UOD + weather) + weather threat loops + bus DM schedule poll + admin command queue (~5s) |
| `cogs/errors.py` | Shared Manage Server / Bot Admin checks and error replies |
| `storage.py` | JSON persistence for per-guild channel config + last known UOD + weather state |
| `metrics.py` | Append-only action metrics (`data/metrics.jsonl`) for admin usage graphs |
| `admin_state.py` | Bot profile, admin command queue, radar GIF cache, log paths, data tree helper |
| `admin_web.py` | Entry point for the local admin dashboard (separate process from the Discord bot) |
| `admin_port.py` | Listen port for the admin dashboard (`ADMIN_PORT`; change here only) |
| `admin_app/` | Flask UI tabs: Dashboard / Guild / Subscriber / Data / Actions / Logs |
| `site_web.py` | Entry point for the public landing page & `/invite` redirect (separate process/container) |
| `site_port.py` | Listen port (`SITE_PORT`, `8011`) and `DISCORD_INVITE_URL` for the public site |
| `site_app/` | Public Flask site: `/` overview, `/commands` & `/setup` docs, `/add` invite info, `/invite` 302 redirect, and `/healthz` |
| `data/global.json` | Shared runtime state: `last_known_uod`, `last_weather_threat`, `first_uod_of_day`, `last_uod_poll_at` / `last_weather_poll_at` (gitignored). `last_weather_threat` may include `confirm_pending` / `confirm_first_seen_at` while waiting for a second HRRR check |
| `data/calendar.json` | Cached Corps calendar months (gitignored). Created on first `/calendar` use |
| `data/calendar_keywords.json` | System title→emoji keyword rules for calendar list/day buttons (gitignored). Seeded with defaults on first access; edited via Actions → Calendar |
| `data/subscribers.json` | Global DM opt-ins: `uod` / `weather` user id lists + optional `blocked` list (gitignored) |
| `data/metrics.jsonl` | Usage events for graphs (gitignored): slash commands + successful channel/DM sends |
| `data/bot_profile.json` | Persisted Watching activity name, optional UOD/weather activity-override prefs + timed override, application description, bot `started_at`, admin-tunable UOD/weather poll intervals + night slowdown / UOD weather-overclock toggles + weather threat range (0.25–5 mi) + weather alert window (15–120 min) + weather min dBZ (10–40) + weather double-check confirm (gitignored) |
| `data/admin_commands.json` | Pending/result queue from admin UI → bot process (gitignored) |
| `data/cache/radar.gif` | Last campus HRRR radar GIF for the admin Dashboard (gitignored) |
| `data/logs/bot.log` | Rotating Discord bot log (gitignored) |
| `data/logs/admin.log` | Rotating admin dashboard log (gitignored) |
| `data/bus_subscriptions.json` | Global Aggie Spirit DM schedules (gitignored): route/direction/stop + weekdays + CT time per user |
| `data/bus_maps/` | Cached route-map PNGs (`<week>/<route>__<direction>.png`) for the current week (gitignored) |
| `data/guild_calendars/<guild_id>.json` | Per-server calendar overlays: hidden Corps ids, title/emoji overrides, custom events (gitignored) |
| `data/guilds/<guild_id>.json` | Per-server channel/schedule/toggle config (gitignored). Created automatically |
| `.env` | `DISCORD_TOKEN` (bot) and `ADMIN_PASSWORD` (local dashboard); optional `ADMIN_SESSION_SECRET` (gitignored) |
| `requirements.txt` | Python deps |

### Data source (UOD)

- Endpoint: `https://cadets.tamu.edu/wp-json/wp/v2/pages/389`
- Read `content.rendered` HTML
- Find the UOD image: prefer legacy `<img class="wp-image-410" ...>`, else the first `<img>` under the **UOD** heading (Fusion image carousel uses `attachment-full` rather than `wp-image-410`)
- Use `src` (image URL) and `title` (uniform name; fall back to `alt`, then WP media title, then the filename)
- Always send a browser-like `User-Agent` + `Accept: application/json`; bare aiohttp clients get **403** HTML

### Data source (calendar / events)

- Endpoint: `https://cadets.tamu.edu/wp-json/tribe/events/v1/events` (`EVENTS_API`)
- Query by month with `start_date` / `end_date` (Central Time wall strings), `per_page=50`, paginate via `page` / `total_pages`
- Fields used: `id`, `title`, `url`, `all_day`, `start_date`, `end_date` (timezone `America/Chicago`)
- Same `HTTP_HEADERS` User-Agent as UOD; no login/SSO
- Cached per month in `data/calendar.json` under `months["YYYY-MM"]` = `{ "retrieved_at": "<ISO-8601 UTC>", "events": [ ... ] }`. Fresh cache (age < `CALENDAR_CACHE_DAYS`, default **4**) is served to all users; the next request after expiry re-fetches Tribe and updates storage. Buttons only for days that have events (rows 0–3, max 20; when more than 20 event days, show 19 + a **More** cycle button). Previous/Next/Close[/Back] always on the bottom row. Empty days appear in the text calendar only; event days are bold in the mini-calendar
- Event keyword emojis (list lines + day button labels; multiple shown when several apply): stored in `data/calendar_keywords.json` and editable under Actions → Calendar. Defaults: 🏈 (`vs` / `at` / `Texas A&M`), 🏃 (`Corps Run`), 🎉 (`holiday`), 🫡 (`review` / `Silver Taps`), 📚 (`Reading Day` / `exam`/`exams`). `/calendar` accepts optional `keywords` (comma-separated, case-insensitive) to show only matching event titles; Previous/Next keep the filter
- Browseable range: January 2025 through December 2028 (`CALENDAR_MIN_*` / `CALENDAR_MAX_*`); Previous/Next disabled at the edges
- Per-guild overlays (`data/guild_calendars/<guild_id>.json`): `hidden_ids` (Corps events removed for that server), `overrides` (`title` / `emoji` for Corps events), `custom` (server-only events with date + name + optional emoji). Applied only when viewing `/calendar` in that guild. Managed via `/calendar_admin`

### Data source (weather)

- NWS API (no API key): resolve `https://api.weather.gov/points/{TAMU_LAT},{TAMU_LON}` then fetch `forecastHourly`
- Fixed campus point: ~`30.6187, -96.3365` (MSC / Academic core)
- Threat window: hourly periods overlapping **now … now+`weather_lookahead_minutes`** (admin Actions → Weather slider; default **`WEATHER_LOOKAHEAD_MINUTES`** = **120** / 2 hours; **15–120** minutes in **15**-minute steps). Automatic rain/thunder announcements only fire when precip is expected inside this window (e.g. a **1 hour** setting will not alert for rain 90 minutes out)
- Threat **active** only when IEM HRRR simulated reflectivity **at or above** the configured minimum dBZ (default **`WEATHER_MIN_DBZ`** = **20**, light rain; admin Actions → Weather slider, **10–40** dBZ in **5** dBZ steps) appears inside the configured campus threat radius (default **`WEATHER_THREAT_RANGE_MILES`** = **5**; admin Actions → Weather slider, **0.25–5** miles in **0.25**-mile steps) during that window. IEM HRRR REFD uses the N0Q palette (index 0 = missing, index 1 = −32 dBZ, +0.5 dBZ/index); native pixels are ~0.02° / ~1.2 mi at campus, so sub-mile radii still inspect the campus pixel. NWS text/PoP classify rain vs thunder and supply PoP/temps, but cannot raise an alert alone (if the HRRR check fails, automatic alerts stay off — NWS PoP is too noisy by itself)
- Automatic **onset alerts** (guild + weather DMs): when Actions → Weather **double-check confirm** is on (default **on**; `weather_confirm_double_check` in `bot_profile.json`), a single HRRR hit does **not** alert. The poll stores `confirm_pending` on `last_weather_threat` and fetches again after **`WEATHER_CONFIRM_GAP_MINUTES`** (**15**, one native HRRR forecast step so the second check loads a later `refd_####` raster). Both hits must occur within **`WEATHER_CONFIRM_WINDOW_MINUTES`** (**20**). A clear second check (or an expired window) is treated as a brief false mixed signal and does not fan out. `/weather show`, `/weather_alert`, and scheduled `/weather auto` posts are not gated. Turning the setting off restores immediate rising-edge alerts
- NWS kinds: forecast text matches rain/thunder keywords **or** PoP ≥ `WEATHER_POP_THRESHOLD` (50)
- Same window: report **precipitation chance** (`pop_min`–`pop_max` %) and predicted **temp high/low** (°F) from NWS hourly periods
- Same `HTTP_HEADERS` User-Agent required by NWS
- Corps heat-index flag (best-effort): fetch `https://corpswx.dsaapps.tamu.edu/` HTML; parse heat index, flag name (e.g. Black Flag), last-updated text, and flag image URL. Included on weather alert embeds and `/weather show` with work/rest safety rules (does not trigger alerts by itself)
- Flag safety rules (work/rest minutes): No Flag 83–86.9 (E unlimited / M unlimited / H 40/20); Green 87–89.9 (E unlimited / M 50/10 / H 30/30); Yellow 90–92.9 (E unlimited / M 40/20 / H 20/40); Red 93–94.9 (E unlimited / M 30/30 / H 10/50); Black 95+ (E 50/20 / M 20/40 / H 0/0)
- `/weather show` map: animated OSM + **Iowa State IEM NCEP HRRR** simulated reflectivity GIF for the **next ~3 hours** (`WEATHER_MAP_GIF_LOOKAHEAD_MINUTES` = **180**; native 15-minute forecast steps, blended to 5-minute GIF frames, CT timestamps; +1 hold frame at start and +2 at end), cropped to `WEATHER_MAP_RANGE_MILES` (15) around campus (Pillow); no API key. Uses free IEM HRRR REFD rasters (`data/gis/images/4326/hrrr/refd_####.png`) starting at the forecast minute valid “now”. Automatic weather alerts attach the same GIF. **Detection/alerts use the admin-tunable** `weather_lookahead_minutes` window (default 2 hours)

### Data source (bus / Aggie Spirit)

- Live tracker: `https://aggiespirit.ts.tamu.edu/` (Ride Systems MyRide; **no official public API**)
- TLS: the host sends only the leaf cert (currently issued by **SSL.com TLS Issuing RSA CA R1** → **SSL.com TLS RSA Root CA 2022**). OpenSSL in Docker fails with `unable to get local issuer certificate` unless the intermediate (and root on older Debian bundles) is in the trust store. `bus.py` loads all `certs/*.pem` files into the session SSL context (verification stays on; do not set `ssl=False`)
- Auth (anonymous CSRF, not login/SSO): `GET /RouteMap` → cookie `.MyRide.RequestVerificationToken` + base64-decoded third arg of `RouteMap.init(...)` as `RequestVerificationToken` header; same `HTTP_HEADERS` User-Agent
- Routes/directions: `POST /RouteMap/GetBaseData/` (live-fetched on every `/bus` route list)
- Stops for a route direction: `POST /RouteMap/GetPatternPaths/` (`routeKeys[]`) — live-fetched whenever stops are needed
- Next ETAs: `POST /RouteMap/GetNextDepartTimes/` (`routeDirectionKeys[i][routeKey|directionKey]` + `stopCode`); take first 3 `nextDeparts` (prefer `estimatedDepartTimeUtc`)
- Live vehicles: `POST /RouteMap/GetVehicles/` (`routeKeys[]`); read `vehiclesByDirections[*].vehicles` with `location.latitude` / `longitude` / `heading` (skip `isGhost`)
- Route maps: rendered from GetPatternPaths geometry (OSM basemap + polyline + stop dots) and stored under `data/bus_maps/<week_key>/` with a sibling `.meta.json` projection for **one week** (`week_key` is the Monday date; week rolls at **Monday 07:00 AM CT**). Attached on the stop-selection step of `/bus subscribe` / `/bus eta`. `/bus eta` and `/bus map` overlay live vehicle markers (white circle, blue outline) from `GetVehicles`; `/bus eta` keeps that live map on the ETA result (Refresh updates ETAs and positions). Routes, stops, ETAs, and vehicles are **always live-fetched** — only the drawn PNG is cached. `/bus_forced` and Actions → Clear bus map cache wipe the PNGs so the next view redraws
- Subscriptions are **global per user** in `data/bus_subscriptions.json`: `{ "subscriptions": [ { "id", "user_id", "route_key", "route_short_name", "route_name", "direction_key", "direction_name", "destination", "stop_code", "stop_name", "hour", "minute", "days", "last_fire" }, ... ] }`
- Cap: `BUS_MAX_SUBSCRIPTIONS_PER_USER` (default **10**). Closed DMs remove **all** of that user’s bus subscriptions

### Multi-guild model

- UOD is **global** (one API source). `last_known_uod` in `data/global.json` is `{ "src": "<image url>", "title": "<name>", "retrieved_at": "<ISO-8601 UTC>" }` (legacy string URL still accepted when reading; `retrieved_at` optional on old entries).
- Operational day starts at **7:00 AM CT** (`POLLING_DAY_START_HOUR`). `first_uod_of_day` in `data/global.json` is `{ "src", "title", "day_key": "YYYY-MM-DD", "retrieved_at" }` — the first successful UOD fetch after 7 AM for that day. Times before 7 AM belong to the previous `day_key`.
- Corps calendar months are **global**. `data/calendar.json` holds `months` mapping `"YYYY-MM"` → `{ "retrieved_at": "<ISO-8601 UTC>", "events": [ { "id", "title", "url", "all_day", "start_date", "end_date" }, ... ] }` with a 4-day TTL (`CALENDAR_CACHE_DAYS`). Legacy `calendar_months` inside `global.json` is migrated into this file on first access.
- Weather threat is **global** (one campus). `last_weather_threat` in `data/global.json` is `{ "active": bool, "kinds": ["rain"|"thunder"], "summary": str, "retrieved_at": "<ISO-8601 UTC>", "notified_guild_ids": [guild_id, ...], "notified_user_ids": [user_id, ...], optional "temp_high"/"temp_low"/"pop_max"/"pop_min", optional "flag": {…}, optional "expected_at"/"expected_text" (when precip is expected on campus), optional "alert_posts" (automatic alert `{kind, channel_id|user_id, message_id}` locations so later polls can edit expected timing), optional "confirm_pending" / "confirm_first_seen_at" (first HRRR hit while waiting for double-check) }`. Temp/PoP/flag/onset timing are refreshed on each weather poll for the admin Dashboard. `notified_guild_ids` / `notified_user_ids` track which guilds and DM subscribers already got an automatic alert for the current threat episode (cleared on clear or new onset). Pending confirmation is **not** `active` and does not notify.
- DM subscriptions are **global per user** (not per guild). `data/subscribers.json` is `{ "uod": [user_id, ...], "weather": [user_id, ...], "blocked": [user_id, ...] }`. `/uod subscribe` / `/weather subscribe` update this file; interacting on multiple servers uses the same lists. Users in `blocked` receive **no** UOD/weather/bus DMs (admin dashboard toggle). Bus ETA schedules live separately in `data/bus_subscriptions.json` (multiple per user).
- Legacy `data/config.json` (all guilds in one file) is migrated on first access into `global.json` + `guilds/<id>.json`, then renamed to `config.json.bak`.
- Alert **channels are per guild** (`data/guilds/<guild_id>.json`). Leading meta fields (written first in the JSON):
  - `guild_name`: Discord server name; set/refreshed on `on_guild_join` and each `on_ready` (bot restart)
  - `setup_completed`: bool (default `false`; missing key treated as `true` only when `channel_id` is already set — grandfathered configs). Set to `true` when an admin finishes the `/setup` wizard (**Finish**). Until then, most slash commands reply asking to run setup first; automatic UOD/weather posts are skipped. Personal commands still work without setup: `/setup`, `/subscriptions`, `/help`, `/ping`, `/link`, `/uptime`, `/uod show|announce|subscribe`, `/weather show|subscribe`, `/bus eta|map|subscribe|unsubscribe`, `/calendar`
  - `interactions_enabled`: bool (default `true`). Developer kill-switch in the guild JSON: when `false`, slash commands get a short “disabled” reply (so Discord does not hang on “Sending message…”), component/autocomplete interactions are blocked, and automatic posts are skipped until set back to `true`
  - `channel_id`: default auto-message channel
  - `uod_channel_id`: optional UOD override (`null` → use `channel_id`)
  - `weather_channel_id`: optional weather override (`null` → use `channel_id`)
  - Resolved UOD channel = override or default; resolved weather channel = override or default
- `bot_admin_ids`: list of Discord user IDs who may configure the bot without Manage Server (default `[]`). Only Manage Server may edit this list in `/setup`
- Per-guild schedule fields (defaults applied when missing):
  - `daily_days`: list of weekdays `0=Mon … 6=Sun` allowed for **automatic UOD change alerts** (default `[0,1,2,3,4]` Mon–Fri). Does **not** gate scheduled `/uod auto` posts or personal DMs
  - `auto_schedules`: list of `{ "weekday", "hour", "minute" }` in **America/Chicago** (Central Time) for scheduled UOD posts; fires independently of `daily_days`
  - `last_auto_fire`: last fired UOD auto CT minute key (`YYYY-MM-DDTHH:MM`) to avoid duplicate posts
  - `weather_daily_days`: list of weekdays `0=Mon … 6=Sun` allowed for **automatic weather threat alerts** (default `[0,1,2,3,4]` Mon–Fri). Does **not** gate scheduled `/weather auto` posts or personal DMs
  - `weather_auto_schedules`: list of `{ "weekday", "hour", "minute" }` in **America/Chicago** for scheduled weather posts; fires independently of `weather_daily_days`
  - `last_weather_auto_fire`: last fired weather auto CT minute key (`YYYY-MM-DDTHH:MM`)
  - `sleeptime_periods`: list of quiet windows `{ "start_hour", "start_minute", "end_hour", "end_minute", "days" }` in Central Time (default `[]`). Window is `[start, end)`; overnight when start ≥ end. `days` defaults to all weekdays when missing/empty. Skips **all automatic** posts for that guild: scheduled auto UOD, UOD change broadcasts, scheduled auto weather, and weather threat alerts. Does **not** block user-called messages (`/uod show`, `/uod announce`, `/weather show`, `/calendar`, `/uod_forced`, etc.) or **personal DM subscriptions**.
- Per-guild alert toggles (defaults applied when missing):
 - `uod_change_enabled`: bool (default `true`; `/uod enable` or `/setup` UOD step)
 - `weather_enabled`: bool (default `false`; must `/weather enable` or `/setup` Weather step)
- On UOD image URL change, post the same embed to **every** guild with `setup_completed`, `interactions_enabled`, `uod_change_enabled`, a resolvable UOD channel, and current CT weekday in `daily_days` (`broadcast_uod` with `respect_sleeptime=True`); guilds in sleeptime or outside `daily_days` are skipped for that change. Also DM users in `subscribers.json` → `uod` **only when** the new `src` differs from `first_uod_of_day` for the current operational day (7 AM CT baseline; guild sleeptime and `daily_days` do not apply; closed DMs auto-unsubscribe). The 7 AM first poll seeds the baseline and does not DM subscribers for that seed.
- On weather threat **onset** (clear → active), fan-out to weather-enabled guilds that are set up and interactions-enabled and whose CT weekday is in `weather_daily_days` (`broadcast_weather` with `respect_sleeptime=True`). Guilds in sleeptime or outside `weather_daily_days` are skipped and can be catch-up notified on later polls while the threat stays active. No re-alert for guilds already in `notified_guild_ids`; later polls **edit** those automatic alerts (and weather DMs) in place when expected rain/thunder timing changes. Clear then re-onset can alert again. Also DM users in `subscribers.json` → `weather` once per episode (`notified_user_ids`; closed DMs auto-unsubscribe; ignores guild daily days).
- Removing the bot from a guild deletes that guild’s config and guild calendar overlay (`on_guild_remove`).

### Slash commands

| Command | Who | Behavior |
|---------|-----|----------|
| `/setup` | Manage Server or Bot Admin | Ephemeral step-by-step wizard: **Bot Admins** (Manage Server only to edit) → **Channel** (default auto channel; required before Next) → **UOD** (optional override + change-alert toggle) → **Weather** (optional override + weather-alert toggle) → **Sleeptime** (quiet hours; optional). **Finish** marks `setup_completed`. Allowed even when setup is not yet complete; other **server** commands are blocked until then (personal subscription/utility commands listed under `/subscriptions` / `/help` still work) |
| `/uod channel channel:` | Manage Server or Bot Admin | Sets default channel if unset, otherwise sets UOD override |
| `/uod enable enabled:` | Manage Server or Bot Admin | Turn UOD change alerts on (`true`) or off (`false`). Enabling needs a resolvable UOD channel. Does not affect scheduled auto posts or manual commands |
| `/uod daily` | Manage Server or Bot Admin | Ephemeral panel with 7 day toggle buttons (default Mon–Fri on). Selected days may receive **automatic UOD change alerts**. Does not affect `/uod auto` schedules or personal DMs |
| `/uod auto` | Manage Server or Bot Admin | Ephemeral panel to add/remove day+time schedules (Central Time); lists existing schedules. Scheduled posts fire on those times regardless of `/uod daily` |
| `/sleeptime` | Manage Server or Bot Admin | Ephemeral panel to add/remove quiet-hour windows (Central Time, hour precision, optional weekdays; overnight allowed). During sleeptime, **automatic** UOD (scheduled + change) and weather (scheduled + threat) alerts are skipped; user-called commands are not |
| `/help` | Anyone | Ephemeral tabbed command list (General / UOD / Weather / Bus / Calendar / Admin / Debug buttons) |
| `/subscriptions` | Anyone | Ephemeral panel to toggle personal **UOD** / **weather** DM opt-ins and add/remove **bus** ETA schedules. Works in servers and in a **DM with the bot** (no server access required). Same global subscriber/bus storage as the `/uod subscribe`, `/weather subscribe`, and `/bus` commands |
| `/ping` | Anyone | Ephemeral latency check (WebSocket + round-trip) |
| `/link` | Anyone | Ephemeral Corps links: [cadets.tamu.edu](https://cadets.tamu.edu/) and [corpsapps.tamu.edu](https://corpsapps.tamu.edu/) |
| `/uptime` | Anyone | Ephemeral how long the bot process has been online (duration + start time) |
| `/calendar` | Anyone | Ephemeral Corps events calendar. Month overview with buttons for event days only; click a day for details; Previous/Next month; Close. Optional `keywords` (comma-separated, case-insensitive) limits the view to matching titles and stays applied while browsing months. Serves cached month data from `calendar.json` when younger than 4 days; otherwise live-fetches Tribe and updates cache. Central Time months; browseable Jan 2025–Dec 2028 |
| `/calendar_forced` | Manage Server or Bot Admin | Marks all cached calendar months stale (`retrieved_at` far in the past). Does not fetch immediately; the next `/calendar` (or month navigation) for those months re-fetches from Tribe and updates `calendar.json` |
| `/calendar_admin` | Manage Server or Bot Admin | Ephemeral panel to add / edit / remove events for **this server only** (month navigator; select event; Add/Edit modals; Remove hides Corps events or deletes custom ones). Stored in `data/guild_calendars/<guild_id>.json` |
| `/uod show` | Anyone | Shows the **stored** UOD embed privately to the requester (ephemeral). Does **not** hit WordPress |
| `/uod announce` | Anyone | Posts the **stored** UOD embed to the current channel. Does **not** hit WordPress |
| `/uod subscribe enabled:` | Anyone | Opt in (`true`) or out (`false`) of **global** UOD DMs when the uniform differs from the **first UOD of the day** (day starts 7:00 AM CT). `enabled` is required. Stored in `data/subscribers.json`; enabling probes DMs first |
| `/uod_forced` | Manage Server or Bot Admin | Fetches live WP data, updates stored `{src, title, retrieved_at}`. If image URL changed, fan-out alerts to guilds with change alerts enabled **and** UOD DM subscribers; always replies with the result. Optional `channel:` posts this server's change alert to that text channel instead of its UOD/default channel (other guilds and DMs still fan out) |
| `/weather enable enabled:` | Manage Server or Bot Admin | Turn weather alerts on (`true`) or off (`false`). Enabling needs a resolvable default or weather channel |
| `/weather channel channel:` | Manage Server or Bot Admin | Set weather channel override (same permission checks as UOD) |
| `/weather daily` | Manage Server or Bot Admin | Ephemeral panel with 7 day toggle buttons (default Mon–Fri on). Selected days may receive **automatic weather threat alerts**. Does not affect `/weather auto` schedules or personal DMs |
| `/weather auto` | Manage Server or Bot Admin | Ephemeral panel to add/remove day+time weather schedules (Central Time); lists existing schedules. Scheduled posts fire on those times regardless of `/weather daily` |
| `/weather show` | Anyone | Ephemeral: live NWS outlook for the configured alert window (rain/thunder + temp high/low), Corps flag + safety rules, and a campus-centered **IEM HRRR** forecast reflectivity **GIF** for the **next ~3 hours** (5-minute steps, CT timestamps) cropped to **15 miles** (OSM basemap). Threat detection uses the same admin-tunable window |
| `/weather subscribe enabled:` | Anyone | Opt in (`true`) or out (`false`) of **global** rain/thunder alert DMs. `enabled` is required. Same `subscribers.json` file as UOD; enabling probes DMs first |
| `/bus eta` | Anyone | Ephemeral wizard: route → stop (+ change direction). Shows the next 3 live ETAs for that stop plus the route map with live bus markers (Refresh updates both) |
| `/bus map` | Anyone | Ephemeral wizard: route → live map (+ change direction / Refresh). Reuses the weekly cached route-map PNG when present and overlays live vehicles (white circle, blue outline bus markers) from `GetVehicles` |
| `/bus subscribe` | Anyone | Ephemeral wizard: route → stop (+ change direction) → weekdays + CT time. Saves a global Aggie Spirit ETA DM schedule (`bus_subscriptions.json`); probes DMs first; multiple allowed up to `BUS_MAX_SUBSCRIPTIONS_PER_USER` |
| `/bus unsubscribe` | Anyone | Ephemeral panel listing the user’s bus subscriptions; remove one at a time |
| `/bus_forced` | Manage Server or Bot Admin | Clears cached Aggie Spirit route-map PNGs and live-fetches the route list. Maps redraw on the next `/bus` map or stop-selection view |
| `/weather_alert` | Manage Server or Bot Admin | Posts a campus weather alert to **this server's** weather/default channel in the same format as automatic rain/thunder alerts (embed + radar GIF attached outside the embed). Uses a live fetch; does not require an active threat. Does not fan out to other guilds or DM subscribers. Optional `channel:` posts to that text channel instead |

On `on_guild_join`, bot creates/refreshes the guild JSON (`guild_name`, defaults), syncs commands, and posts a short “run `/setup`” tip in the system channel (or first writable text channel). On `on_ready`, every joined guild’s `guild_name` is refreshed.

Commands use **hybrid sync** on first `on_ready` / `on_guild_join` (not on every Discord reconnect — re-syncing each reconnect can rate-limit the REST API and leave slash commands stuck on “Sending message…”):
- **Global (DM context):** `/subscriptions` only — so it appears in a DM with the bot (global propagation can take up to ~1 hour the first time)
- **Per guild:** all commands (including `/subscriptions`) via `tree.copy_global_to(guild=…)` then `tree.sync(guild=…)` — instant in servers
Do **not** toggle `allowed_contexts` at sync time or mark commands `allowed_installs(users=True)` unless deliberately building a user-installable app — those flags can make Discord show slash commands while the gateway bot never receives/acks them.
A tree-level interaction gate enforces `interactions_enabled` and `setup_completed` (except `/setup` and the personal bypass list above). DMs (`guild is None`) are never gated by setup. **Only one bot process should run per Discord token** (local **or** Docker, not both); two instances can fight over gateway sessions and leave interactions unanswered.

### Poll loop

- Tick every 1 minute; runs a live UOD fetch when the effective interval has elapsed (default **`CHECK_INTERVAL_MINUTES`** / **30**, admin-tunable in Actions → UOD update; minimum **15**)
- Operational day starts at **7:00 AM CT**. Overnight (before 7 AM) the loop sleeps until 7:00 so the **first poll of the day** runs at that boundary, unless UOD **night slowdown** (19:00–07:00 CT → every **2 hours**) or **weather overclock** is active and currently applying
- Optional UOD **weather overclock** (Actions): when stored weather threat has `expected_at`, poll every **5** minutes within **30** minutes of onset, every **2** minutes within **10** minutes before through **10** minutes after; returns to the normal/night rate after that window, or earlier once onset has arrived **and** a UOD change alert was sent for that episode
- First successful fetch of the day seeds `first_uod_of_day` (no subscriber DMs for that baseline)
- First successful fetch ever only seeds `last_known_uod` (no messages)
- Later: if `src` differs from stored URL → update storage → fan-out embeds (`respect_sleeptime=True`; sleeptime guilds skipped) **and** DM UOD subscribers only if `src` ≠ `first_uod_of_day`
- Every successful fetch refreshes `retrieved_at` (and title) even when `src` is unchanged
- Last poll time is stored as `last_uod_poll_at` in `global.json` (also on failed fetches) so the admin Dashboard can count down to the next UOD fetch
- Compare on **image URL**, not title alone
- `/uod show` and `/uod announce` must read storage only; `/uod_forced` is the manual live refresh path

### Scheduled auto posts

- Loop every `AUTO_CHECK_SECONDS` (default 30) using **Central Time** (`America/Chicago`; requires `tzdata` on Windows)
- **UOD:** a guild fires when current CT weekday+time matches an `auto_schedules` entry **and** the guild is not inside a `sleeptime_periods` window **and** `setup_completed` / `interactions_enabled` are true. **`daily_days` is ignored** (that field only gates change alerts)
- Matching UOD schedules that fall in sleeptime are skipped and still consume `last_auto_fire` for that minute (no mid-minute retry)
- Before posting UOD: live-fetch WP UOD → update `last_known_uod` → post embed to that guild’s alert channel only (**does not** DM subscribers; DMs are for change alerts only). After 7 AM CT, may seed `first_uod_of_day` if missing
- Dedup UOD with per-guild `last_auto_fire` minute key
- **Weather:** same loop timing; a guild fires when current CT weekday+time matches a `weather_auto_schedules` entry **and** not in sleeptime **and** setup/interactions allow automation (does **not** require `weather_enabled`; **`weather_daily_days` is ignored**)
- Matching weather schedules in sleeptime consume `last_weather_auto_fire` for that minute
- Before posting weather: live-fetch NWS/campus outlook (+ radar GIF when available) → post to that guild’s weather/default channel only (**does not** DM subscribers; DMs are for threat alerts only)
- Dedup weather with per-guild `last_weather_auto_fire` minute key

### Weather poll loop

- Tick every 1 minute; runs a live fetch when the effective interval has elapsed (default **`WEATHER_CHECK_MINUTES`** / **10**, admin-tunable in Actions → Weather; minimum **5**). Optional **night slowdown** uses **60** minutes from **18:00–05:00 CT**
- Last poll time is stored as `last_weather_poll_at` in `global.json` (also on failed fetches) so the admin Dashboard can count down to the next weather fetch; a pending double-check uses the 15-minute confirmation gap instead
- Same 7:00 AM CT gate as UOD: overnight sleeps until 7:00 so the first weather poll of the day is at that boundary, unless weather night slowdown is enabled and the current CT hour is inside 18:00–05:00
- Live-fetch NWS hourly → evaluate the configured `weather_lookahead_minutes` window with IEM HRRR ≥ `weather_min_dbz` in the threat radius → update `last_weather_threat`
- When double-check confirm is on: first HRRR hit stores `confirm_pending` (not `active`); a second fetch ~15 minutes later must also show campus precip within 20 minutes of the first hit before onset is recorded. The wait skips the normal weather poll interval so the second check is a later 15-minute HRRR frame rather than the same raster. A clear second check or an expired window does not alert. Rechecks skip the overnight 7:00 AM wait so confirmation can finish
- Rising-edge + sleeptime/daily catch-up: broadcast with `respect_sleeptime=True` on **confirmed** onset and while active so guilds leaving quiet hours or entering an allowed `weather_daily_days` weekday still get one alert; skip guilds already in `notified_guild_ids`. DM weather subscribers once per episode (`notified_user_ids`)
- While threat remains active, refresh stored summary and **expected rain/thunder timing** (`expected_at` / `expected_text`) on every successful poll. Do not re-post to already-notified guilds or re-DM already-notified users. If `expected_text` changed, **edit** the episode’s automatic alert messages in place (`alert_posts`; radar GIF attachment stays) and refresh a live weather activity override’s name (does not restart the 2-hour timer). `/weather_alert` and scheduled `/weather auto` posts are snapshots and are not edited

### Bus schedule poll loop

- Loop every `BUS_CHECK_SECONDS` (default **60** / 1 minute); **no** 7:00 AM CT overnight gate (users may want early buses)
- Each tick: drop `data/bus_maps/` folders whose week is older than the current Monday-07:00 CT week (lazy refill on next `/bus map` or stop-selection view)
- For each subscription whose CT weekday is in `days` and whose hour:minute matches now, and whose `last_fire` is not this minute key: fetch next 3 ETAs → DM embed → set `last_fire`
- Matching minutes still consume `last_fire` if the fetch fails (no mid-minute retry spam)
- Guild sleeptime / daily days do **not** apply (personal DMs only)

### Embed contract (UOD)

- Title: `🪖 Uniform of the Day Update`
- Description: `Current UOD: **{title}**`
- Image: direct media URL from WP
- Color: Aggie maroon `0x500000`
- Footer + timestamp: `Retrieved` with Discord embed timestamp set to stored `retrieved_at` (shown in the viewer’s local time)

### Embed contract (weather)

- Title (alert): `Weather Alert — Texas A&M · Next {window}` (window from admin `weather_lookahead_minutes`, default **2 Hours**)
- Title (show): `Weather near Texas A&M · Next {window}`
- Description: **Forecast for the next {window}** header + summary/threat + **when rain/thunder is expected on campus** (from IEM HRRR onset when available, else earliest NWS precip period; **updated in place** on later weather polls for automatic alerts) + precipitation chance + **Temperature:** low°F - high°F + current Corps heat-index flag and work/rest safety rules (when available)
- File: IEM HRRR campus radar GIF (`radar.gif`, **next ~3 hours**) attached beside the embed (not `set_image`, same as `/weather show`) on automatic alerts and `/weather_alert`
- Color: Aggie maroon `0x500000`
- Footer + timestamp: `Retrieved` from fetch time (notes IEM HRRR / Corps WX as applicable)

### Embed contract (bus)

- Title: `Aggie Spirit bus status`
- Description: route + direction/destination + stop + numbered next 3 ETAs (CT clock + minutes until / due; est vs sched). `/bus eta` also notes live bus count
- Image (`/bus eta` only): live route map PNG (`live_bus_map.png`) with vehicle markers attached
- Color: Aggie maroon `0x500000`
- Footer + timestamp: `Retrieved · Aggie Spirit`

### Embed contract (calendar)

- Month title: `Corps Calendar — {Month} {Year}`
- Description: optional **Filtered by** line when `/calendar keywords` is set; text mini-calendar (ANSI code block; event days bold) + bullet list of event days/titles (one line per event)
- Day title: `Events on {Mon DD, YYYY}` with linked event titles and all-day / time labels
- Color: Aggie maroon `0x500000`
- Footer + timestamp: `Retrieved` from cached/fetched `retrieved_at`
- Interactive: event-day buttons (max 20 on rows 0–3; **More** cycles pages at 19+1 when needed) + Previous / Next / Back / Close always on bottom row; ephemeral; owner-gated

## Environment

```env
DISCORD_TOKEN=...
ADMIN_PASSWORD=...
# optional:
# ADMIN_SESSION_SECRET=...
```

There is **no** `CHANNEL_ID` env var. Channels are chosen with `/setup` per server (default channel; optional UOD/weather overrides). No weather API key is required.

The local admin dashboard (`python admin_web.py`) requires `ADMIN_PASSWORD`. It binds to `127.0.0.1` by default; set `ADMIN_BIND=0.0.0.0` when running in Docker so the published port works. The listen port is set in `admin_port.py` (`ADMIN_PORT`, default **8010** — keep `EXPOSE` / compose port mapping in sync). Optional `ADMIN_SESSION_SECRET` overrides the Flask session signing key (otherwise derived from `ADMIN_PASSWORD`).

Tabs: **Dashboard** (uptime, 24h action count, merged UOD, weather with flag/temp/confirming, live next-fetch countdown timers, usage graph), **Guild** (list with per-server 24h activity graphs + editors; detail usage chart at page end), **Subscriber** (list + block DMs; detail usage chart at page end), **Data** (`data/` tree browser), **Actions** (bus map cache clear, Calendar invalidate + emoji keyword CRUD, UOD update + poll settings, Weather radar refresh + poll/range/alert-window/min-dBZ/double-check settings, Watching activity + optional 2h UOD/weather overrides), **Logs** (live bot + website logs via SSE).

The dashboard shares `data/` with the bot. Discord-facing Actions enqueue into `data/admin_commands.json`; `PollingCog.check_admin_commands` (every 5s) applies them. **Polling settings** (Actions → UOD update / Weather) persist in `bot_profile.json` and queue `apply_polling_settings` so the bot can fetch immediately on the next 1-minute tick. Weather **range** (`weather_threat_range_miles`, 0.25–5 mi, 0.25 steps), **alert window** (`weather_lookahead_minutes`, 15–120 min, 15-minute steps), and **minimum reflectivity** (`weather_min_dbz`, 10–40 dBZ, 5 dBZ steps, default **20**) are sliders on that Weather form. Weather **double-check confirm** (`weather_confirm_double_check`, default on) is in that same Weather form. **Activity overrides** (Actions → Bot activity): optional checkboxes for UOD change (`Watching new UOD: {title}`) and weather onset (`Watching` the precip expected-start text, **refreshed** when later polls change that timing). Each override lasts **2 hours**, then presence returns to the normal activity name. If both would apply, **UOD wins**. Usage graphs read `data/metrics.jsonl` (slash commands as `user`, plus channel/DM sends tagged `automated` vs `user`). Radar GIF cache is `data/cache/radar.gif` (written whenever `fetch_radar_map_gif` succeeds; used on Discord weather posts).

Docker Compose runs the bot, admin dashboard, and public landing site as separate services (`discord-bot` + `admin` share `./data`; `site` serves `/` and `/invite` on port `8011` without secrets or `./data`). Still run **only one** Discord bot process per token (local **or** the `discord-bot` service, not both).

## Local run

```powershell
cd <repo>
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
# put DISCORD_TOKEN (and ADMIN_PASSWORD for the dashboard) in .env
python bot.py
# optional, separate terminal:
python admin_web.py
# open http://127.0.0.1:8010
# optional public landing page + /invite redirect:
python site_web.py
# open http://127.0.0.1:8011
```

## Rules for agents

1. **Never read `.env`**: do not open, read, cat, print, diff, or otherwise inspect `.env` (or any file that may contain `DISCORD_TOKEN`). Use `.env.example` for the expected keys only. If the user must change secrets, tell them what to edit — never load the real values into context.
2. **Keep multi-guild**: never hardcode a single channel ID; always go through `storage`.
3. **Do not commit secrets**: `.env`, tokens, or real `data/global.json` / `data/guilds/*.json` / `data/bus_subscriptions.json` / `data/subscribers.json` / `data/calendar_keywords.json` contents.
4. **Do not add login/SSO scraping** for cadets.tamu.edu; stick to the public WP JSON endpoints (UOD page + Tribe events). Aggie Spirit may use the public Ride Systems CSRF pair only (no account login).
5. **Preserve User-Agent** on HTTP fetches to that host (UOD page + Tribe events), to `api.weather.gov`, to `corpswx.dsaapps.tamu.edu`, to Iowa State IEM (`mesonet.agron.iastate.edu`), and to Aggie Spirit (`aggiespirit.ts.tamu.edu`). OSM tiles (`tile.openstreetmap.org`) must use the identifying `OSM_TILE_HEADERS` UA (not the browser-like `HTTP_HEADERS` string — OSM blocks that with a 403 tile image).
6. **Permission model**: `/setup`, `/uod channel`, `/uod enable`, `/uod daily`, `/uod auto`, `/sleeptime`, `/uod_forced`, `/calendar_forced`, `/calendar_admin`, `/weather enable`, `/weather channel`, `/weather daily`, `/weather auto`, `/weather_alert`, and `/bus_forced` require **Manage Server or Bot Admin**; only Manage Server may edit the Bot Admins list in `/setup`. `/calendar`, `/help`, `/subscriptions`, `/ping`, `/link`, `/uptime`, `/uod show`, `/uod announce`, `/uod subscribe`, `/weather show`, `/weather subscribe`, `/bus eta`, `/bus map`, `/bus subscribe`, and `/bus unsubscribe` are usable by anyone. `/subscriptions` is also registered globally so it works in a DM with the bot. Bot needs Send Messages + Embed Links in the chosen channel.
7. Prefer small, focused changes. Match existing logging style (`cadethelper` logger).
8. If adding features (e.g. role pings), keep them guild-aware and document them here.
9. Scheduled auto posts use **Central Time** (`America/Chicago`). Keep `tzdata` in requirements for Windows.

## Likely extension points

- New Corps features → add a cog under `cogs/` (keep slash commands guild-aware)
- Optional guild-scoped “announce on setup” test post
- Hosted deployment (systemd / Docker) — still one Discord bot process, many guilds; admin UI is a second process
- Weather role pings or weekday filters (guild-aware)
- Richer admin metrics (slash-command counts beyond successful posts)

## Out of scope / avoid

- Per-guild different UOD sources (there is only one Corps UOD)
- Per-guild different weather locations (campus point is fixed)
- Storing Discord tokens in `data/global.json` or guild JSON files
- Scraping HTML from authenticated Corps intranet pages
- Paid weather APIs / API keys for the campus alert path
