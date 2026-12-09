from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from backend.api import materials, status, sync
from backend.api.access import restrict_by_network
from backend.config import NODE_ID
from backend.db.connection import get_connection

# vytvorí tabuľky, ak ešte neexistujú
schema = (Path(__file__).parent / "db" / "schema.sql").read_text(encoding="utf-8-sig")
with get_connection() as connection:
    connection.execute(schema)  # type: ignore[arg-type]


def is_filled() -> bool:
    with get_connection() as connection:
        return connection.execute("SELECT naplneny FROM stav_uzla").fetchone()[0]


async def block_until_filled(request: Request, call_next):
    """Nový uzol neprijíma zápisy, kým sa nenaplní dátami (aby sa neopakovali ID)."""
    if (
        request.url.path.startswith("/materials")
        and request.method != "GET"
        and not await run_in_threadpool(is_filled)
    ):
        return JSONResponse(
            status_code=503,
            content={"detail": f"Uzol {NODE_ID} sa ešte napĺňa dátami od ostatných uzlov."},
        )
    return await call_next(request)


app = FastAPI(title="Distribuovaný sklad")
app.middleware("http")(block_until_filled)
app.middleware("http")(restrict_by_network)

app.include_router(status.router)
app.include_router(materials.router)
app.include_router(sync.router)
