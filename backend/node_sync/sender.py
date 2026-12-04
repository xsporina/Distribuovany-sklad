"""Odosielanie operácií z outboxu ostatným uzlom.

Každý cieľový uzol sa spracúva samostatne:
  * advisory lock zabráni tomu, aby worker a ručné spustenie
    (/sync/run) posielali na ten istý uzol súčasne,
  * prvá chyba (uzol nedostupný, odmietnutie, timeout) zastaví odosielanie
    na daný uzol, takže chybný uzol nebrzdí ostatné,
  * po chybe sa odosielanie na daný uzol zopakuje RETRY_SECONDS sekúnd
    po začiatku neúspešného pokusu (CURRENT_TIMESTAMP = začiatok transakcie).
Operácia sa z outboxu zmaže až po platnom potvrdení – doručenie je
„at least once“, duplicity rieši idempotentný príjem na strane cieľa.
Žiadna operácia sa nezahodí a poradie sa zachová: ak ju cieľ odmietne
(napr. beží na ňom staršia verzia), zopakuje sa, kým ju neprijme.
"""

import json
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from psycopg.rows import dict_row

from backend.config import APP_VERSION, NODE_ID, PEER_IDS, VERSION_HEADER, peer_url
from backend.db.connection import fetch_one, get_connection

BATCH_SIZE = 50
REQUEST_TIMEOUT_SECONDS = 5
RETRY_SECONDS = 5

# Stavy cieľa, pri ktorých synchronizácia nezlyhala.
_OK_STATES = {"ok", "caka_na_pokus", "obsadeny"}


class SendError(Exception):
    """Operáciu sa nepodarilo doručiť – neskôr sa zopakuje."""


def _error_detail(error: HTTPError) -> str:
    try:
        return error.read().decode("utf-8", errors="replace")[:500]
    except OSError:
        return error.reason if isinstance(error.reason, str) else ""


def _send(base_url: str, body: dict[str, Any]) -> None:
    request = Request(
        url=base_url.rstrip("/") + "/sync/materials",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", VERSION_HEADER: APP_VERSION},
        method="POST",
    )

    try:
        with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            acknowledgement = json.load(response)
    except HTTPError as error:
        raise SendError(f"HTTP {error.code}: {_error_detail(error)}") from error
    except (URLError, OSError) as error:
        reason = getattr(error, "reason", error)
        raise SendError(f"Uzol je nedostupný: {reason}") from error
    except ValueError as error:
        raise SendError("Odpoveď uzla nie je platný JSON.") from error

    if (
        not isinstance(acknowledgement, dict)
        or acknowledgement.get("operacia_id") != body["operacia_id"]
        or acknowledgement.get("stav") not in ("aplikovana", "uz_aktualna")
    ):
        raise SendError("Neplatné potvrdenie prijatia.")


def sync_target(target: str, force: bool) -> dict[str, Any]:
    """Odošle čakajúce operácie jednému uzlu."""
    base_url = peer_url(target)
    result: dict[str, Any] = {"stav": "ok", "odoslane": 0, "chyba": None}

    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            lock_key = f"outbox:{target}"

            if force:
                # Ručné spustenie počká, kým worker dokončí svoj pokus.
                cursor.execute(
                    "SELECT pg_advisory_xact_lock(hashtext(%s))", (lock_key,)
                )
                locked = True
            else:
                cursor.execute(
                    "SELECT pg_try_advisory_xact_lock(hashtext(%s)) AS locked",
                    (lock_key,),
                )
                row = cursor.fetchone()
                locked = bool(row and row["locked"])

            if not locked:
                result["stav"] = "obsadeny"
            else:
                cursor.execute(
                    """
                    SELECT
                        operacia_id,
                        data,
                        kontrolny_sucet,
                        dalsi_pokus <= CURRENT_TIMESTAMP AS due,
                        EXTRACT(EPOCH FROM dalsi_pokus - CURRENT_TIMESTAMP) AS wait
                    FROM outbox
                    WHERE cielovy_uzol = %s
                    ORDER BY poradie
                    LIMIT %s
                    """,
                    (target, BATCH_SIZE),
                )
                items = cursor.fetchall()

                if items and not force and not items[0]["due"]:
                    result["stav"] = "caka_na_pokus"
                    result["dalsi_pokus_o_s"] = float(items[0]["wait"])
                    items = []

                for item in items:
                    body = {
                        "operacia_id": str(item["operacia_id"]),
                        "zdrojovy_uzol": NODE_ID,
                        "kontrolny_sucet": item["kontrolny_sucet"],
                        "data": item["data"],
                    }

                    try:
                        _send(base_url, body)

                    except SendError as error:
                        cursor.execute(
                            """
                            UPDATE outbox
                            SET pokusy = pokusy + 1,
                                dalsi_pokus = CURRENT_TIMESTAMP
                                    + make_interval(secs => %s::double precision),
                                posledna_chyba = %s
                            WHERE operacia_id = %s AND cielovy_uzol = %s
                            """,
                            (
                                RETRY_SECONDS,
                                str(error)[:2000],
                                item["operacia_id"],
                                target,
                            ),
                        )
                        result["stav"] = "chyba"
                        result["chyba"] = str(error)
                        break

                    cursor.execute(
                        """
                        DELETE FROM outbox
                        WHERE operacia_id = %s AND cielovy_uzol = %s
                        """,
                        (item["operacia_id"], target),
                    )
                    result["odoslane"] += 1

            cursor.execute(
                "SELECT count(*) AS caka FROM outbox WHERE cielovy_uzol = %s",
                (target,),
            )
            result["caka"] = int(fetch_one(cursor)["caka"])

    return result


def sync_outbox(force: bool = False) -> dict[str, Any]:
    """Odošle čakajúce operácie všetkým uzlom.

    force=True (ručné spustenie) nečaká na ďalší pokus a počká na zámok,
    worker používa force=False.
    """
    targets = {target: sync_target(target, force) for target in PEER_IDS}

    return {
        "uzol": NODE_ID,
        "ok": all(info["stav"] in _OK_STATES for info in targets.values()),
        "ciele": targets,
    }
