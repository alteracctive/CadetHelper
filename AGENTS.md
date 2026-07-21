# AGENTS.md — context for AI coding agents working on CadetHelper

Read this file before changing CadetHelper code. Prefer these conventions over inventing new patterns.

## What this project is

CadetHelper is a **multi-server Discord bot** (Python + `discord.py`) that polls the Texas A&M Corps of Cadets WordPress REST API for Uniform of the Day (UOD) changes and posts a maroon embed to each configured guild channel. It can also post opt-in rain/thunder alerts for Texas A&M main campus using the National Weather Service API.

It does **not** scrape authenticated intranet pages or handle SSO/cookies.

## Architecture

| Piece | Role |
|-------|------|
| `bot.py` | Entry point: loads cogs, runs the client |
| `client.py` | Shared `commands.Bot` instance |
| `config.py` | Env/token, constants, logging (`cadethelper`) |
| `uod.py` | WP REST fetch + UOD embed builder |
| `events.py` | Tribe Events REST fetch + calendar month/day embeds |
| `weather.py` | NWS hourly fetch + rain/thunder threat detection + Corps flag status + radar GIF loop + embeds |
| `posting.py` | Channel resolve/permissions, send + broadcast (UOD + weather) |
| `embeds.py` | Shared embed helpers (e.g. widen layout) |
| `views.py` | Ephemeral UI panels (`/setup` wizard, `/uod daily`, `/uod auto`, `/sleeptime`, `/help` tabs, `/calendar`) |
| `cogs/admin.py` | `/setup`, `/sleeptime` |
| `cogs/uod_cmds.py` | `/help`, `/uod` group (`show`, `announce`, `channel`, `change`, `daily`, `auto`), `/uod_forced` |
| `cogs/weather_cmds.py` | `/weather` group (`change`, `channel`, `show`) |
| `cogs/calendar_cmds.py` | `/calendar`, `/calendar_forced`, `/calendar_admin` |
| `cogs/utility.py` | `/ping` |
| `cogs/lifecycle.py` | `on_ready` / guild join-remove, command sync |
| `cogs/polling.py` | UOD change poll + Central Time auto-post + weather threat loops |
| `cogs/errors.py` | Shared Manage Server / Bot Admin checks and error replies |
| `storage.py` | JSON persistence for per-guild channel config + last known UOD + weather state |
| `data/global.json` | Shared runtime state: `last_known_uod`, `last_weather_threat` (gitignored) |
| `data/calendar.json` | Cached Corps calendar months (gitignored). Created on first `/calendar` use |
| `data/guild_calendars/<guild_id>.json` | Per-server calendar overlays: hidden Corps ids, title/emoji overrides, custom events (gitignored) |
| `data/guilds/<guild_id>.json` | Per-server channel/schedule/toggle config (gitignored). Created automatically |
| `.env` | `DISCORD_TOKEN` only (gitignored) |
| `requirements.txt` | Python deps |

### Data source (UOD)

- Endpoint: `https://cadets.tamu.edu/wp-json/wp/v2/pages/389`
- Read `content.rendered` HTML
- Find `<img class="wp-image-410" ...>`
- Use `src` (image URL) and `title` (uniform name; fall back to `alt`)
- Always send a browser-like `User-Agent` + `Accept: application/json`; bare aiohttp clients get **403** HTML

### Data source (calendar / events)

- Endpoint: `https://cadets.tamu.edu/wp-json/tribe/events/v1/events` (`EVENTS_API`)
- Query by month with `start_date` / `end_date` (Central Time wall strings), `per_page=50`, paginate via `page` / `total_pages`
- Fields used: `id`, `title`, `url`, `all_day`, `start_date`, `end_date` (timezone `America/Chicago`)
- Same `HTTP_HEADERS` User-Agent as UOD; no login/SSO
- Cached per month in `data/calendar.json` under `months["YYYY-MM"]` = `{ "retrieved_at": "<ISO-8601 UTC>", "events": [ ... ] }`. Fresh cache (age < `CALENDAR_CACHE_DAYS`, default **4**) is served to all users; the next request after expiry re-fetches Tribe and updates storage. Buttons only for days that have events (Discord 25-component limit; empty days appear in the text calendar only)
- Event keyword emojis (list lines + day button labels; multiple shown when several apply): 🏈 (`vs` / `at` / `Texas A&M`), 🏃 (`Corps Run`), 🎉 (`holiday`), 🫡 (`review` / `Silver Taps`), 📚 (`Reading Day` / `exam`/`exams`)
- Browseable range: January 2025 through December 2028 (`CALENDAR_MIN_*` / `CALENDAR_MAX_*`); Previous/Next disabled at the edges
- Per-guild overlays (`data/guild_calendars/<guild_id>.json`): `hidden_ids` (Corps events removed for that server), `overrides` (`title` / `emoji` for Corps events), `custom` (server-only events with date + name + optional emoji). Applied only when viewing `/calendar` in that guild. Managed via `/calendar_admin`

### Data source (weather)

- NWS API (no API key): resolve `https://api.weather.gov/points/{TAMU_LAT},{TAMU_LON}` then fetch `forecastHourly`
- Fixed campus point: ~`30.6187, -96.3365` (MSC / Academic core)
- Threat window: hourly periods overlapping **now … now+`WEATHER_LOOKAHEAD_MINUTES`** (default **120** / 2 hours)
- Threat if forecast text matches rain/thunder keywords **or** PoP ≥ `WEATHER_POP_THRESHOLD` (50)
- Same window: report predicted **temp high/low** (°F) from NWS hourly periods
- Same `HTTP_HEADERS` User-Agent required by NWS
- Corps heat-index flag (best-effort): fetch `https://corpswx.dsaapps.tamu.edu/` HTML; parse heat index, flag name (e.g. Black Flag), last-updated text, and flag image URL. Included on weather alert embeds and `/weather show` with work/rest safety rules (does not trigger alerts by itself)
- Flag safety rules (work/rest minutes): No Flag 83–86.9 (E unlimited / M unlimited / H 40/20); Green 87–89.9 (E unlimited / M 50/10 / H 30/30); Yellow 90–92.9 (E unlimited / M 40/20 / H 20/40); Red 93–94.9 (E unlimited / M 30/30 / H 10/50); Black 95+ (E 50/20 / M 20/40 / H 0/0)
- `/weather show` map: animated OSM + RainViewer radar GIF (~2 hours at 5-minute steps, CT timestamps on each frame), RainViewer free-tier max zoom 7 (higher zooms are watermarked), cropped to `WEATHER_MAP_RANGE_MILES` (30) around campus (Pillow); no API key. Free RainViewer provides past frames (nowcast included when present); mid-frames are blended when native spacing is 10 minutes

### Multi-guild model

- UOD is **global** (one API source). `last_known_uod` in `data/global.json` is `{ "src": "<image url>", "title": "<name>", "retrieved_at": "<ISO-8601 UTC>" }` (legacy string URL still accepted when reading; `retrieved_at` optional on old entries).
- Corps calendar months are **global**. `data/calendar.json` holds `months` mapping `"YYYY-MM"` → `{ "retrieved_at": "<ISO-8601 UTC>", "events": [ { "id", "title", "url", "all_day", "start_date", "end_date" }, ... ] }` with a 4-day TTL (`CALENDAR_CACHE_DAYS`). Legacy `calendar_months` inside `global.json` is migrated into this file on first access.
- Weather threat is **global** (one campus). `last_weather_threat` in `data/global.json` is `{ "active": bool, "kinds": ["rain"|"thunder"], "summary": str, "retrieved_at": "<ISO-8601 UTC>", "notified_guild_ids": [guild_id, ...] }`. `notified_guild_ids` tracks which guilds already got an automatic alert for the current threat episode (cleared on clear or new onset).
- Legacy `data/config.json` (all guilds in one file) is migrated on first access into `global.json` + `guilds/<id>.json`, then renamed to `config.json.bak`.
- Alert **channels are per guild** (`data/guilds/<guild_id>.json`):
  - `channel_id`: default auto-message channel
  - `uod_channel_id`: optional UOD override (`null` → use `channel_id`)
  - `weather_channel_id`: optional weather override (`null` → use `channel_id`)
  - Resolved UOD channel = override or default; resolved weather channel = override or default
- `bot_admin_ids`: list of Discord user IDs who may configure the bot without Manage Server (default `[]`). Only Manage Server may edit this list in `/setup`
- Per-guild schedule fields (defaults applied when missing):
  - `daily_days`: list of weekdays `0=Mon … 6=Sun` allowed for auto posts (default `[0,1,2,3,4]` Mon–Fri)
  - `auto_schedules`: list of `{ "weekday", "hour", "minute" }` in **America/Chicago** (Central Time)
  - `last_auto_fire`: last fired CT minute key (`YYYY-MM-DDTHH:MM`) to avoid duplicate posts
  - `sleeptime_periods`: list of quiet windows `{ "start_hour", "start_minute", "end_hour", "end_minute", "days" }` in Central Time (default `[]`). Window is `[start, end)`; overnight when start ≥ end. `days` defaults to all weekdays when missing/empty. Skips **all automatic** posts for that guild: scheduled auto UOD, UOD change broadcasts, and weather threat alerts. Does **not** block user-called messages (`/uod show`, `/uod announce`, `/weather show`, `/calendar`, `/uod_forced`, etc.).
- Per-guild alert toggles (defaults applied when missing):
  - `uod_change_enabled`: bool (default `true`; `/uod change` or `/setup` UOD step)
  - `weather_enabled`: bool (default `false`; must `/weather change` or `/setup` Weather step)
- On UOD image URL change, post the same embed to **every** guild with `uod_change_enabled` and a resolvable UOD channel (`broadcast_uod` with `respect_sleeptime=True`); guilds in sleeptime are skipped.
- On weather threat **onset** (clear → active), fan-out to weather-enabled guilds (`broadcast_weather` with `respect_sleeptime=True`). Guilds in sleeptime are skipped and can be catch-up notified on later polls while the threat stays active. No re-alert for guilds already in `notified_guild_ids`; clear then re-onset can alert again.
- Removing the bot from a guild deletes that guild’s config and guild calendar overlay (`on_guild_remove`).

### Slash commands

| Command | Who | Behavior |
|---------|-----|----------|
| `/setup` | Manage Server or Bot Admin | Ephemeral step-by-step wizard: **Bot Admins** (Manage Server only to edit) → **Channel** (default auto channel; required before Next) → **UOD** (optional override + change-alert toggle) → **Weather** (optional override + weather-alert toggle) → **Sleeptime** (quiet hours; optional) |
| `/uod channel channel:` | Manage Server or Bot Admin | Sets default channel if unset, otherwise sets UOD override |
| `/uod change enabled:` | Manage Server or Bot Admin | Turn UOD change alerts on (`true`) or off (`false`). Enabling needs a resolvable UOD channel. Does not affect scheduled auto posts or manual commands |
| `/uod daily` | Manage Server or Bot Admin | Ephemeral panel with 7 day toggle buttons (default Mon–Fri on). Selected days may receive scheduled auto UOD posts |
| `/uod auto` | Manage Server or Bot Admin | Ephemeral panel to add/remove day+time schedules (Central Time); lists existing schedules. Adding a schedule also enables that day in `daily_days` |
| `/sleeptime` | Manage Server or Bot Admin | Ephemeral panel to add/remove quiet-hour windows (Central Time, hour precision, optional weekdays; overnight allowed). During sleeptime, **automatic** UOD (scheduled + change) and weather alerts are skipped; user-called commands are not |
| `/help` | Anyone | Ephemeral tabbed command list (General / UOD / Weather / Admin / Debug buttons) |
| `/ping` | Anyone | Ephemeral latency check (WebSocket + round-trip) |
| `/calendar` | Anyone | Ephemeral Corps events calendar. Month overview with buttons for event days only; click a day for details; Previous/Next month; Close. Serves cached month data from `calendar.json` when younger than 4 days; otherwise live-fetches Tribe and updates cache. Central Time months; browseable Jan 2025–Dec 2028 |
| `/calendar_forced` | Manage Server or Bot Admin | Marks all cached calendar months stale (`retrieved_at` far in the past). Does not fetch immediately; the next `/calendar` (or month navigation) for those months re-fetches from Tribe and updates `calendar.json` |
| `/calendar_admin` | Manage Server or Bot Admin | Ephemeral panel to add / edit / remove events for **this server only** (month navigator; select event; Add/Edit modals; Remove hides Corps events or deletes custom ones). Stored in `data/guild_calendars/<guild_id>.json` |
| `/uod show` | Anyone | Shows the **stored** UOD embed privately to the requester (ephemeral). Does **not** hit WordPress |
| `/uod announce` | Anyone | Posts the **stored** UOD embed to the current channel. Does **not** hit WordPress |
| `/uod_forced` | Manage Server or Bot Admin | Fetches live WP data, updates stored `{src, title, retrieved_at}`. If image URL changed, fan-out alerts to guilds with change alerts enabled; always replies with the result |
| `/weather change enabled:` | Manage Server or Bot Admin | Turn weather alerts on (`true`) or off (`false`). Enabling needs a resolvable default or weather channel |
| `/weather channel channel:` | Manage Server or Bot Admin | Set weather channel override (same permission checks as UOD) |
| `/weather show` | Anyone | Ephemeral: live NWS 2-hour outlook (rain/thunder + temp high/low), Corps flag + safety rules, and a campus-centered rain/storm radar **GIF** (~2 hours, 5-minute steps, CT timestamps) cropped to **30 miles** (OSM + RainViewer) |

On `on_guild_join`, bot tries to post a short “run `/setup`” tip in the system channel (or first writable text channel).

Commands are synced **per guild only** on `on_ready` / `on_guild_join` via `tree.copy_global_to(guild=…)` then `tree.sync(guild=…)`. Global commands are cleared on startup so Discord does not show each command twice.

### Poll loop

- `discord.ext.tasks` every `CHECK_INTERVAL_MINUTES` (default 30)
- First successful fetch only seeds `last_known_uod` (no messages)
- Later: if `src` differs from stored URL → update storage → fan-out embeds (`respect_sleeptime=True`; sleeptime guilds skipped)
- Every successful fetch refreshes `retrieved_at` (and title) even when `src` is unchanged
- Compare on **image URL**, not title alone
- `/uod show` and `/uod announce` must read storage only; `/uod_forced` is the manual live refresh path

### Scheduled auto posts

- Loop every `AUTO_CHECK_SECONDS` (default 30) using **Central Time** (`America/Chicago`; requires `tzdata` on Windows)
- A guild fires when current CT weekday+time matches an `auto_schedules` entry **and** that weekday is in `daily_days` **and** the guild is not inside a `sleeptime_periods` window
- Matching schedules that fall in sleeptime are skipped and still consume `last_auto_fire` for that minute (no mid-minute retry)
- Before posting: live-fetch WP UOD → update `last_known_uod` → post embed to that guild’s alert channel only
- Dedup with per-guild `last_auto_fire` minute key

### Weather poll loop

- Loop every `WEATHER_CHECK_MINUTES` (default 10)
- Live-fetch NWS hourly → evaluate next-2-hour window → update `last_weather_threat`
- Rising-edge + sleeptime catch-up: broadcast with `respect_sleeptime=True` on onset and while active so guilds leaving quiet hours still get one alert; skip guilds already in `notified_guild_ids`
- While threat remains active, refresh stored summary; do not re-post to already-notified guilds

### Embed contract (UOD)

- Title: `🪖 Uniform of the Day Update`
- Description: `Current UOD: **{title}**`
- Image: direct media URL from WP
- Color: Aggie maroon `0x500000`
- Footer + timestamp: `Retrieved` with Discord embed timestamp set to stored `retrieved_at` (shown in the viewer’s local time)

### Embed contract (weather)

- Title: `Weather Alert — Texas A&M Campus`
- Description: threat kinds + NWS short summary + ~2-hour campus window + predicted temp high/low + current Corps heat-index flag and work/rest safety rules (when available)
- Color: Aggie maroon `0x500000`
- Footer + timestamp: `Retrieved` from fetch time (notes RainViewer / Corps WX as applicable)

### Embed contract (calendar)

- Month title: `Corps Calendar — {Month} {Year}`
- Description: text mini-calendar (code block) + bullet list of event days/titles (one line per event)
- Day title: `Events on {Mon DD, YYYY}` with linked event titles and all-day / time labels
- Color: Aggie maroon `0x500000`
- Footer + timestamp: `Retrieved` from cached/fetched `retrieved_at`
- Interactive: event-day buttons (max 20) + Previous / Next / Back / Close; ephemeral; owner-gated

## Environment

```env
DISCORD_TOKEN=...
```

There is **no** `CHANNEL_ID` env var. Channels are chosen with `/setup` per server (default channel; optional UOD/weather overrides). No weather API key is required.

## Local run

```powershell
cd <repo>
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
# put token in .env
python bot.py
```

## Rules for agents

1. **Never read `.env`**: do not open, read, cat, print, diff, or otherwise inspect `.env` (or any file that may contain `DISCORD_TOKEN`). Use `.env.example` for the expected keys only. If the user must change secrets, tell them what to edit — never load the real values into context.
2. **Keep multi-guild**: never hardcode a single channel ID; always go through `storage`.
3. **Do not commit secrets**: `.env`, tokens, or real `data/global.json` / `data/guilds/*.json` contents.
4. **Do not add login/SSO scraping** for cadets.tamu.edu; stick to the public WP JSON endpoints (UOD page + Tribe events).
5. **Preserve User-Agent** on HTTP fetches to that host (UOD page + Tribe events), to `api.weather.gov`, and to `corpswx.dsaapps.tamu.edu`.
6. **Permission model**: `/setup`, `/uod channel`, `/uod change`, `/uod daily`, `/uod auto`, `/sleeptime`, `/uod_forced`, `/calendar_forced`, `/calendar_admin`, `/weather change`, and `/weather channel` require **Manage Server or Bot Admin**; only Manage Server may edit the Bot Admins list in `/setup`. `/calendar`, `/help`, `/ping`, `/uod show`, `/uod announce`, and `/weather show` are usable by anyone. Bot needs Send Messages + Embed Links in the chosen channel.
7. Prefer small, focused changes. Match existing logging style (`cadethelper` logger).
8. If adding features (e.g. role pings), keep them guild-aware and document them here.
9. Scheduled auto posts use **Central Time** (`America/Chicago`). Keep `tzdata` in requirements for Windows.

## Likely extension points

- New Corps features → add a cog under `cogs/` (keep slash commands guild-aware)
- Optional guild-scoped “announce on setup” test post
- Hosted deployment (systemd / Docker) — still one process, many guilds
- Weather role pings or weekday filters (guild-aware)

## Out of scope / avoid

- Per-guild different UOD sources (there is only one Corps UOD)
- Per-guild different weather locations (campus point is fixed)
- Storing Discord tokens in `data/global.json` or guild JSON files
- Scraping HTML from authenticated Corps intranet pages
- Paid weather APIs / API keys for the campus alert path
