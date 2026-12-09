"""Logovanie uzla do jeho vlastnej databázy (tabuľka logy).

Použitie:  log = setup_logging("worker")  a potom  log.info("...").
Každý záznam sa uloží do tabuľky logy a zároveň vypíše na výstup
kontajnera (docker logs).
"""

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
            # Keď databáza nebeží, log sa do nej neuloží – ale nesmie to zhodiť
            # program. Na výstupe kontajnera (docker logs) záznam ostane.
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
