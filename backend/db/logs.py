"""Logovanie do databázy (tabuľka logy) a na konzolu."""

import logging
from datetime import datetime, timezone

from backend.db.connection import get_connection


class DatabaseHandler(logging.Handler):
    def __init__(self, source: str):
        super().__init__()
        self.source = source

    def emit(self, record: logging.LogRecord) -> None:
        try:
            with get_connection() as connection:
                connection.execute(
                    "INSERT INTO logy (cas, zdroj, uroven, sprava) VALUES (%s, %s, %s, %s)",
                    (datetime.fromtimestamp(record.created, timezone.utc), self.source,
                     record.levelname, record.getMessage()),
                )
        except Exception:
            # keď nebeží databáza, log sa neuloží, ale program nesmie spadnúť
            pass


def setup_logging(source: str) -> logging.Logger:
    log = logging.getLogger("sklad")
    if not log.handlers:
        log.setLevel(logging.INFO)
        console = logging.StreamHandler()
        console.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(console)
        log.addHandler(DatabaseHandler(source))
        log.propagate = False
    return log
