"""Listen port and invite URL for the CadetHelper public landing site.

Change ``SITE_PORT`` here only — keep ``Dockerfile`` and ``docker-compose.yml``
port mappings in sync.
"""

SITE_PORT = 8011
DISCORD_INVITE_URL = (
    "https://discord.com/oauth2/authorize"
    "?client_id=1528800766901616812"
    "&permissions=4504014092160064"
    "&integration_type=0"
    "&scope=bot"
)
