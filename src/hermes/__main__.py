from __future__ import annotations

import logging
import os
import sys

from hermes.config import Settings
from hermes.sync.engine import SyncEngine


def main() -> None:
    logging.basicConfig(
        level=getattr(logging, os.environ.get("LOG_LEVEL", "DEBUG").upper(), logging.DEBUG),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)

    try:
        settings = Settings.from_env()
    except KeyError as exc:
        logging.error("Missing required environment variable: %s", exc)
        sys.exit(1)

    engine = SyncEngine(settings)
    engine.run()


if __name__ == "__main__":
    main()
