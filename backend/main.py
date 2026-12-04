"""Aplikácia uzla: pri štarte vytvorí tabuľky, pripojí endpointy a ak je
databáza prázdna (nový uzol alebo zmazaný volume), obnoví dáta od ostatných uzlov.

Obnova beží na pozadí, API je dostupné hneď (ostatné uzly sa ho môžu pýtať,
aj keď sa samy obnovujú). Kým obnova neskončí, uzol neprijíma žiadne zmeny –
od používateľa ani od ostatných uzlov (tie ich zopakujú neskôr). Či je uzol
pripravený, posiela v hlavičke X-Uzol-Pripraveny každej odpovede.

Zmeny od iného uzla prijme iba pri rovnakej verzii programu (X-Verzia-Programu).
"""

import json
import logging
import threading
import time
from decimal import Decimal
from pathlib import Path
from typing import LiteralString, cast
from urllib.request import urlopen

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row

from backend.api import materials, status, sync
from backend.api.access import restrict_by_network
from backend.config import APP_VERSION, NODE_ID, PEER_IDS, VERSION_HEADER, peer_url
from backend.db.connection import get_connection
from backend.node_sync.outbox import enqueue_material_change

SCHEMA_FILE = Path(__file__).parent / "db" / "schema.sql"
READY_HEADER = "X-Uzol-Pripraveny"

log = logging.getLogger("uvicorn.error")

# Nastaví sa, keď má uzol všetky dáta (hneď, ak databáza nie je prázdna).
READY = threading.Event()


def download_peer_data(peer):
    """(je uzol pripravený, obsah jeho databázy) cez GET /db, alebo None,
    ak neodpovedá alebo beží na inej verzii programu."""
    try:
        with urlopen(f"{peer_url(peer)}/db", timeout=5) as response:
            version = response.headers.get(VERSION_HEADER)
            if version != APP_VERSION:
                log.warning(
                    "Obnova: uzol %s beží na inej verzii programu (%s, tento uzol %s)",
                    peer, version, APP_VERSION,
                )
                return None
            ready = response.headers.get(READY_HEADER) == "1"
            return ready, json.load(response, parse_float=Decimal)
    except (OSError, ValueError):
        return None


def restore_from_peers():
    """Obnoví prázdnu databázu od ostatných uzlov.

    Počká, kým odpovedia všetky ostatné uzly. Dáta berie iba od pripravených
    uzlov (uzol, ktorý sa sám obnovuje, nemá spoľahlivé dáta):
      * materiály uzla – od neho samého, o svojich materiáloch rozhoduje vlastník,
      * vlastné materiály tohto uzla a materiály uzla, ktorý sa tiež obnovuje –
        z kópií na všetkých pripravených uzloch, vždy najnovšiu verziu.
    Všetko sa zapíše v jednej transakcii, takže reštart uprostred obnovy
    nenechá polovičné dáta (databáza ostane prázdna a obnova sa zopakuje).
    """
    with get_connection() as connection:
        if connection.execute("SELECT 1 FROM materialy LIMIT 1").fetchone():
            return

    answers = {}
    while len(answers) < len(PEER_IDS):
        for peer in PEER_IDS:
            if peer not in answers:
                answer = download_peer_data(peer)
                if answer is not None:
                    answers[peer] = answer
        missing = [peer for peer in PEER_IDS if peer not in answers]
        if missing:
            log.warning("Obnova: čakám na uzly %s", ", ".join(missing))
            time.sleep(2)

    ready = {peer: data for peer, (is_ready, data) in answers.items() if is_ready}

    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            for peer, data in ready.items():
                owners = {}
                for material in data["materialy"]:
                    owner = material["sklad_id"]
                    restoring_owner = owner in PEER_IDS and owner not in ready
                    if owner not in (peer, NODE_ID) and not restoring_owner:
                        continue
                    owners[material["id"]] = owner
                    # Novšia verzia prepíše staršiu (rovnako ako pri synchronizácii).
                    cursor.execute(
                        """
                        INSERT INTO materialy (id, sklad_id, nazov, mnozstvo_kg, verzia, upravene)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (id) DO UPDATE
                        SET nazov = EXCLUDED.nazov,
                            mnozstvo_kg = EXCLUDED.mnozstvo_kg,
                            verzia = EXCLUDED.verzia,
                            upravene = EXCLUDED.upravene
                        WHERE materialy.verzia < EXCLUDED.verzia
                        """,
                        (
                            material["id"], owner, material["nazov"],
                            material["mnozstvo_kg"], material["verzia"], material["upravene"],
                        ),
                    )

                for movement in data["pohyby"]:
                    if movement["material_id"] not in owners:
                        continue
                    cursor.execute(
                        """
                        INSERT INTO pohyby (id, material_id, sklad_id, typ,
                                            mnozstvo_kg, vysledna_verzia, vytvorene)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (id) DO NOTHING
                        """,
                        (
                            movement["id"], movement["material_id"],
                            owners[movement["material_id"]], movement["typ"],
                            movement["mnozstvo_kg"], movement["vysledna_verzia"],
                            movement["vytvorene"],
                        ),
                    )

            # Číslovanie vlastných ID pokračuje za obnovenými (nevznikne druhý A-MAT-1).
            cursor.execute(
                r"""
                SELECT setval('materialy_id_seq', n) FROM (
                    SELECT max(substring(id FROM '(\d+)$')::bigint) AS n
                    FROM materialy WHERE sklad_id = %s
                ) AS posledne WHERE n IS NOT NULL
                """,
                (NODE_ID,),
            )
            cursor.execute(
                r"""
                SELECT setval('pohyby_id_seq', n) FROM (
                    SELECT max(substring(id FROM '(\d+)$')::bigint) AS n
                    FROM pohyby WHERE sklad_id = %s
                ) AS posledne WHERE n IS NOT NULL
                """,
                (NODE_ID,),
            )

            # Vlastné materiály sa znova pošlú všetkým uzlom – uzol, ktorý mal
            # staršiu verziu (zmena preň zanikla so zmazaným outboxom), ju dostane;
            # ostatné ju ako rovnakú verziu ignorujú.
            cursor.execute("SELECT * FROM materialy WHERE sklad_id = %s ORDER BY id", (NODE_ID,))
            for material in cursor.fetchall():
                cursor.execute(
                    "SELECT * FROM pohyby WHERE material_id = %s ORDER BY vysledna_verzia",
                    (material["id"],),
                )
                movements = cursor.fetchall()
                if not movements:
                    enqueue_material_change(cursor, material)
                for movement in movements:
                    enqueue_material_change(cursor, material, movement)

    log.info(
        "Obnova dokončená (dáta od uzlov: %s)",
        ", ".join(sorted(ready)) or "žiadny uzol nemal dáta",
    )


def restore_in_background():
    while True:
        try:
            restore_from_peers()
            break
        except Exception:
            log.exception("Obnova zlyhala, skúsim znova")
            time.sleep(5)
    READY.set()


async def block_until_restored(request, call_next):
    """Kým sa uzol obnovuje, odmietne všetky zmeny dát (čítanie a prepínač
    synchronizácie povolí)."""
    if (
        not READY.is_set()
        and request.method != "GET"
        and request.url.path != "/sync/stav"
    ):
        response = JSONResponse(
            status_code=503,
            content={
                "detail": (
                    "Uzol sa obnovuje – čaká na dáta od ostatných uzlov. "
                    "Zmeny budú možné po dokončení obnovy."
                )
            },
        )
    else:
        response = await call_next(request)
    response.headers[READY_HEADER] = "1" if READY.is_set() else "0"
    return response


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
# kontrola siete, potom obnova, potom verzia programu.
app.middleware("http")(check_program_version)
app.middleware("http")(block_until_restored)
app.middleware("http")(restrict_by_network)

app.include_router(status.router)
app.include_router(materials.router)
app.include_router(sync.router)

threading.Thread(target=restore_in_background, daemon=True).start()
