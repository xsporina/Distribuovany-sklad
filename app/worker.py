import logging
import time

from app.sync import sync_outbox

SYNC_INTERVAL_SECONDS = 5

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)

while True:
    try:
        result = sync_outbox(force=False)

        for target, info in result["targets"].items():
            if info["sent"]:
                logging.info(
                    "-> %s: odoslané %s, čaká %s",
                    target, info["sent"], info["pending"],
                )
            if info["dead"]:
                logging.error(
                    "-> %s: %s operácií natrvalo odmietnutých: %s",
                    target, info["dead"], info["error"],
                )
            if info["status"] in ("unreachable", "misconfigured"):
                logging.warning(
                    "-> %s: %s, čaká %s operácií (%s)",
                    target, info["status"], info["pending"], info["error"],
                )

    except Exception:
        logging.exception("Chyba synchronizačného procesu")

    time.sleep(SYNC_INTERVAL_SECONDS)
