"""Stav uzla:
  GET /health - healthcheck
  GET /status - stav synchronizácie a manifest
  GET /db     - obsah databázy pre panel

Manifest = počty, ID, verzie a kontrolné súčty dát. Uzly s rovnakými dátami majú rovnaký celkový súčet.
"""

import psycopg
from fastapi import APIRouter, HTTPException
from psycopg.rows import dict_row

from backend.api.access import only_from
from backend.config import LOCAL_NETWORK, NODE_ID, PEER_IDS, SYNC_NETWORK
from backend.db.connection import get_connection
from backend.node_sync.payload import checksum, material_payload, movement_payload

router = APIRouter(dependencies=[only_from(LOCAL_NETWORK, SYNC_NETWORK)])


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

            cursor.execute("SELECT naplneny FROM stav_uzla")
            state = cursor.fetchone()

    return {
        "uzol": NODE_ID,
        "naplneny": state["naplneny"],
        # čo čaká v outboxe pre každý uzol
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
    """Obsah databázy pre panel a naplnenie nového uzla."""
    with get_connection() as connection:
        # aby všetky dotazy videli ten istý stav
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
            # posledných 200 logov
            cursor.execute(
                "SELECT cas, zdroj, uroven, sprava FROM logy ORDER BY cas DESC, id DESC LIMIT 200"
            )
            logs = cursor.fetchall()
    return {"uzol": NODE_ID, "materialy": materials, "pohyby": movements,
            "outbox": outbox, "logy": logs}
