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
| `weather.py` | NWS hourly fetch + rain/thunder threat detection + Corps flag status + radar map + embeds |
| `posting.py` | Channel resolve/permissions, send + broadcast (UOD + weather) |
| `views.py` | Ephemeral UI panels (`/setup` UOD+weather channels, `/uod daily`, `/uod auto`) |
| `cogs/admin.py` | `/setup` |
| `cogs/uod_cmds.py` | `/help`, `/uod` group (`show`, `announce`, `channel`, `daily`, `auto`), `/uod_forced` |
| `cogs/weather_cmds.py` | `/weather` group (`enable`, `channel`, `show`) |
| `cogs/utility.py` | `/ping` |
| `cogs/lifecycle.py` | `on_ready` / guild join-remove, command sync |
| `cogs/polling.py` | UOD change poll + Central Time auto-post + weather threat loops |
| `cogs/errors.py` | Shared Manage Server error replies |
| `storage.py` | JSON persistence for per-guild channel config + last known UOD + weather state |
| `data/config.json` | Runtime state (gitignored). Created automatically |
| `.env` | `DISCORD_TOKEN` only (gitignored) |
| `requirements.txt` | Python deps |

### Data source (UOD)

- Endpoint: `https://cadets.tamu.edu/wp-json/wp/v2/pages/389`
- Read `content.rendered` HTML
- Find `<img class="wp-image-410" ...>`
- Use `src` (image URL) and `title` (uniform name; fall back to `alt`)
- Always send a browser-like `User-Agent` + `Accept: application/json`; bare aiohttp clients get **403** HTML

### Data source (weather)

- NWS API (no API key): resolve `https://api.weather.gov/points/{TAMU_LAT},{TAMU_LON}` then fetch `forecastHourly`
- Fixed campus point: ~`30.6187, -96.3365` (MSC / Academic core)
- Threat window: hourly periods overlapping **now … now+`WEATHER_LOOKAHEAD_MINUTES`** (default **120** / 2 hours)
- Threat if forecast text matches rain/thunder keywords **or** PoP ≥ `WEATHER_POP_THRESHOLD` (50)
- Same window: report predicted **temp high/low** (°F) from NWS hourly periods
- Same `HTTP_HEADERS` User-Agent required by NWS
- Corps heat-index flag (best-effort): fetch `https://corpswx.dsaapps.tamu.edu/` HTML; parse heat index, flag name (e.g. Black Flag), last-updated text, and flag image URL. Included on weather alert embeds and `/weather show` with work/rest safety rules (does not trigger alerts by itself)
- Flag safety rules (work/rest minutes): No Flag 83–86.9 (E unlimited / M unlimited / H 40/20); Green 87–89.9 (E unlimited / M 50/10 / H 30/30); Yellow 90–92.9 (E unlimited / M 40/20 / H 20/40); Red 93–94.9 (E unlimited / M 30/30 / H 10/50); Black 95+ (E 50/20 / M 20/40 / H 0/0)
- `/weather show` map: detailed OSM basemap + RainViewer radar at free-tier max zoom 7 (higher zooms are watermarked), cropped to `WEATHER_MAP_RANGE_MILES` (30) around campus (Pillow); no API key

### Multi-guild model

- UOD is **global** (one API source). `last_known_uod` in `data/config.json` is `{ "src": "<image url>", "title": "<name>", "retrieved_at": "<ISO-8601 UTC>" }` (legacy string URL still accepted when reading; `retrieved_at` optional on old entries).
- Weather threat is **global** (one campus). `last_weather_threat` is `{ "active": bool, "kinds": ["rain"|"thunder"], "summary": str, "retrieved_at": "<ISO-8601 UTC>" }`.
- Alert **channels are per guild**. Map: `guilds[guild_id].channel_id`.
- Per-guild schedule fields (defaults applied when missing):
  - `daily_days`: list of weekdays `0=Mon … 6=Sun` allowed for auto posts (default `[0,1,2,3,4]` Mon–Fri)
  - `auto_schedules`: list of `{ "weekday", "hour", "minute" }` in **America/Chicago** (Central Time)
  - `last_auto_fire`: last fired CT minute key (`YYYY-MM-DDTHH:MM`) to avoid duplicate posts
- Per-guild weather fields (defaults applied when missing):
  - `weather_enabled`: bool (default `false`; must `/weather enable`)
  - `weather_channel_id`: optional override; when null, weather uses `channel_id` (UOD channel)
- On UOD image URL change, post the same embed to **every** configured guild channel (`broadcast_uod`).
- On weather threat **onset** (clear → active), fan-out to weather-enabled guilds (`broadcast_weather`). No re-alert while the threat stays active; clear then re-onset can alert again.
- Removing the bot from a guild deletes that guild’s config (`on_guild_remove`).

### Slash commands

| Command | Who | Behavior |
|---------|-----|----------|
| `/setup` | Manage Server | Ephemeral setup panel: pick UOD alert channel and optional weather channel; button to use UOD channel for weather |
| `/uod channel channel:` | Manage Server | Sets the UOD alert channel via a slash channel parameter (same validation as `/setup`) |
| `/uod daily` | Manage Server | Ephemeral panel with 7 day toggle buttons (default Mon–Fri on). Selected days may receive scheduled auto UOD posts |
| `/uod auto` | Manage Server | Ephemeral panel to add/remove day+time schedules (Central Time); lists existing schedules. Adding a schedule also enables that day in `daily_days` |
| `/help` | Anyone | Ephemeral command list |
| `/ping` | Anyone | Ephemeral latency check (WebSocket + round-trip) |
| `/uod show` | Anyone | Shows the **stored** UOD embed privately to the requester (ephemeral). Does **not** hit WordPress |
| `/uod announce` | Anyone | Posts the **stored** UOD embed to the current channel. Does **not** hit WordPress |
| `/uod_forced` | Manage Server | Fetches live WP data, updates stored `{src, title, retrieved_at}`. If image URL changed, fan-out alerts to all configured guilds; always replies with the result |
| `/weather enable enabled:` | Manage Server | Turn weather alerts on (`true`) or off (`false`). Enabling needs a resolvable UOD or weather channel |
| `/weather channel channel:` | Manage Server | Set weather channel override (same permission checks as UOD) |
| `/weather show` | Anyone | Ephemeral: live NWS 2-hour outlook (rain/thunder + temp high/low), Corps flag + safety rules, and a campus-centered rain/storm radar map cropped to **30 miles** (OSM + RainViewer) |

On `on_guild_join`, bot tries to post a short “run `/setup`” tip in the system channel (or first writable text channel).

Commands are synced **per guild only** on `on_ready` / `on_guild_join` via `tree.copy_global_to(guild=…)` then `tree.sync(guild=…)`. Global commands are cleared on startup so Discord does not show each command twice.

### Poll loop

- `discord.ext.tasks` every `CHECK_INTERVAL_MINUTES` (default 30)
- First successful fetch only seeds `last_known_uod` (no messages)
- Later: if `src` differs from stored URL → update storage → fan-out embeds
- Every successful fetch refreshes `retrieved_at` (and title) even when `src` is unchanged
- Compare on **image URL**, not title alone
- `/uod show` and `/uod announce` must read storage only; `/uod_forced` is the manual live refresh path

### Scheduled auto posts

- Loop every `AUTO_CHECK_SECONDS` (default 30) using **Central Time** (`America/Chicago`; requires `tzdata` on Windows)
- A guild fires when current CT weekday+time matches an `auto_schedules` entry **and** that weekday is in `daily_days`
- Before posting: live-fetch WP UOD → update `last_known_uod` → post embed to that guild’s alert channel only
- Dedup with per-guild `last_auto_fire` minute key

### Weather poll loop

- Loop every `WEATHER_CHECK_MINUTES` (default 10)
- Live-fetch NWS hourly → evaluate next-2-hour window → update `last_weather_threat`
- Rising-edge only: broadcast when `active` goes from false → true
- While threat remains active, refresh stored summary but do not re-post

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

## Environment

```env
DISCORD_TOKEN=...
```

There is **no** `CHANNEL_ID` env var. Channels are chosen with `/setup` per server. Weather uses that channel unless overridden with `/weather channel`. No weather API key is required.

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
3. **Do not commit secrets**: `.env`, tokens, or real `data/config.json` contents.
4. **Do not add login/SSO scraping** for cadets.tamu.edu; stick to the public WP JSON endpoint.
5. **Preserve User-Agent** on HTTP fetches to that host, to `api.weather.gov`, and to `corpswx.dsaapps.tamu.edu`.
6. **Permission model**: `/setup`, `/uod channel`, `/uod daily`, `/uod auto`, `/uod_forced`, `/weather enable`, and `/weather channel` require Manage Server; bot needs Send Messages + Embed Links in the chosen channel.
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
- Storing Discord tokens in `data/config.json`
- Scraping HTML from authenticated Corps intranet pages
- Paid weather APIs / API keys for the campus alert path
