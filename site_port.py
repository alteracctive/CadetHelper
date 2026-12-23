"""Listen port, Discord app ID, and invite URL for the CadetHelper public site.

Change ``SITE_PORT`` here only — keep ``Dockerfile`` and ``docker-compose.yml``
port mappings in sync.
"""

SITE_PORT = 8011
DISCORD_CLIENT_ID = "1528800766901616812"
DISCORD_PERMISSIONS = "4504014092160064"
DISCORD_INVITE_URL = (
    "https://discord.com/oauth2/authorize"
    f"?client_id={DISCORD_CLIENT_ID}"
    f"&permissions={DISCORD_PERMISSIONS}"
    "&integration_type=0"
    "&scope=bot"
)
