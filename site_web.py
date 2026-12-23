"""Run the CadetHelper public landing page and /invite shortener.

Port comes from ``site_port.py`` (default 8011).
Bind address defaults to ``127.0.0.1``; set ``SITE_BIND=0.0.0.0`` in Docker
so published ports and reverse proxies (e.g. Cloudflare Tunnel) can reach it.
"""

from __future__ import annotations

import os

from dotenv import load_dotenv

load_dotenv()

from site_app import create_app
from site_port import SITE_PORT


def main() -> None:
    host = (os.getenv("SITE_BIND") or "127.0.0.1").strip() or "127.0.0.1"
    app = create_app()
    print(f"CadetHelper public site → http://{host}:{SITE_PORT}")
    app.run(host=host, port=SITE_PORT, debug=False, threaded=True)


if __name__ == "__main__":
    main()
