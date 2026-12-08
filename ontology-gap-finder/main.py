"""Entry point: `python main.py` launches the Gradio UI.

Locally it listens on 127.0.0.1:7860. On Azure App Service (or anywhere HOST /
PORT are set, see startup.sh) it listens on HOST:PORT, e.g. 0.0.0.0:8000.
"""

import logging
import os

from app.config import get_settings
from app.ui import build_app


def _host() -> str:
    if os.getenv("HOST"):
        return os.environ["HOST"]
    # WEBSITE_SITE_NAME is set by Azure App Service.
    return "0.0.0.0" if os.getenv("WEBSITE_SITE_NAME") else "127.0.0.1"


def _port() -> int:
    return int(os.getenv("PORT") or os.getenv("WEBSITES_PORT") or 7860)


if __name__ == "__main__":
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    build_app().queue(default_concurrency_limit=settings.ui_concurrency_limit).launch(
        server_name=_host(),
        server_port=_port(),
        show_api=False,
    )
