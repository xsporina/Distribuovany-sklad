"""Obmedzenie prístupu podľa siete.

Každý router má vo svojom riadku APIRouter(dependencies=[only_from(...)]) uvedené, z ktorých sietí
sa naň dá pristupovať. 127.0.0.1 je povolený vždy (healthcheck a stavový panel), inak chyba 403.

"""

from ipaddress import ip_address

from fastapi import Depends, HTTPException, Request


def only_from(*networks):
    def check(request: Request):
        host = request.client.host if request.client else ""
        try:
            client = ip_address(host)
        except ValueError:
            client = None
        if client is None or not (client.is_loopback or any(client in net for net in networks)):
            raise HTTPException(status_code=403, detail=f"Prístup z adresy {host or 'neznámej'} je zamietnutý.")

    return Depends(check)
