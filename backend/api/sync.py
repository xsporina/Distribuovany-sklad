"""Endpointy synchronizácie:
  POST /sync/materials – príjem zmeny od iného uzla,
  PUT  /sync/stav      – zapnutie / vypnutie synchronizácie (prepínač v paneli)."""

from fastapi import APIRouter, HTTPException
from psycopg.rows import dict_row

from backend.api.schemas import SyncOperation, SyncToggle
from backend.config import NODE_ID
from backend.db.connection import fetch_one, get_connection
from backend.node_sync.payload import checksum, material_payload, movement_payload

router = APIRouter()


@router.post("/sync/materials")
def receive_sync(operation: SyncOperation):
    """Prijme replikovanú zmenu od iného uzla."""
    material = operation.data.material
    movement = operation.data.pohyb

    if operation.zdrojovy_uzol == NODE_ID:
        raise HTTPException(
            status_code=409,
            detail="Uzol nemôže synchronizovať sám so sebou.",
        )

    # Replikovať smie iba vlastník – cudzí uzol nemôže prepísať materiál
    # tohto ani iného skladu.
    if material.sklad_id != operation.zdrojovy_uzol:
        raise HTTPException(
            status_code=409,
            detail="Uzol môže replikovať iba materiály, ktoré vlastní.",
        )

    if movement is not None and (
        movement.material_id != material.id
        or movement.sklad_id != material.sklad_id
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
        checksum(
            {
                "material": incoming_material,
                "pohyb": incoming_movement,
                "zmazanie": operation.data.zmazanie,
            }
        )
        != operation.kontrolny_sucet
    ):
        raise HTTPException(
            status_code=422,
            detail="Kontrolný súčet nesedí – dáta sa pri prenose poškodili.",
        )

    if operation.data.zmazanie:
        # Zmaže materiál aj jeho pohyby. Ak už neexistuje, zmazanie prišlo
        # opakovane – príjem je idempotentný. Staršia zmena ho znovu nevytvorí,
        # lebo outbox posiela operácie na každý uzol v poradí, v akom vznikli.
        with get_connection() as connection:
            deleted = connection.execute(
                "DELETE FROM materialy WHERE id = %s AND sklad_id = %s RETURNING id",
                (material.id, material.sklad_id),
            ).fetchone()
        return {
            "operacia_id": str(operation.operacia_id),
            "stav": "aplikovana" if deleted else "uz_aktualna",
        }

    with get_connection() as connection:
        with connection.cursor(row_factory=dict_row) as cursor:
            # Novšia verzia prepíše staršiu; staršia alebo rovnaká sa ignoruje.
            # Vďaka tomu je príjem idempotentný a nezáleží na poradí doručenia.
            cursor.execute(
                """
                INSERT INTO materialy (
                    id, sklad_id, nazov,
                    mnozstvo_kg, verzia, upravene
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE
                SET nazov = EXCLUDED.nazov,
                    mnozstvo_kg = EXCLUDED.mnozstvo_kg,
                    verzia = EXCLUDED.verzia,
                    upravene = EXCLUDED.upravene
                WHERE materialy.sklad_id = EXCLUDED.sklad_id
                  AND materialy.verzia < EXCLUDED.verzia
                RETURNING id
                """,
                (
                    material.id,
                    material.sklad_id,
                    material.nazov,
                    material.mnozstvo_kg,
                    material.verzia,
                    material.upravene,
                ),
            )
            material_applied = cursor.fetchone() is not None

            if not material_applied:
                cursor.execute(
                    "SELECT * FROM materialy WHERE id = %s",
                    (material.id,),
                )
                current = fetch_one(cursor)

                if current["sklad_id"] != material.sklad_id:
                    raise HTTPException(
                        status_code=409,
                        detail="Konflikt vlastníka materiálu.",
                    )

                if (
                    current["verzia"] == material.verzia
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
                    INSERT INTO pohyby (
                        id, material_id, sklad_id, typ,
                        mnozstvo_kg, vysledna_verzia, vytvorene
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO NOTHING
                    RETURNING id
                    """,
                    (
                        movement.id,
                        movement.material_id,
                        movement.sklad_id,
                        movement.typ,
                        movement.mnozstvo_kg,
                        movement.vysledna_verzia,
                        movement.vytvorene,
                    ),
                )
                movement_applied = cursor.fetchone() is not None

                if not movement_applied:
                    cursor.execute(
                        "SELECT * FROM pohyby WHERE id = %s",
                        (movement.id,),
                    )
                    existing = fetch_one(cursor)

                    if movement_payload(existing) != incoming_movement:
                        raise HTTPException(
                            status_code=409,
                            detail="Pohyb s rovnakým ID má odlišný obsah.",
                        )

    return {
        "operacia_id": str(operation.operacia_id),
        "stav": (
            "aplikovana"
            if material_applied or movement_applied
            else "uz_aktualna"
        ),
    }


@router.put("/sync/stav")
def set_sync(toggle: SyncToggle):
    """Zapne alebo vypne synchronizáciu tohto uzla. Kým je vypnutá, worker
    nič neodosiela ani nenapĺňa nový uzol a zmeny čakajú v outboxe;
    príjem zmien funguje ďalej."""
    with get_connection() as connection:
        connection.execute(
            "UPDATE stav_uzla SET synchronizacia_zapnuta = %s WHERE id = 1",
            (toggle.zapnuta,),
        )
    return {"uzol": NODE_ID, "zapnuta": toggle.zapnuta}
