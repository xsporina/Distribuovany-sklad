"""Endpointy na prácu s materiálmi: vytvorenie, zoznam, premenovanie,
pohyb (príjem / výdaj) a zmazanie.

Každá zmena sa v tej istej transakcii zapíše aj do outboxu
(enqueue_material_change) – odtiaľ ju worker pošle ostatným uzlom.
Uzol preto funguje aj počas výpadku siete: zmena sa uloží lokálne
a odošle sa, keď bude spojenie späť.
"""

from fastapi import APIRouter, HTTPException
from psycopg.rows import dict_row

from backend.api.schemas import MaterialCreate, MaterialMovement, MaterialUpdate
from backend.config import NODE_ID
from backend.db.connection import get_connection
from backend.db.logs import setup_logging
from backend.node_sync.outbox import enqueue_material_change

router = APIRouter()

# Zmeny dát sa zapisujú do tabuľky logy (backend/db/logs.py).
log = setup_logging("app")


def lock_own_material(cursor, material_id: str) -> dict:
    """Uzamkne materiál na úpravu. Upravovať ho smie iba uzol, ktorý ho vlastní –
    vďaka tomu nemôžu vzniknúť konflikty dvoch súčasných úprav na rôznych uzloch."""
    cursor.execute("SELECT * FROM materialy WHERE id = %s FOR UPDATE", (material_id,))
    material = cursor.fetchone()
    if material is None:
        raise HTTPException(status_code=404, detail="Materiál neexistuje.")
    if material["sklad_id"] != NODE_ID:
        raise HTTPException(
            status_code=403,
            detail=f"Materiál patrí skladu {material['sklad_id']}, upravovať ho môže iba on.",
        )
    return material


@router.get("/materials")
def get_materials():
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SELECT * FROM materialy ORDER BY id")
            return cursor.fetchall()


@router.post("/materials", status_code=201)
def create_material(material: MaterialCreate):
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            # Jedinečné ID v celom systéme: predpona uzla + poradové číslo.
            cursor.execute("SELECT nextval('materialy_id_seq') AS n")
            material_id = f"{NODE_ID}-MAT-{cursor.fetchone()['n']}"

            cursor.execute(
                "INSERT INTO materialy (id, sklad_id, nazov) VALUES (%s, %s, %s) RETURNING *",
                (material_id, NODE_ID, material.nazov),
            )
            created = cursor.fetchone()
            enqueue_material_change(cursor, created)

    log.info("%s pridaný materiál „%s“", material_id, material.nazov)
    return created


@router.patch("/materials/{material_id}")
def update_material(material_id: str, update: MaterialUpdate):
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            old = lock_own_material(cursor, material_id)
            cursor.execute(
                """
                UPDATE materialy
                SET nazov = %s, verzia = verzia + 1, upravene = CURRENT_TIMESTAMP
                WHERE id = %s
                RETURNING *
                """,
                (update.nazov, material_id),
            )
            updated = cursor.fetchone()
            enqueue_material_change(cursor, updated)

    log.info("%s premenovaný z „%s“ na „%s“", material_id, old["nazov"], update.nazov)
    return updated


@router.post("/materials/{material_id}/movement")
def move_material(material_id: str, movement: MaterialMovement):
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            material = lock_own_material(cursor, material_id)

            change = movement.mnozstvo_kg if movement.typ == "prijem" else -movement.mnozstvo_kg
            new_quantity = material["mnozstvo_kg"] + change
            if new_quantity < 0:
                raise HTTPException(status_code=409, detail="Nedostatok materiálu na sklade.")

            cursor.execute(
                """
                UPDATE materialy
                SET mnozstvo_kg = %s, verzia = verzia + 1, upravene = CURRENT_TIMESTAMP
                WHERE id = %s
                RETURNING *
                """,
                (new_quantity, material_id),
            )
            updated = cursor.fetchone()

            cursor.execute("SELECT nextval('pohyby_id_seq') AS n")
            movement_id = f"{NODE_ID}-POH-{cursor.fetchone()['n']}"
            cursor.execute(
                """
                INSERT INTO pohyby (id, material_id, sklad_id, typ, mnozstvo_kg, vysledna_verzia)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING *
                """,
                (movement_id, material_id, NODE_ID, movement.typ,
                 movement.mnozstvo_kg, updated["verzia"]),
            )
            recorded = cursor.fetchone()
            enqueue_material_change(cursor, updated, recorded)

    log.info("%s %s %s kg, na sklade %s kg",
             material_id, movement.typ, movement.mnozstvo_kg, new_quantity)
    return {"material": updated, "pohyb": recorded}


@router.delete("/materials/{material_id}")
def delete_material(material_id: str):
    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            material = lock_own_material(cursor, material_id)
            # Zmaže materiál aj jeho pohyby (ON DELETE CASCADE).
            cursor.execute("DELETE FROM materialy WHERE id = %s", (material_id,))
            enqueue_material_change(cursor, material, deleted=True)

    log.info("%s zmazaný materiál „%s“", material_id, material["nazov"])
    return material
