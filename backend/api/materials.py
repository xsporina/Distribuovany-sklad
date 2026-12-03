"""Endpointy na prácu s materiálmi: vytvorenie, zoznam, premenovanie,
pohyb (príjem / výdaj) a zmazanie. Každá zmena sa zapíše aj do outboxu."""

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, HTTPException
from psycopg import Cursor
from psycopg.rows import dict_row

from backend.api.schemas import MaterialCreate, MaterialMovement, MaterialUpdate
from backend.config import NODE_ID
from backend.db.connection import fetch_one, get_connection
from backend.node_sync.outbox import enqueue_material_change

router = APIRouter()

MAX_QUANTITY_KG = Decimal("999999999999.99")


def _lock_own_material(cursor: Cursor[Any], material_id: str) -> dict[str, Any]:
    """Uzamkne materiál na úpravu; upravovať ho smie iba sklad, ktorý ho vlastní."""
    cursor.execute(
        "SELECT * FROM materialy WHERE id = %s FOR UPDATE",
        (material_id,),
    )
    material = cursor.fetchone()

    if material is None:
        raise HTTPException(status_code=404, detail="Materiál neexistuje.")

    if material["sklad_id"] != NODE_ID:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Materiál patrí skladu {material['sklad_id']}, "
                "upravovať ho môže iba jeho vlastník."
            ),
        )

    return material


def _ensure_not_deleted(material: dict[str, Any]) -> None:
    if material["zmazane"] is not None:
        raise HTTPException(status_code=409, detail="Materiál je vymazaný.")


@router.post("/materials", status_code=201)
def create_material(material: MaterialCreate):
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT nextval('materialy_id_seq') AS number")
            material_id = f"{NODE_ID}-MAT-{fetch_one(cursor)['number']}"

            cursor.execute(
                """
                INSERT INTO materialy (id, sklad_id, nazov)
                VALUES (%s, %s, %s)
                RETURNING *
                """,
                (material_id, NODE_ID, material.nazov),
            )
            created = fetch_one(cursor)

            enqueue_material_change(cursor, created)

    return created


@router.get("/materials")
def get_materials(include_deleted: bool = False):
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """
                SELECT *
                FROM materialy
                WHERE %s OR zmazane IS NULL
                ORDER BY id
                """,
                (include_deleted,),
            )
            return cursor.fetchall()


@router.get("/materials/{material_id}/movements")
def get_material_movements(material_id: str):
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """
                SELECT *
                FROM pohyby
                WHERE material_id = %s
                ORDER BY vysledna_verzia
                """,
                (material_id,),
            )
            return cursor.fetchall()


@router.patch("/materials/{material_id}")
def update_material(material_id: str, update: MaterialUpdate):
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            material = _lock_own_material(cursor, material_id)
            _ensure_not_deleted(material)

            # Rovnaký názov = žiadna zmena, nová verzia nevznikne.
            if material["nazov"] == update.nazov:
                return material

            cursor.execute(
                """
                UPDATE materialy
                SET nazov = %s,
                    verzia = verzia + 1,
                    upravene = CURRENT_TIMESTAMP
                WHERE id = %s
                RETURNING *
                """,
                (update.nazov, material_id),
            )
            updated = fetch_one(cursor)

            enqueue_material_change(cursor, updated)

    return updated


@router.post("/materials/{material_id}/movement")
def move_material(material_id: str, movement: MaterialMovement):
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            material = _lock_own_material(cursor, material_id)
            _ensure_not_deleted(material)

            if movement.typ == "prijem":
                new_quantity = material["mnozstvo_kg"] + movement.mnozstvo_kg
            else:
                new_quantity = material["mnozstvo_kg"] - movement.mnozstvo_kg

            if new_quantity < 0:
                raise HTTPException(
                    status_code=409,
                    detail="Nedostatok materiálu na sklade.",
                )

            if new_quantity > MAX_QUANTITY_KG:
                raise HTTPException(
                    status_code=409,
                    detail="Prekročená maximálna kapacita evidovaného množstva.",
                )

            cursor.execute(
                """
                UPDATE materialy
                SET mnozstvo_kg = %s,
                    verzia = verzia + 1,
                    upravene = CURRENT_TIMESTAMP
                WHERE id = %s
                RETURNING *
                """,
                (new_quantity, material_id),
            )
            updated = fetch_one(cursor)

            cursor.execute("SELECT nextval('pohyby_id_seq') AS number")
            movement_id = f"{NODE_ID}-POH-{fetch_one(cursor)['number']}"

            cursor.execute(
                """
                INSERT INTO pohyby (
                    id, material_id, sklad_id,
                    typ, mnozstvo_kg, vysledna_verzia
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                (
                    movement_id,
                    material_id,
                    NODE_ID,
                    movement.typ,
                    movement.mnozstvo_kg,
                    updated["verzia"],
                ),
            )
            recorded = fetch_one(cursor)

            enqueue_material_change(cursor, updated, recorded)

    return {"material": updated, "pohyb": recorded}


@router.delete("/materials/{material_id}")
def delete_material(material_id: str):
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            material = _lock_own_material(cursor, material_id)

            # Opakované vymazanie je idempotentné – nevznikne nová verzia.
            if material["zmazane"] is not None:
                return material

            cursor.execute(
                """
                UPDATE materialy
                SET zmazane = CURRENT_TIMESTAMP,
                    verzia = verzia + 1,
                    upravene = CURRENT_TIMESTAMP
                WHERE id = %s
                RETURNING *
                """,
                (material_id,),
            )
            deleted = fetch_one(cursor)

            enqueue_material_change(cursor, deleted)

    return deleted
