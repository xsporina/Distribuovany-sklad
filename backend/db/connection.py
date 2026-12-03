import os
from typing import Any

import psycopg
from psycopg import Cursor


def get_connection():
    return psycopg.connect(
        host=os.environ["DB_HOST"],
        port=os.environ["DB_PORT"],
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        connect_timeout=3,
    )


def fetch_one(cursor: Cursor[Any]) -> dict[str, Any]:
    """Jeden riadok výsledku; chyba, ak dotaz nevrátil nič."""
    row = cursor.fetchone()
    if row is None:
        raise RuntimeError("Databáza nevrátila očakávaný záznam.")
    return row
