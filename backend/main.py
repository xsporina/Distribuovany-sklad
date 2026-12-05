"""Aplikácia uzla: pri štarte vytvorí tabuľky a pripojí všetky endpointy.

Nový uzol (nová databáza) neprijme žiadnu zmenu dát – od používateľa ani
od ostatných uzlov –, kým ho worker po zapnutí synchronizácie nenaplní dátami
od ostatných uzlov (backend/node_sync/worker.py). Inak by mohli vzniknúť dva
materiály s rovnakým ID. Ostatné uzly odmietnuté zmeny zopakujú neskôr.

Zmeny od iného uzla prijme iba pri rovnakej verzii programu (X-Verzia-Programu).
"""

from pathlib import Path
from typing import LiteralString, cast

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from backend.api import materials, status, sync
from backend.api.access import restrict_by_network
from backend.config import APP_VERSION, NODE_ID, VERSION_HEADER
from backend.db.connection import get_connection

SCHEMA_FILE = Path(__file__).parent / "db" / "schema.sql"


def is_filled() -> bool:
    with get_connection() as connection:
        row = connection.execute("SELECT naplneny FROM stav_uzla WHERE id = 1").fetchone()
    return bool(row and row[0])


async def block_until_filled(request, call_next):
    """Kým nie je uzol naplnený, odmietne všetky zmeny dát
    (čítanie a prepínač synchronizácie povolí)."""
    if (
        request.method != "GET"
        and request.url.path != "/sync/stav"
        and not await run_in_threadpool(is_filled)
    ):
        return JSONResponse(
            status_code=503,
            content={
                "detail": (
                    f"Uzol {NODE_ID} ešte nie je naplnený dátami od ostatných uzlov. "
                    "Naplní sa po zapnutí synchronizácie, potom budú zmeny možné."
                )
            },
        )
    return await call_next(request)


async def check_program_version(request, call_next):
    """Zmeny od iného uzla prijme iba pri rovnakej verzii programu – inak by
    uzly s rôznym kódom mohli rovnaké dáta spracovať rôzne. Odmietnutá zmena
    ostane v outboxe odosielateľa a prejde, keď budú uzly na rovnakej verzii."""
    version = request.headers.get(VERSION_HEADER)
    if request.url.path == "/sync/materials" and version != APP_VERSION:
        response = JSONResponse(
            status_code=409,
            content={
                "detail": (
                    f"Uzol {NODE_ID} beží na inej verzii programu ({APP_VERSION}) "
                    f"ako odosielateľ ({version or 'neznáma'})."
                )
            },
        )
    else:
        response = await call_next(request)
    response.headers[VERSION_HEADER] = APP_VERSION
    return response


with open(SCHEMA_FILE, encoding="utf-8-sig") as sql_file:
    with get_connection() as connection:
        connection.execute(cast(LiteralString, sql_file.read()))

app = FastAPI(title="Distribuovaný sklad")
# Posledný pridaný middleware beží ako prvý:
# kontrola siete, potom naplnenie uzla, potom verzia programu.
app.middleware("http")(check_program_version)
app.middleware("http")(block_until_filled)
app.middleware("http")(restrict_by_network)

app.include_router(status.router)
app.include_router(materials.router)
app.include_router(sync.router)
