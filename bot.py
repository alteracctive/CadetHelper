"""CadetHelper — multi-server Discord bot for Corps Uniform of the Day alerts."""

from __future__ import annotations

from client import bot
from config import TOKEN, configure_bot_file_logging, log

configure_bot_file_logging()

EXTENSIONS = (
    "cogs.polling",
    "cogs.admin",
    "cogs.uod_cmds",
    "cogs.weather_cmds",
    "cogs.bus_cmds",
    "cogs.calendar_cmds",
    "cogs.subscriptions",
    "cogs.utility",
    "cogs.lifecycle",
)


@bot.event
async def setup_hook() -> None:
    for ext in EXTENSIONS:
        await bot.load_extension(ext)
        log.info("Loaded extension %s", ext)


def main() -> None:
    if not TOKEN:
        raise SystemExit("Missing DISCORD_TOKEN in .env")
    bot.run(TOKEN)


if __name__ == "__main__":
    main()
