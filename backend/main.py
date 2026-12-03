"""Aplikácia uzla: pri štarte vytvorí tabuľky a pripojí všetky endpointy."""

from pathlib import Path
from typing import LiteralString, cast

from fastapi import FastAPI

from backend.api import materials, status, sync
from backend.api.access import restrict_by_network
from backend.db.connection import get_connection

SCHEMA_FILE = Path(__file__).parent / "db" / "schema.sql"

with open(SCHEMA_FILE, encoding="utf-8-sig") as sql_file:
    with get_connection() as connection:
        connection.execute(cast(LiteralString, sql_file.read()))

app = FastAPI(title="Distribuovaný sklad")
app.middleware("http")(restrict_by_network)

app.include_router(status.router)
app.include_router(materials.router)
app.include_router(sync.router)
