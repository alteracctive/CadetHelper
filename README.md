# CadetHelper

Multi-server Discord bot for Texas A&M Corps of Cadets. It watches the public Uniform of the Day (UOD) page and posts updates to each configured server. Optional campus weather alerts (rain/thunder) use the National Weather Service API, plus Corps heat-index flag info when available.

## Features

- Detects UOD image changes and broadcasts a maroon embed to every configured guild
- Per-guild alert channel via `/setup`
- Scheduled auto posts in Central Time (`/uod daily`, `/uod auto`)
- Opt-in weather alerts for main campus (`/weather enable`)
- `/weather show` for a live outlook, flag status, and radar map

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

Invite the bot to a server, then run `/setup` (Manage Server) to pick the UOD channel. Weather alerts are off until you enable them.

## Commands

| Command | Permission | Description |
|---------|------------|-------------|
| `/setup` | Manage Server | Choose UOD and optional weather channels |
| `/uod channel` | Manage Server | Set the UOD alert channel |
| `/uod daily` | Manage Server | Choose which weekdays allow auto posts |
| `/uod auto` | Manage Server | Add/remove Central Time auto-post schedules |
| `/uod_forced` | Manage Server | Fetch live UOD and update storage (broadcasts if changed) |
| `/weather enable` | Manage Server | Turn weather alerts on or off |
| `/weather channel` | Manage Server | Override the weather channel |
| `/uod show` | Anyone | Ephemeral view of the stored UOD |
| `/uod announce` | Anyone | Post the stored UOD to the current channel |
| `/weather show` | Anyone | Live campus outlook, flag, and radar map |
| `/help` | Anyone | Command list |
| `/ping` | Anyone | Latency check |

`/uod show` and `/uod announce` use stored data only. Use `/uod_forced` for a live refresh.

## Notes

- Channels are per server; there is no `CHANNEL_ID` environment variable
- UOD and weather sources are global (one Corps UOD, one campus point)
- Runtime state lives in `data/config.json` (gitignored)
- Do not commit `.env` or real tokens
