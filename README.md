# CadetHelper

Multi-server Discord bot for Texas A&M Corps of Cadets. It watches the public Uniform of the Day (UOD) page and posts updates to each configured server. Optional campus weather alerts (rain/thunder) use the National Weather Service API, plus Corps heat-index flag info when available.

## Features

- Detects UOD image changes and broadcasts a maroon embed to configured guilds
- Step-by-step `/setup` wizard: Bot Admins → Channel → UOD → Weather → Sleeptime
- Per-guild bot admins who can configure settings without Manage Server
- Scheduled auto posts in Central Time (`/uod daily`, `/uod auto`, `/weather daily`, `/weather auto`)
- Opt-in weather alerts for main campus (`/weather enable`)
- `/weather show` for a live outlook, flag status, and animated radar loop
- Personal DM subscriptions (`/uod subscribe`, `/weather subscribe`, `/bus subscribe`) shared across servers
- UOD DMs only when the uniform differs from the first UOD after 7:00 AM CT

## Requirements

- Python 3.10+
- A Discord bot token with permission to send messages and embeds in the alert channel

## Setup

```powershell
cd <repo>
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
```

Edit `.env` and set `DISCORD_TOKEN` to your bot token. Then run:

```powershell
python bot.py
```

Invite the bot to a server, then run `/setup` (Manage Server or Bot Admin) to set the default channel and optional UOD/weather overrides. Weather alerts are off until you enable them.

## Commands

| Command | Permission | Description |
|---------|------------|-------------|
| `/setup` | Manage Server or Bot Admin | Step-by-step setup (Bot Admins → Channel → UOD → Weather → Sleeptime) |
| `/sleeptime` | Manage Server or Bot Admin | Quiet hours that skip automatic UOD and weather alerts |
| `/uod channel` | Manage Server or Bot Admin | Set default channel or UOD override |
| `/uod enable` | Manage Server or Bot Admin | Turn UOD change alerts on or off |
| `/uod daily` | Manage Server or Bot Admin | Choose which weekdays allow UOD change alerts |
| `/uod auto` | Manage Server or Bot Admin | Add/remove Central Time auto-post schedules |
| `/uod_forced` | Manage Server or Bot Admin | Fetch live UOD and update storage (broadcasts if changed; optional `channel` overrides this server's post) |
| `/weather enable` | Manage Server or Bot Admin | Turn weather alerts on or off |
| `/weather channel` | Manage Server or Bot Admin | Override the weather channel |
| `/weather daily` | Manage Server or Bot Admin | Choose which weekdays allow weather change alerts |
| `/weather auto` | Manage Server or Bot Admin | Add/remove Central Time auto weather schedules |
| `/weather_alert` | Manage Server or Bot Admin | Post a weather alert to this server (like auto; optional `channel`) |
| `/uod show` | Anyone | Ephemeral view of the stored UOD |
| `/uod announce` | Anyone | Post the stored UOD to the current channel |
| `/uod subscribe` | Anyone | Opt in/out of UOD change DMs (global; `enabled` required) |
| `/weather show` | Anyone | Live campus outlook, flag, and radar GIF loop |
| `/weather subscribe` | Anyone | Opt in/out of weather alert DMs (global; `enabled` required) |
| `/bus eta` | Anyone | Wizard: route → stop; next 3 ETAs plus live route map with bus positions |
| `/bus map` | Anyone | Wizard: route → live bus positions on the route map |
| `/bus subscribe` | Anyone | Wizard: route → stop/direction → weekdays + CT time; DM next 3 ETAs |
| `/bus unsubscribe` | Anyone | Remove one of your Aggie Spirit bus DM subscriptions |
| `/bus_forced` | Manage Server or Bot Admin | Clear cached route maps and live-fetch the Aggie Spirit route list |
| `/calendar` | Anyone | Ephemeral Corps events calendar (month / day); optional `keywords` filter |
| `/calendar_forced` | Manage Server or Bot Admin | Mark cached calendar months stale for refresh |
| `/calendar_admin` | Manage Server or Bot Admin | Per-server calendar add / edit / remove |
| `/help` | Anyone | Tabbed command list (General / UOD / Weather / Bus / Calendar / Admin / Debug) |
| `/ping` | Anyone | Latency check |
| `/link` | Anyone | Corps website and apps links |
| `/uptime` | Anyone | How long the bot has been online |

`/uod show` and `/uod announce` use stored data only. Use `/uod_forced` for a live refresh. Only **Manage Server** can edit the Bot Admins list in `/setup`.

## Notes

- Channels are per server; there is no `CHANNEL_ID` environment variable
- Default channel applies to all auto messages; UOD and weather may override it
- UOD and weather sources are global (one Corps UOD, one campus point)
- Runtime state: `data/global.json` (UOD + weather), `data/calendar.json` (Corps events cache), `data/subscribers.json` (UOD/weather DM opt-ins), `data/bus_subscriptions.json` (Aggie Spirit DM schedules), `data/bus_maps/` (weekly route-map PNGs), `data/guild_calendars/<guild_id>.json` (per-server calendar overlays), and `data/guilds/<guild_id>.json` per server (gitignored)
- Do not commit `.env` or real tokens
