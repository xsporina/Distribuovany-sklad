"""Odosielanie operácií z outboxu ostatným uzlom.

Každý cieľový uzol sa spracúva samostatne:
  * advisory lock zabráni tomu, aby worker a ručné spustenie
    (/sync/run) posielali na ten istý uzol súčasne,
  * prvá dočasná chyba (uzol nedostupný, 5xx, timeout) zastaví odosielanie
    na daný uzol, takže nedostupný uzol nebrzdí ostatné,
  * opakovanie má exponenciálny odstup (backoff) určený najstaršou operáciou,
  * trvalé odmietnutie (4xx) presunie operáciu do stavu 'odmietnuta', aby
    neblokovala ďalšie operácie.
Operácia sa z outboxu zmaže až po platnom potvrdení – doručenie je
„at least once“, duplicity rieši idempotentný príjem na strane cieľa.
"""

import json
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from psycopg.rows import dict_row

from backend.config import NODE_ID, PEER_IDS, peer_url
from backend.db.connection import get_connection

BATCH_SIZE = 50
REQUEST_TIMEOUT_SECONDS = 5
MAX_BACKOFF_SECONDS = 30

# Stavy cieľa, pri ktorých synchronizácia nezlyhala.
_OK_STATES = {"ok", "caka_na_pokus", "obsadeny"}


class TransientError(Exception):
    """Dočasná chyba – operácia sa neskôr zopakuje."""


class PermanentError(Exception):
    """Cieľ operáciu odmietol – opakovanie nepomôže."""


def _error_detail(error: HTTPError) -> str:
    try:
        return error.read().decode("utf-8", errors="replace")[:500]
    except OSError:
        return error.reason if isinstance(error.reason, str) else ""


def _send(base_url: str, body: dict[str, Any]) -> None:
    request = Request(
        url=base_url.rstrip("/") + "/sync/materials",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            acknowledgement = json.load(response)
    except HTTPError as error:
        message = f"HTTP {error.code}: {_error_detail(error)}"
        if error.code in (408, 429) or error.code >= 500:
            raise TransientError(message) from error
        raise PermanentError(message) from error
    except (URLError, OSError) as error:
        reason = getattr(error, "reason", error)
        raise TransientError(f"Uzol je nedostupný: {reason}") from error
    except ValueError as error:
        raise TransientError("Odpoveď uzla nie je platný JSON.") from error

    if (
        not isinstance(acknowledgement, dict)
        or acknowledgement.get("operacia_id") != body["operacia_id"]
        or acknowledgement.get("stav") not in ("aplikovana", "uz_aktualna")
    ):
        raise TransientError("Neplatné potvrdenie prijatia.")


def _sync_target(target: str, force: bool) -> dict[str, Any]:
    base_url = peer_url(target)
    result: dict[str, Any] = {"stav": "ok", "odoslane": 0, "odmietnute": 0, "chyba": None}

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
                        dalsi_pokus <= CURRENT_TIMESTAMP AS due
                    FROM outbox
                    WHERE cielovy_uzol = %s AND stav = 'caka'
                    ORDER BY poradie
                    LIMIT %s
                    """,
                    (target, BATCH_SIZE),
                )
                items = cursor.fetchall()

                if items and not force and not items[0]["due"]:
                    result["stav"] = "caka_na_pokus"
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

                    except PermanentError as error:
                        cursor.execute(
                            """
                            UPDATE outbox
                            SET stav = 'odmietnuta',
                                pokusy = pokusy + 1,
                                posledna_chyba = %s
                            WHERE operacia_id = %s AND cielovy_uzol = %s
                            """,
                            (str(error)[:2000], item["operacia_id"], target),
                        )
                        result["odmietnute"] += 1
                        result["chyba"] = str(error)
                        continue

                    except TransientError as error:
                        cursor.execute(
                            """
                            UPDATE outbox
                            SET pokusy = pokusy + 1,
                                dalsi_pokus = CURRENT_TIMESTAMP
                                    + make_interval(secs => LEAST(
                                        %s::double precision,
                                        power(2, LEAST(pokusy, 10))
                                    )),
                                posledna_chyba = %s
                            WHERE operacia_id = %s AND cielovy_uzol = %s
                            """,
                            (
                                MAX_BACKOFF_SECONDS,
                                str(error)[:2000],
                                item["operacia_id"],
                                target,
                            ),
                        )
                        result["stav"] = "nedostupny"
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
                """
                SELECT
                    count(*) FILTER (WHERE stav = 'caka') AS caka,
                    count(*) FILTER (WHERE stav = 'odmietnuta') AS odmietnute_spolu
                FROM outbox
                WHERE cielovy_uzol = %s
                """,
                (target,),
            )
            counts = cursor.fetchone() or {"caka": 0, "odmietnute_spolu": 0}
            result["caka"] = int(counts["caka"])
            result["odmietnute_spolu"] = int(counts["odmietnute_spolu"])

    return result


def sync_outbox(force: bool = False) -> dict[str, Any]:
    """Odošle čakajúce operácie všetkým uzlom.

    force=True (ručné spustenie) ignoruje backoff a počká na zámok,
    worker používa force=False.
    """
    targets = {target: _sync_target(target, force) for target in PEER_IDS}

    return {
        "uzol": NODE_ID,
        "ok": all(info["stav"] in _OK_STATES for info in targets.values()),
        "ciele": targets,
    }
