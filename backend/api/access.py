"""Obmedzenie prístupu podľa siete, z ktorej požiadavka prišla.

Zo synchronizačnej siete uzlov (SYNC_NETWORK) iba:
  POST /sync/materials  – príjem zmien od ostatných uzlov
  GET  /status, GET /db – čítanie pre stavový panel
  PUT  /sync/stav       – prepínač synchronizácie v paneli
Z lokálnej siete budovy (LOCAL_NETWORK) všetko okrem /sync/materials.
Z 127.0.0.1 všetko (healthcheck kontajnera).
Všetko ostatné uzol odmietne s chybou 403.
"""

from ipaddress import ip_address

from fastapi import Request
from fastapi.responses import JSONResponse

from backend.config import LOCAL_NETWORK, SYNC_NETWORK

ALLOWED_FROM_SYNC_NETWORK = {
    ("POST", "/sync/materials"),
    ("GET", "/status"),
    ("GET", "/db"),
    ("PUT", "/sync/stav"),
}


async def restrict_by_network(request: Request, call_next):
    try:
        client = ip_address(request.client.host) if request.client else None
    except ValueError:
        client = None

    if client is None:
        allowed = False
    elif client.is_loopback:
        allowed = True
    elif client in SYNC_NETWORK:
        allowed = (request.method, request.url.path) in ALLOWED_FROM_SYNC_NETWORK
    elif request.url.path == "/sync/materials":
        allowed = False
    else:
        allowed = client in LOCAL_NETWORK

    if not allowed:
        return JSONResponse(
            status_code=403,
            content={"detail": f"Prístup z adresy {client} je zamietnutý."},
        )

    return await call_next(request)
