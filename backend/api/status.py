"""Monitoring uzla:
  GET /health – healthcheck kontajnera (funguje API aj databáza?),
  GET /status – stav synchronizácie a manifest dát,
  GET /db     – obsah databázy pre stavový panel (aj logy uzla).

Manifest = počty, ID, verzie a kontrolné súčty dát uzla. Dva uzly s rovnakými
dátami majú rovnaký celkový kontrolný súčet – stačí ich porovnať.
"""

import psycopg
from fastapi import APIRouter, HTTPException
from psycopg.rows import dict_row

from backend.config import NODE_ID, PEER_IDS
from backend.db.connection import get_connection
from backend.node_sync.payload import checksum, material_payload, movement_payload

router = APIRouter()


@router.get("/health")
def health_check():
    try:
        with get_connection() as connection:
            connection.execute("SELECT 1")
    except psycopg.Error:
        raise HTTPException(status_code=503, detail="Databáza nie je dostupná.")
    return {"stav": "ok", "uzol": NODE_ID}


@router.get("/status")
def get_status():
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT * FROM materialy ORDER BY id")
            materials = [material_payload(row) for row in cursor.fetchall()]
            cursor.execute("SELECT * FROM pohyby ORDER BY id")
            movements = [movement_payload(row) for row in cursor.fetchall()]

            cursor.execute(
                """
                SELECT cielovy_uzol, count(*) AS caka, max(posledna_chyba) AS chyba
                FROM outbox GROUP BY cielovy_uzol
                """
            )
            outbox = {row["cielovy_uzol"]: row for row in cursor.fetchall()}

            cursor.execute("SELECT synchronizacia_zapnuta, naplneny FROM stav_uzla")
            state = cursor.fetchone()

    return {
        "uzol": NODE_ID,
        "synchronizacia_zapnuta": state["synchronizacia_zapnuta"],
        "naplneny": state["naplneny"],
        # Koľko operácií čaká na odoslanie každému uzlu a prečo.
        "outbox": {
            peer: {
                "caka": outbox[peer]["caka"] if peer in outbox else 0,
                "chyba": outbox[peer]["chyba"] if peer in outbox else None,
            }
            for peer in PEER_IDS
        },
        "manifest": {
            "kontrolny_sucet": checksum({"materialy": materials, "pohyby": movements}),
            "pocet_materialov": len(materials),
            "pocet_pohybov": len(movements),
            "materialy": [
                {"id": m["id"], "verzia": m["verzia"], "kontrolny_sucet": checksum(m)[:12]}
                for m in materials
            ],
        },
    }


@router.get("/db")
def get_database_content():
    """Obsah databázy – pre stavový panel a na naplnenie nového uzla (worker.py)."""
    with get_connection() as connection:
        # Všetky dotazy vidia databázu z toho istého okamihu.
        connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT * FROM materialy ORDER BY id")
            materials = cursor.fetchall()
            cursor.execute("SELECT * FROM pohyby ORDER BY id")
            movements = cursor.fetchall()
            cursor.execute(
                """
                SELECT cielovy_uzol, material_id, verzia_materialu, pokusy, posledna_chyba
                FROM outbox ORDER BY poradie
                """
            )
            outbox = cursor.fetchall()
            # Posledných 200 logov uzla (panel ich spojí zo všetkých uzlov).
            cursor.execute(
                "SELECT cas, zdroj, uroven, sprava FROM logy ORDER BY cas DESC, id DESC LIMIT 200"
            )
            logs = cursor.fetchall()
    return {"uzol": NODE_ID, "materialy": materials, "pohyby": movements,
            "outbox": outbox, "logy": logs}
