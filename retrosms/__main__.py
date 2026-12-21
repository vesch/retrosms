"""Entry point: configuration, the modem thread, and a production server."""

from __future__ import annotations

import logging
import os
import sys

from waitress import serve

from .api import create_app
from .config import Config, ConfigError
from .limits import Limiter
from .modem import ModemWorker

log = logging.getLogger("retrosms")


def main() -> int:
    logging.basicConfig(
        level=os.getenv("RETROSMS_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    try:
        config = Config.load()
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2

    worker = ModemWorker(config)
    worker.start()
    log.info(
        "serving on %s:%d for %d client(s), %d group(s)",
        config.listen_host,
        config.listen_port,
        len(config.clients),
        len(config.groups),
    )

    app = create_app(config, worker, Limiter(config))
    try:
        serve(app, host=config.listen_host, port=config.listen_port, threads=8)
    finally:
        worker.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
