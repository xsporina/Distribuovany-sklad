"""Synchronizačný worker uzla – všetka komunikácia s ostatnými uzlami.

Pre každý ostatný uzol bežia dve samostatné vlákna, takže odpojený uzol
(čakanie na timeout) nezdrží kontrolu ani odosielanie na ostatné uzly:
  * kontrola spojenia – každé PEER_CHECK_SECONDS sekundy,
  * odosielanie outboxu – iba keď je synchronizácia zapnutá; nové operácie
    hneď, po chybe znovu o RETRY_SECONDS sekúnd (backend/node_sync/sender.py).
Ďalšie vlákno naplní nový uzol dátami od ostatných uzlov (fill_node).
"""

import json
import logging
import socket
import threading
import time
from decimal import Decimal
from pathlib import Path
from urllib.request import urlopen

from psycopg.rows import dict_row

from backend.config import (
    APP_VERSION,
    NODE_ID,
    PEER_IDS,
    PEER_PORT,
    VERSION_HEADER,
    peer_host,
    peer_url,
)
from backend.db.connection import fetch_one, get_connection
from backend.node_sync.outbox import enqueue_material_change
from backend.node_sync.sender import sync_target

PEER_CHECK_SECONDS = 3
FILL_RETRY_SECONDS = 2
# Ako často sa vlákno pozrie, či má čo odoslať.
SEND_TICK_SECONDS = 0.5
HEARTBEAT_SECONDS = 3
# Healthcheck kontajnera kontroluje, ci sa subor nedavno zmenil.
HEARTBEAT_FILE = Path("/tmp/worker-heartbeat")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)


def record_heartbeat() -> None:
    HEARTBEAT_FILE.write_text(str(time.time()))
    # Cas posledneho behu zobrazuje stavovy panel.
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO stav_workera (id, posledny_beh)
            VALUES (1, CURRENT_TIMESTAMP)
            ON CONFLICT (id) DO UPDATE SET posledny_beh = EXCLUDED.posledny_beh
            """
        )


def check_peer(peer: str) -> None:
    """Overí spojenie s uzlom (iba TCP spojenie, žiadna požiadavka)."""
    try:
        with socket.create_connection((peer_host(peer), PEER_PORT), timeout=2):
            pass
        reachable, error = True, None
    except OSError as exc:
        reachable, error = False, str(exc)
        logging.warning("-> %s: nedostupný (%s)", peer, error)

    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO dostupnost_uzlov
                (uzol, dostupny, posledna_kontrola, posledne_spojenie, chyba)
            VALUES (%s, %s, CURRENT_TIMESTAMP,
                    CASE WHEN %s THEN CURRENT_TIMESTAMP END, %s)
            ON CONFLICT (uzol) DO UPDATE
            SET dostupny = EXCLUDED.dostupny,
                posledna_kontrola = EXCLUDED.posledna_kontrola,
                posledne_spojenie = COALESCE(EXCLUDED.posledne_spojenie,
                                             dostupnost_uzlov.posledne_spojenie),
                chyba = EXCLUDED.chyba
            """,
            (peer, reachable, reachable, error),
        )


def node_state() -> dict:
    """Stav uzla: synchronizacia_zapnuta (prepínač v paneli) a naplneny."""
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT synchronizacia_zapnuta, naplneny FROM stav_uzla WHERE id = 1")
            return fetch_one(cursor)


def send_to_peer(peer: str) -> float | None:
    """Odošle outbox uzlu; vráti, o koľko sekúnd je ďalší pokus po chybe."""
    if not node_state()["synchronizacia_zapnuta"]:
        return None
    info = sync_target(peer)
    if info["odoslane"]:
        logging.info("-> %s: odoslané %s, čaká %s", peer, info["odoslane"], info["caka"])
    if info["stav"] == "chyba":
        logging.warning(
            "-> %s: odoslanie zlyhalo, čaká %s operácií (%s)",
            peer, info["caka"], info["chyba"],
        )
    return info.get("dalsi_pokus_o_s")


def download_peer_data(peer: str) -> dict | None:
    """Obsah databázy iného uzla (GET /db), alebo None, ak neodpovedá
    alebo beží na inej verzii programu."""
    try:
        with urlopen(f"{peer_url(peer)}/db", timeout=5) as response:
            version = response.headers.get(VERSION_HEADER)
            if version != APP_VERSION:
                logging.warning(
                    "Naplnenie: uzol %s beží na inej verzii programu (%s, tento uzol %s)",
                    peer, version, APP_VERSION,
                )
                return None
            return json.load(response, parse_float=Decimal)
    except (OSError, ValueError) as error:
        logging.warning("Naplnenie: uzol %s neodpovedá (%s)", peer, error)
        return None


def fill_node(_label: str) -> None:
    """Naplní nový uzol dátami od ostatných uzlov – až keď je synchronizácia zapnutá.

    Ostatné uzly mu dáta, ktoré mu doručili v minulosti, znova nepošlú (z ich
    outboxu sú už zmazané), preto si ich stiahne sám. Počká, kým odpovedia
    všetky ostatné uzly, a berie iba od naplnených (nový uzol nemá čo dať):
      * materiály uzla – od neho samého, o svojich materiáloch rozhoduje vlastník,
      * vlastné materiály tohto uzla a materiály uzla, ktorý je tiež nový –
        z kópií na všetkých naplnených uzloch, vždy najnovšiu verziu.
    Všetko vrátane príznaku „naplnený“ sa zapíše v jednej transakcii.
    Dovtedy uzol neprijíma žiadne zmeny dát (backend/main.py).
    """
    state = node_state()
    if state["naplneny"] or not state["synchronizacia_zapnuta"]:
        return

    answers = {}
    for peer in PEER_IDS:
        data = download_peer_data(peer)
        if data is None:
            return  # skúsi znova o FILL_RETRY_SECONDS
        answers[peer] = data
    filled = {peer: data for peer, data in answers.items() if data["naplneny"]}

    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT naplneny FROM stav_uzla WHERE id = 1 FOR UPDATE")
            if fetch_one(cursor)["naplneny"]:
                return

            for peer, data in filled.items():
                owners = {}
                for material in data["materialy"]:
                    owner = material["sklad_id"]
                    new_owner = owner in PEER_IDS and owner not in filled
                    if owner not in (peer, NODE_ID) and not new_owner:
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
                ) AS posledne
                WHERE n > COALESCE(pg_sequence_last_value('materialy_id_seq'), 0)
                """,
                (NODE_ID,),
            )
            cursor.execute(
                r"""
                SELECT setval('pohyby_id_seq', n) FROM (
                    SELECT max(substring(id FROM '(\d+)$')::bigint) AS n
                    FROM pohyby WHERE sklad_id = %s
                ) AS posledne
                WHERE n > COALESCE(pg_sequence_last_value('pohyby_id_seq'), 0)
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

            cursor.execute("UPDATE stav_uzla SET naplneny = TRUE WHERE id = 1")

    logging.info(
        "Naplnenie dokončené (dáta od uzlov: %s)",
        ", ".join(sorted(filled)) or "žiadny uzol nemal dáta",
    )


def repeat(task, peer: str, interval: float) -> None:
    """Spúšťa task(peer) dookola; chyba jedného behu vlákno nezastaví.
    Ak task vráti čas do ďalšieho pokusu a ten je skôr, počká iba naň."""
    while True:
        started = time.monotonic()
        wait = None
        try:
            wait = task(peer)
        except Exception:
            logging.exception("Chyba synchronizačného procesu (%s)", peer)
        pause = interval - (time.monotonic() - started)
        if wait is not None:
            pause = min(pause, wait)
        time.sleep(max(0.0, pause))


threads = [
    threading.Thread(target=repeat, args=(task, peer, interval), daemon=True)
    for peer in PEER_IDS
    for task, interval in ((check_peer, PEER_CHECK_SECONDS), (send_to_peer, SEND_TICK_SECONDS))
]
threads.append(
    threading.Thread(target=repeat, args=(fill_node, "naplnenie", FILL_RETRY_SECONDS), daemon=True)
)
for thread in threads:
    thread.start()

# Heartbeat sa zapíše, iba ak všetky vlákna bežia.
while all(thread.is_alive() for thread in threads):
    try:
        record_heartbeat()
    except Exception:
        logging.exception("Chyba pri zápise heartbeatu")
    time.sleep(HEARTBEAT_SECONDS)
