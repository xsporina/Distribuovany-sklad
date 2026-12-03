import logging
import socket
import time
from pathlib import Path

from backend.config import PEER_IDS, PEER_PORT, peer_host
from backend.db.connection import get_connection
from backend.node_sync.sender import sync_outbox

SYNC_INTERVAL_SECONDS = 3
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


def check_peers() -> None:
    """Overí spojenie s ostatnými uzlami (iba TCP spojenie, žiadna požiadavka)."""
    with get_connection() as connection:
        for peer in PEER_IDS:
            try:
                with socket.create_connection((peer_host(peer), PEER_PORT), timeout=2):
                    pass
                reachable, error = True, None
            except OSError as exc:
                reachable, error = False, str(exc)
                logging.warning("-> %s: nedostupný (%s)", peer, error)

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


while True:
    try:
        check_peers()
        result = sync_outbox(force=False)

        for target, info in result["ciele"].items():
            if info["odoslane"]:
                logging.info(
                    "-> %s: odoslané %s, čaká %s",
                    target, info["odoslane"], info["caka"],
                )
            if info["odmietnute"]:
                logging.error(
                    "-> %s: %s operácií natrvalo odmietnutých: %s",
                    target, info["odmietnute"], info["chyba"],
                )
            if info["stav"] == "nedostupny":
                logging.warning(
                    "-> %s: nedostupný, čaká %s operácií (%s)",
                    target, info["caka"], info["chyba"],
                )

        # Nedostupny cielovy uzol nie je chyba workera – heartbeat sa zapise,
        # ak worker dokazal prejst outbox vo vlastnej databaze.
        record_heartbeat()

    except Exception:
        logging.exception("Chyba synchronizačného procesu")

    time.sleep(SYNC_INTERVAL_SECONDS)
