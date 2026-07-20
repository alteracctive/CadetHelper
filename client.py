"""Discord bot client instance (shared across modules)."""

from __future__ import annotations

import discord
from discord.ext import commands

intents = discord.Intents.default()
bot = commands.Bot(command_prefix="!", intents=intents)
