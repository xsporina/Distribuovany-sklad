"""Endpointy o stave uzla: /health, /manifest, /status a /db.

Manifest opisuje dáta uzla tak, aby sa dali porovnať medzi uzlami:
počty, ID a verzie materiálov a kontrolné súčty (celkový, podľa vlastníka
a pre každý materiál). Používa rovnakú kanonickú podobu dát ako replikácia,
takže dva uzly s rovnakými dátami majú vždy rovnaký kontrolný súčet.
"""

from typing import Any

import psycopg
from fastapi import APIRouter, HTTPException
from psycopg import Cursor
from psycopg.rows import dict_row

from backend.config import NODE_ID, PEER_IDS
from backend.db.connection import get_connection
from backend.node_sync.payload import checksum, material_payload, movement_payload

router = APIRouter()


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def build_manifest(cursor: Cursor[Any]) -> dict[str, Any]:
    cursor.execute("SELECT * FROM materialy")
    materials = sorted(
        (material_payload(row) for row in cursor.fetchall()),
        key=lambda material: material["id"],
    )
    cursor.execute("SELECT * FROM pohyby")
    movements = sorted(
        (movement_payload(row) for row in cursor.fetchall()),
        key=lambda movement: movement["id"],
    )

    by_owner: dict[str, Any] = {}
    for owner in sorted({material["sklad_id"] for material in materials}):
        own_materials = [m for m in materials if m["sklad_id"] == owner]
        own_movements = [m for m in movements if m["sklad_id"] == owner]
        by_owner[owner] = {
            "materialy": len(own_materials),
            "pohyby": len(own_movements),
            "kontrolny_sucet": checksum(
                {"materialy": own_materials, "pohyby": own_movements}
            ),
        }

    deleted = sum(1 for material in materials if material["zmazane"] is not None)

    return {
        "uzol": NODE_ID,
        "kontrolny_sucet": checksum({"materialy": materials, "pohyby": movements}),
        "materialy": {
            "spolu": len(materials),
            "aktivne": len(materials) - deleted,
            "zmazane": deleted,
        },
        "pohyby": {"spolu": len(movements)},
        "podla_vlastnika": by_owner,
        "polozky": [
            {
                "id": material["id"],
                "sklad_id": material["sklad_id"],
                "verzia": material["verzia"],
                "zmazany": material["zmazane"] is not None,
                "kontrolny_sucet": checksum(material),
            }
            for material in materials
        ],
    }


def build_status() -> dict[str, Any]:
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            manifest = build_manifest(cursor)

            cursor.execute(
                """
                SELECT
                    cielovy_uzol,
                    count(*) FILTER (WHERE stav = 'caka') AS caka,
                    count(*) FILTER (WHERE stav = 'odmietnuta') AS odmietnute,
                    max(pokusy) FILTER (WHERE stav = 'caka') AS pokusy,
                    min(vytvorene) FILTER (WHERE stav = 'caka') AS najstarsia_caka_od,
                    min(dalsi_pokus) FILTER (WHERE stav = 'caka') AS dalsi_pokus,
                    (array_agg(posledna_chyba ORDER BY poradie DESC)
                        FILTER (WHERE posledna_chyba IS NOT NULL))[1] AS posledna_chyba
                FROM outbox
                GROUP BY cielovy_uzol
                """
            )
            outbox_rows = {row["cielovy_uzol"]: row for row in cursor.fetchall()}

            cursor.execute(
                """
                SELECT EXTRACT(EPOCH FROM CURRENT_TIMESTAMP - posledny_beh) AS age
                FROM stav_workera
                WHERE id = 1
                """
            )
            worker = cursor.fetchone()

            cursor.execute("SELECT * FROM dostupnost_uzlov")
            reachability_rows = {row["uzol"]: row for row in cursor.fetchall()}

    peers: dict[str, Any] = {}
    for peer in PEER_IDS:
        row = reachability_rows.get(peer)
        peers[peer] = {
            "dostupny": row["dostupny"] if row else None,
            "posledna_kontrola": _iso(row["posledna_kontrola"]) if row else None,
            "posledne_spojenie": _iso(row["posledne_spojenie"]) if row else None,
            "chyba": row["chyba"] if row else None,
        }

    outbox: dict[str, Any] = {}
    for peer in PEER_IDS:
        row = outbox_rows.get(peer)
        outbox[peer] = {
            "caka": int(row["caka"]) if row else 0,
            "odmietnute": int(row["odmietnute"]) if row else 0,
            "pokusy": int(row["pokusy"] or 0) if row else 0,
            "najstarsia_caka_od": _iso(row["najstarsia_caka_od"]) if row else None,
            "dalsi_pokus": _iso(row["dalsi_pokus"]) if row else None,
            "posledna_chyba": row["posledna_chyba"] if row else None,
        }

    return {
        "uzol": NODE_ID,
        "databaza": "ok",
        "worker_posledny_beh_pred_s": (
            round(float(worker["age"]), 1) if worker is not None else None
        ),
        "ostatne_uzly": peers,
        "outbox": outbox,
        "manifest": manifest,
    }


@router.get("/health")
def health_check():
    try:
        with get_connection() as conn:
            conn.execute("SELECT 1").fetchone()
    except psycopg.Error:
        raise HTTPException(
            status_code=503,
            detail="Spojenie s databázou zlyhalo.",
        )

    return {
        "stav": "ok",
        "uzol": NODE_ID,
        "databaza": "ok",
    }


@router.get("/manifest")
def get_manifest():
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            return build_manifest(cursor)


@router.get("/status")
def get_status():
    return build_status()


@router.get("/db")
def get_database_content():
    """Obsah databázy uzla – pre stavový panel."""
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """
                SELECT id, sklad_id, nazov, mnozstvo_kg, verzia, upravene, zmazane
                FROM materialy
                ORDER BY id
                """
            )
            materials = cursor.fetchall()

            cursor.execute(
                """
                SELECT id, material_id, typ, mnozstvo_kg, vysledna_verzia, vytvorene
                FROM pohyby
                ORDER BY id
                """
            )
            movements = cursor.fetchall()

            cursor.execute(
                """
                SELECT cielovy_uzol, material_id, verzia_materialu, stav,
                       pokusy, dalsi_pokus, posledna_chyba
                FROM outbox
                ORDER BY poradie
                """
            )
            outbox = cursor.fetchall()

    return {
        "uzol": NODE_ID,
        "materialy": materials,
        "pohyby": movements,
        "outbox": outbox,
    }
