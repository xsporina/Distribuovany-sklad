"""Odosielanie operácií z outboxu ostatným uzlom.

Každý cieľový uzol sa spracúva samostatne:
  * advisory lock zabráni tomu, aby worker a ručný /sync/run posielali
    na ten istý uzol súčasne,
  * prvá dočasná chyba (uzol nedostupný, 5xx, timeout) zastaví odosielanie
    na daný uzol, takže nedostupný uzol nebrzdí ostatné,
  * opakovanie má exponenciálny odstup (backoff) určený najstaršou operáciou,
  * trvalé odmietnutie (4xx) presunie operáciu do stavu 'dead', aby
    neblokovala ďalšie operácie.
Operácia sa z outboxu zmaže až po platnom potvrdení – doručenie je
„at least once“, duplicity rieši idempotentný príjem na strane cieľa.
"""

import json
import os
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from psycopg.rows import dict_row

from app.database import get_connection
from app.outbox import peer_ids

BATCH_SIZE = 50
REQUEST_TIMEOUT_SECONDS = 5
MAX_BACKOFF_SECONDS = 30

# Stavy, pri ktorých synchronizácia so všetkými uzlami nezlyhala.
_OK_STATUSES = {"ok", "backoff", "busy"}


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
        or acknowledgement.get("operation_id") != body["operation_id"]
        or acknowledgement.get("status") not in ("applied", "already_up_to_date")
    ):
        raise TransientError("Neplatné potvrdenie prijatia.")


def _sync_target(target: str, base_url: str | None, force: bool) -> dict[str, Any]:
    node_id = os.environ["NODE_ID"]
    result: dict[str, Any] = {"status": "ok", "sent": 0, "dead": 0, "error": None}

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
                result["status"] = "busy"
            elif not base_url:
                result["status"] = "misconfigured"
                result["error"] = f"Chýba adresa uzla {target} v PEER_URLS."
            else:
                cursor.execute(
                    """
                    SELECT
                        operation_id,
                        payload,
                        checksum,
                        next_attempt_at <= CURRENT_TIMESTAMP AS due
                    FROM outbox
                    WHERE target_node_id = %s AND status = 'pending'
                    ORDER BY seq
                    LIMIT %s
                    """,
                    (target, BATCH_SIZE),
                )
                items = cursor.fetchall()

                if items and not force and not items[0]["due"]:
                    result["status"] = "backoff"
                    items = []

                for item in items:
                    body = {
                        "operation_id": str(item["operation_id"]),
                        "source_node_id": node_id,
                        "checksum": item["checksum"],
                        "payload": item["payload"],
                    }

                    try:
                        _send(base_url, body)

                    except PermanentError as error:
                        cursor.execute(
                            """
                            UPDATE outbox
                            SET status = 'dead',
                                attempts = attempts + 1,
                                last_error = %s
                            WHERE operation_id = %s AND target_node_id = %s
                            """,
                            (str(error)[:2000], item["operation_id"], target),
                        )
                        result["dead"] += 1
                        result["error"] = str(error)
                        continue

                    except TransientError as error:
                        cursor.execute(
                            """
                            UPDATE outbox
                            SET attempts = attempts + 1,
                                next_attempt_at = CURRENT_TIMESTAMP
                                    + make_interval(secs => LEAST(
                                        %s::double precision,
                                        power(2, LEAST(attempts, 10))
                                    )),
                                last_error = %s
                            WHERE operation_id = %s AND target_node_id = %s
                            """,
                            (
                                MAX_BACKOFF_SECONDS,
                                str(error)[:2000],
                                item["operation_id"],
                                target,
                            ),
                        )
                        result["status"] = "unreachable"
                        result["error"] = str(error)
                        break

                    cursor.execute(
                        """
                        DELETE FROM outbox
                        WHERE operation_id = %s AND target_node_id = %s
                        """,
                        (item["operation_id"], target),
                    )
                    result["sent"] += 1

            cursor.execute(
                """
                SELECT
                    count(*) FILTER (WHERE status = 'pending') AS pending,
                    count(*) FILTER (WHERE status = 'dead') AS dead_total
                FROM outbox
                WHERE target_node_id = %s
                """,
                (target,),
            )
            counts = cursor.fetchone() or {"pending": 0, "dead_total": 0}
            result["pending"] = int(counts["pending"])
            result["dead_total"] = int(counts["dead_total"])

    return result


def sync_outbox(force: bool = False) -> dict[str, Any]:
    """Odošle čakajúce operácie všetkým uzlom.

    force=True (ručné spustenie) ignoruje backoff a počká na zámok,
    worker používa force=False.
    """
    peers: dict[str, str] = json.loads(os.environ["PEER_URLS"])

    targets = {
        target: _sync_target(target, peers.get(target), force)
        for target in peer_ids()
    }

    return {
        "node_id": os.environ["NODE_ID"],
        "ok": all(info["status"] in _OK_STATUSES for info in targets.values()),
        "targets": targets,
    }
