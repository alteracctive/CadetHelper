FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Bot + admin dashboard share this image; pick entrypoint via CMD / compose.
COPY . .

# Runtime JSON (guilds, subscribers, caches). Mount a host volume over this.
VOLUME ["/app/data"]

# Admin dashboard listen port (must match admin_port.ADMIN_PORT).
EXPOSE 8765

# Default: Discord bot. For the dashboard: python admin_web.py
CMD ["python", "bot.py"]
