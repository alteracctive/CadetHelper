# CadetHelper

Multi-server Discord bot for Texas A&M Corps of Cadets. It watches the public Uniform of the Day (UOD) page and posts updates to each configured server. Optional campus weather alerts (rain/thunder) use the National Weather Service API, plus Corps heat-index flag info when available.

## Features

- Detects UOD image changes and broadcasts a maroon embed to configured guilds
- Step-by-step `/setup` wizard: Bot Admins → Channel → UOD → Weather → Sleeptime
- Per-guild bot admins who can configure settings without Manage Server
- Scheduled auto posts in Central Time (`/uod daily`, `/uod auto`)
- Opt-in weather alerts for main campus (`/weather change`)
- `/weather show` for a live outlook, flag status, and animated radar loop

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
| `/uod change` | Manage Server or Bot Admin | Turn UOD change alerts on or off |
| `/uod daily` | Manage Server or Bot Admin | Choose which weekdays allow auto posts |
| `/uod auto` | Manage Server or Bot Admin | Add/remove Central Time auto-post schedules |
| `/uod_forced` | Manage Server or Bot Admin | Fetch live UOD and update storage (broadcasts if changed) |
| `/weather change` | Manage Server or Bot Admin | Turn weather alerts on or off |
| `/weather channel` | Manage Server or Bot Admin | Override the weather channel |
| `/uod show` | Anyone | Ephemeral view of the stored UOD |
| `/uod announce` | Anyone | Post the stored UOD to the current channel |
| `/weather show` | Anyone | Live campus outlook, flag, and radar GIF loop |
| `/calendar` | Anyone | Ephemeral Corps events calendar (month / day) |
| `/calendar_forced` | Manage Server or Bot Admin | Mark cached calendar months stale for refresh |
| `/calendar_admin` | Manage Server or Bot Admin | Per-server calendar add / edit / remove |
| `/help` | Anyone | Tabbed command list (General / UOD / Weather / Admin / Debug) |
| `/ping` | Anyone | Latency check |

`/uod show` and `/uod announce` use stored data only. Use `/uod_forced` for a live refresh. Only **Manage Server** can edit the Bot Admins list in `/setup`.

## Notes

- Channels are per server; there is no `CHANNEL_ID` environment variable
- Default channel applies to all auto messages; UOD and weather may override it
- UOD and weather sources are global (one Corps UOD, one campus point)
- Runtime state: `data/global.json` (UOD + weather), `data/calendar.json` (Corps events cache), `data/guild_calendars/<guild_id>.json` (per-server calendar overlays), and `data/guilds/<guild_id>.json` per server (gitignored)
- Do not commit `.env` or real tokens
