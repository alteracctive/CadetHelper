FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Bot, admin dashboard, and public landing site share this image; pick entrypoint via CMD / compose.
COPY . .

# Runtime JSON (guilds, subscribers, caches). Mount a host volume over this.
VOLUME ["/app/data"]

# Admin dashboard (admin_port.ADMIN_PORT) and public site (site_port.SITE_PORT).
EXPOSE 8010 8011

# Default: Discord bot. Dashboard: python admin_web.py. Public site: python site_web.py
CMD ["python", "bot.py"]
