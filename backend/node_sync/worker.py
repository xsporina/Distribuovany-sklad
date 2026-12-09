"""Synchronizačný worker – beží v samostatnom kontajneri.

Každé 2 sekundy prejde outbox a pošle čakajúce operácie ostatným uzlom:
  * operácie ide v poradí, v akom vznikli (ORDER BY poradie),
  * riadok z outboxu zmaže až po potvrdení od cieľa (HTTP 200)
    → doručenie „at least once“; duplicity rieši idempotentný príjem
    (backend/api/sync.py),
  * pri chybe (uzol nedostupný, timeout, odmietnutie) zapíše chybu, prestane
    posielať na tento uzol a skúsi to znova v ďalšom kole. Nič sa nestratí.

Nový uzol (prázdna databáza) sa ešte pred odosielaním naplní dátami
od ostatných uzlov (fill_node).
"""

import time
from decimal import Decimal
from pathlib import Path

import requests
from psycopg.rows import dict_row

from backend.config import NODE_ID, PEER_IDS, peer_url
from backend.db.connection import get_connection
from backend.db.logs import setup_logging

SYNC_INTERVAL_SECONDS = 2
REQUEST_TIMEOUT_SECONDS = 3
# Healthcheck kontajnera kontroluje, či sa tento súbor nedávno zmenil.
HEARTBEAT_FILE = Path("/tmp/worker-heartbeat")

# Logy sa ukladajú do tabuľky logy (backend/db/logs.py).
log = setup_logging("worker")

# Posledná zapísaná chyba pre každý uzol – tá istá chyba sa do logu
# nezapisuje každé 2 sekundy znova, iba keď sa zmení.
last_error: dict[str, str] = {}


def log_error_once(key: str, message: str) -> None:
    if last_error.get(key) != message:
        last_error[key] = message
        log.warning(message)


def node_state() -> dict:
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT synchronizacia_zapnuta, naplneny FROM stav_uzla")
            return cursor.fetchone()


def fill_node() -> None:
    """Naplní nový uzol: stiahne si obsah databáz ostatných uzlov (GET /db)
    a uloží ho k sebe. Pri rovnakom materiáli od viacerých uzlov vyhrá
    novšia verzia – rovnako ako pri bežnej replikácii.

    Čaká, kým odpovedia všetky ostatné uzly, aby nevynechal niečie dáta.
    Pri prvom spustení celého systému sú všetky uzly prázdne – naplnia sa
    „ničím“ a hneď môžu pracovať.
    """
    peer_data = []
    for peer in PEER_IDS:
        try:
            response = requests.get(f"{peer_url(peer)}/db", timeout=REQUEST_TIMEOUT_SECONDS)
            peer_data.append(response.json(parse_float=Decimal))
        except (requests.RequestException, ValueError):
            log_error_once("naplnenie", f"Naplnenie: čakám na uzol {peer}")
            return  # skúsi znova v ďalšom kole

    with get_connection() as connection:
        for data in peer_data:
            for m in data["materialy"]:
                connection.execute(
                    """
                    INSERT INTO materialy (id, sklad_id, nazov, mnozstvo_kg, verzia, upravene)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO UPDATE
                    SET nazov = EXCLUDED.nazov, mnozstvo_kg = EXCLUDED.mnozstvo_kg,
                        verzia = EXCLUDED.verzia, upravene = EXCLUDED.upravene
                    WHERE materialy.verzia < EXCLUDED.verzia
                    """,
                    (m["id"], m["sklad_id"], m["nazov"], m["mnozstvo_kg"], m["verzia"], m["upravene"]),
                )
            for p in data["pohyby"]:
                connection.execute(
                    """
                    INSERT INTO pohyby (id, material_id, sklad_id, typ,
                                        mnozstvo_kg, vysledna_verzia, vytvorene)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO NOTHING
                    """,
                    (p["id"], p["material_id"], p["sklad_id"], p["typ"],
                     p["mnozstvo_kg"], p["vysledna_verzia"], p["vytvorene"]),
                )

        # Ak sa obnovili aj vlastné záznamy uzla (napr. A-MAT-3), číslovanie
        # pokračuje za nimi – ďalší nový materiál bude A-MAT-4, nie A-MAT-1.
        for table, sequence in (("materialy", "materialy_id_seq"), ("pohyby", "pohyby_id_seq")):
            connection.execute(
                f"""
                SELECT setval('{sequence}', max(substring(id FROM '(\\d+)$')::bigint))
                FROM {table} WHERE sklad_id = %s HAVING count(*) > 0
                """,
                (NODE_ID,),
            )

        connection.execute("UPDATE stav_uzla SET naplneny = TRUE")
    last_error.pop("naplnenie", None)
    log.info("Naplnenie dokončené")


def send(target: str, item: dict) -> None:
    """Pošle jednu operáciu; pri akomkoľvek neúspechu vyhodí výnimku."""
    body = {
        "operacia_id": str(item["operacia_id"]),
        "zdrojovy_uzol": NODE_ID,
        "kontrolny_sucet": item["kontrolny_sucet"],
        "data": item["data"],
    }
    try:
        response = requests.post(
            f"{peer_url(target)}/sync/materials", json=body, timeout=REQUEST_TIMEOUT_SECONDS
        )
    except requests.RequestException as error:
        raise RuntimeError(f"Uzol je nedostupný ({type(error).__name__})") from error
    if response.status_code != 200:
        raise RuntimeError(f"Uzol odmietol operáciu: HTTP {response.status_code} {response.text[:200]}")


def sync_target(target: str) -> None:
    """Odošle uzlu `target` všetko, čo preň čaká v outboxe."""
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                "SELECT * FROM outbox WHERE cielovy_uzol = %s ORDER BY poradie", (target,)
            )
            for item in cursor.fetchall():
                try:
                    send(target, item)
                except RuntimeError as error:
                    cursor.execute(
                        "UPDATE outbox SET pokusy = pokusy + 1, posledna_chyba = %s WHERE poradie = %s",
                        (str(error), item["poradie"]),
                    )
                    log_error_once(target, f"-> {target}: {error} (čaká v outboxe)")
                    return  # ďalšie operácie by tiež zlyhali a musia ísť v poradí

                cursor.execute("DELETE FROM outbox WHERE poradie = %s", (item["poradie"],))
                connection.commit()  # potvrdené = zmazané z outboxu
                if last_error.pop(target, None):
                    log.info("-> %s: spojenie obnovené", target)
                log.info("-> %s: odoslané %s v%s", target, item["material_id"],
                         item["verzia_materialu"])


while True:
    HEARTBEAT_FILE.write_text(str(time.time()))
    try:
        state = node_state()
        if state["synchronizacia_zapnuta"]:
            if not state["naplneny"]:
                fill_node()
            for peer in PEER_IDS:
                sync_target(peer)
    except Exception:
        # Chyba jedného kola (napr. reštart databázy) worker nezastaví.
        log.exception("Chyba synchronizácie")
    time.sleep(SYNC_INTERVAL_SECONDS)
