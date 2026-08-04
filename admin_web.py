"""Run the CadetHelper local admin dashboard.

Requires ``ADMIN_PASSWORD`` in ``.env``. Port comes from ``admin_port.py``.
Bind address defaults to ``127.0.0.1``; set ``ADMIN_BIND=0.0.0.0`` in Docker
so published ports can reach the UI.
"""

from __future__ import annotations

import os

from dotenv import load_dotenv

load_dotenv()

from admin_app import create_app
from admin_port import ADMIN_PORT


def main() -> None:
    host = (os.getenv("ADMIN_BIND") or "127.0.0.1").strip() or "127.0.0.1"
    app = create_app()
    print(f"CadetHelper admin dashboard → http://{host}:{ADMIN_PORT}")
    app.run(host=host, port=ADMIN_PORT, debug=False, threaded=True)


if __name__ == "__main__":
    main()
