import os
from decimal import Decimal
from typing import Any, LiteralString, cast

import psycopg
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from psycopg import Cursor
from psycopg.rows import dict_row

from app.database import get_connection
from app.outbox import enqueue_material_change
from app.payload import checksum, material_payload, movement_payload
from app.schemas import (
    MaterialCreate,
    MaterialMovement,
    MaterialUpdate,
    SyncOperation,
)
from app.sync import sync_outbox

NODE_ID = os.environ["NODE_ID"]
MAX_QUANTITY_KG = Decimal("999999999999.99")

with open("/app/materials.sql", encoding="utf-8-sig") as sql_file:
    with get_connection() as connection:
        connection.execute(cast(LiteralString, sql_file.read()))

app = FastAPI()


def _fetch_one(cursor: Cursor[Any]) -> dict[str, Any]:
    row = cursor.fetchone()
    if row is None:
        raise HTTPException(
            status_code=500,
            detail="Databáza nevrátila očakávaný záznam.",
        )
    return row


def _lock_own_material(cursor: Cursor[Any], material_id: str) -> dict[str, Any]:
    """Uzamkne materiál na úpravu; upravovať ho smie iba sklad, ktorý ho vlastní."""
    cursor.execute(
        "SELECT * FROM materials WHERE id = %s FOR UPDATE",
        (material_id,),
    )
    material = cursor.fetchone()

    if material is None:
        raise HTTPException(status_code=404, detail="Materiál neexistuje.")

    if material["warehouse_id"] != NODE_ID:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Materiál patrí skladu {material['warehouse_id']}, "
                "upravovať ho môže iba jeho vlastník."
            ),
        )

    return material


def _ensure_not_deleted(material: dict[str, Any]) -> None:
    if material["deleted_at"] is not None:
        raise HTTPException(status_code=409, detail="Materiál je vymazaný.")


@app.get("/health")
def health_check():
    try:
        with get_connection() as conn:
            conn.execute("SELECT 1").fetchone()
    except psycopg.Error:
        raise HTTPException(
            status_code=503,
            detail="Database connection failed",
        )

    return {
        "status": "ok",
        "node_id": NODE_ID,
        "database": "ok",
    }


@app.post("/materials", status_code=201)
def create_material(material: MaterialCreate):
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT nextval('material_id_seq') AS number")
            material_id = f"{NODE_ID}-MAT-{_fetch_one(cursor)['number']}"

            cursor.execute(
                """
                INSERT INTO materials (id, warehouse_id, name)
                VALUES (%s, %s, %s)
                RETURNING *
                """,
                (material_id, NODE_ID, material.name),
            )
            created = _fetch_one(cursor)

            enqueue_material_change(cursor, created)

    return created


@app.get("/materials")
def get_materials(include_deleted: bool = False):
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """
                SELECT *
                FROM materials
                WHERE %s OR deleted_at IS NULL
                ORDER BY id
                """,
                (include_deleted,),
            )
            return cursor.fetchall()


@app.get("/materials/{material_id}/movements")
def get_material_movements(material_id: str):
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """
                SELECT *
                FROM movements
                WHERE material_id = %s
                ORDER BY resulting_version
                """,
                (material_id,),
            )
            return cursor.fetchall()


@app.patch("/materials/{material_id}")
def update_material(material_id: str, update: MaterialUpdate):
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            material = _lock_own_material(cursor, material_id)
            _ensure_not_deleted(material)

            # Rovnaký názov = žiadna zmena, nová verzia nevznikne.
            if material["name"] == update.name:
                return material

            cursor.execute(
                """
                UPDATE materials
                SET name = %s,
                    version = version + 1,
                    modified_at = CURRENT_TIMESTAMP
                WHERE id = %s
                RETURNING *
                """,
                (update.name, material_id),
            )
            updated = _fetch_one(cursor)

            enqueue_material_change(cursor, updated)

    return updated


@app.post("/materials/{material_id}/movement")
def move_material(material_id: str, movement: MaterialMovement):
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            material = _lock_own_material(cursor, material_id)
            _ensure_not_deleted(material)

            if movement.type == "receipt":
                new_quantity = material["quantity_kg"] + movement.quantity_kg
            else:
                new_quantity = material["quantity_kg"] - movement.quantity_kg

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
                UPDATE materials
                SET quantity_kg = %s,
                    version = version + 1,
                    modified_at = CURRENT_TIMESTAMP
                WHERE id = %s
                RETURNING *
                """,
                (new_quantity, material_id),
            )
            updated = _fetch_one(cursor)

            cursor.execute("SELECT nextval('movement_id_seq') AS number")
            movement_id = f"{NODE_ID}-MOV-{_fetch_one(cursor)['number']}"

            cursor.execute(
                """
                INSERT INTO movements (
                    id, material_id, warehouse_id,
                    type, quantity_kg, resulting_version
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                (
                    movement_id,
                    material_id,
                    NODE_ID,
                    movement.type,
                    movement.quantity_kg,
                    updated["version"],
                ),
            )
            recorded = _fetch_one(cursor)

            enqueue_material_change(cursor, updated, recorded)

    return {"material": updated, "movement": recorded}


@app.delete("/materials/{material_id}")
def delete_material(material_id: str):
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            material = _lock_own_material(cursor, material_id)

            # Opakované vymazanie je idempotentné – nevznikne nová verzia.
            if material["deleted_at"] is not None:
                return material

            cursor.execute(
                """
                UPDATE materials
                SET deleted_at = CURRENT_TIMESTAMP,
                    version = version + 1,
                    modified_at = CURRENT_TIMESTAMP
                WHERE id = %s
                RETURNING *
                """,
                (material_id,),
            )
            deleted = _fetch_one(cursor)

            enqueue_material_change(cursor, deleted)

    return deleted


@app.post("/sync/materials")
def receive_sync(operation: SyncOperation):
    material = operation.payload.material
    movement = operation.payload.movement

    if operation.source_node_id == NODE_ID:
        raise HTTPException(
            status_code=409,
            detail="Uzol nemôže synchronizovať sám so sebou.",
        )

    # Replikovať smie iba vlastník – cudzí uzol nemôže prepísať materiál
    # tohto ani iného skladu.
    if material.warehouse_id != operation.source_node_id:
        raise HTTPException(
            status_code=409,
            detail="Uzol môže replikovať iba materiály, ktoré vlastní.",
        )

    if movement is not None and (
        movement.material_id != material.id
        or movement.warehouse_id != material.warehouse_id
    ):
        raise HTTPException(
            status_code=422,
            detail="Pohyb nepatrí k replikovanému materiálu.",
        )

    incoming_material = material_payload(material.model_dump())
    incoming_movement = (
        movement_payload(movement.model_dump()) if movement is not None else None
    )

    if (
        checksum({"material": incoming_material, "movement": incoming_movement})
        != operation.checksum
    ):
        raise HTTPException(
            status_code=422,
            detail="Kontrolný súčet nesedí – dáta sa pri prenose poškodili.",
        )

    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            # Novšia verzia prepíše staršiu; staršia alebo rovnaká sa ignoruje.
            # Vďaka tomu je príjem idempotentný a nezáleží na poradí doručenia.
            cursor.execute(
                """
                INSERT INTO materials (
                    id, warehouse_id, name,
                    quantity_kg, version, modified_at, deleted_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE
                SET name = EXCLUDED.name,
                    quantity_kg = EXCLUDED.quantity_kg,
                    version = EXCLUDED.version,
                    modified_at = EXCLUDED.modified_at,
                    deleted_at = EXCLUDED.deleted_at
                WHERE materials.warehouse_id = EXCLUDED.warehouse_id
                  AND materials.version < EXCLUDED.version
                RETURNING id
                """,
                (
                    material.id,
                    material.warehouse_id,
                    material.name,
                    material.quantity_kg,
                    material.version,
                    material.modified_at,
                    material.deleted_at,
                ),
            )
            material_applied = cursor.fetchone() is not None

            if not material_applied:
                cursor.execute(
                    "SELECT * FROM materials WHERE id = %s",
                    (material.id,),
                )
                current = _fetch_one(cursor)

                if current["warehouse_id"] != material.warehouse_id:
                    raise HTTPException(
                        status_code=409,
                        detail="Konflikt vlastníka materiálu.",
                    )

                if (
                    current["version"] == material.version
                    and material_payload(current) != incoming_material
                ):
                    raise HTTPException(
                        status_code=409,
                        detail="Rovnaká verzia materiálu má odlišný obsah.",
                    )

            movement_applied = False

            if movement is not None:
                cursor.execute(
                    """
                    INSERT INTO movements (
                        id, material_id, warehouse_id, type,
                        quantity_kg, resulting_version, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO NOTHING
                    RETURNING id
                    """,
                    (
                        movement.id,
                        movement.material_id,
                        movement.warehouse_id,
                        movement.type,
                        movement.quantity_kg,
                        movement.resulting_version,
                        movement.created_at,
                    ),
                )
                movement_applied = cursor.fetchone() is not None

                if not movement_applied:
                    cursor.execute(
                        "SELECT * FROM movements WHERE id = %s",
                        (movement.id,),
                    )
                    existing = _fetch_one(cursor)

                    if movement_payload(existing) != incoming_movement:
                        raise HTTPException(
                            status_code=409,
                            detail="Pohyb s rovnakým ID má odlišný obsah.",
                        )

    return {
        "operation_id": str(operation.operation_id),
        "status": (
            "applied"
            if material_applied or movement_applied
            else "already_up_to_date"
        ),
    }


@app.post("/sync/run")
def run_sync():
    result = sync_outbox(force=True)
    # Ak niektorý uzol nie je dostupný, synchronizácia bezpečne zlyhá:
    # operácie zostanú v outboxe a odošlú sa po obnovení spojenia.
    return JSONResponse(
        status_code=200 if result["ok"] else 503,
        content=result,
    )
