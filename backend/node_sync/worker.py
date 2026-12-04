"""Synchronizačný worker uzla.

Pre každý ostatný uzol bežia dve samostatné vlákna, takže odpojený uzol
(čakanie na timeout) nezdrží kontrolu ani odosielanie na ostatné uzly:
  * kontrola spojenia – každé PEER_CHECK_SECONDS sekundy,
  * odosielanie outboxu – iba keď je synchronizácia zapnutá; nové operácie
    hneď, po chybe znovu o RETRY_SECONDS sekúnd (backend/node_sync/sender.py).
"""

import logging
import socket
import threading
import time
from pathlib import Path

from backend.config import PEER_IDS, PEER_PORT, peer_host
from backend.db.connection import get_connection
from backend.node_sync.sender import sync_target

PEER_CHECK_SECONDS = 3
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


def sync_enabled() -> bool:
    """Či je synchronizácia zapnutá (prepínač v stavovom paneli)."""
    with get_connection() as connection:
        row = connection.execute("SELECT zapnuta FROM synchronizacia WHERE id = 1").fetchone()
    return bool(row and row[0])


def send_to_peer(peer: str) -> float | None:
    """Odošle outbox uzlu; vráti, o koľko sekúnd je ďalší pokus po chybe."""
    if not sync_enabled():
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
for thread in threads:
    thread.start()

# Heartbeat sa zapíše, iba ak všetky vlákna bežia.
while all(thread.is_alive() for thread in threads):
    try:
        record_heartbeat()
    except Exception:
        logging.exception("Chyba pri zápise heartbeatu")
    time.sleep(HEARTBEAT_SECONDS)
