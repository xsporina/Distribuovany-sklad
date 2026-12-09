"""Synchronizácia:
  POST /sync/materials – príjem replikovanej zmeny od iného uzla,
  PUT  /sync/stav      – zapnutie / vypnutie synchronizácie (prepínač v paneli).

Príjem je idempotentný – tá istá operácia doručená dvakrát (alebo staršia
verzia doručená po novšej) nič nepokazí:
  * materiál sa prepíše iba novšou verziou (WHERE verzia < nová verzia),
  * pohyb sa vloží iba ak ešte neexistuje (ON CONFLICT DO NOTHING),
  * zmazanie už zmazaného materiálu nič neurobí.
"""

from fastapi import APIRouter, HTTPException

from backend.api.schemas import SyncOperation, SyncToggle
from backend.config import NODE_ID
from backend.db.connection import get_connection
from backend.node_sync.payload import build_payload, checksum

router = APIRouter()


@router.post("/sync/materials")
def receive_sync(operation: SyncOperation):
    # Vypnutá synchronizácia = uzol nič neprijíma (odosielateľ to skúsi neskôr).
    with get_connection() as connection:
        enabled = connection.execute("SELECT synchronizacia_zapnuta FROM stav_uzla").fetchone()[0]
    if not enabled:
        raise HTTPException(status_code=503, detail=f"Synchronizácia na uzle {NODE_ID} je vypnutá.")
    
    material = operation.data.material
    movement = operation.data.pohyb

    # 1. Integrita – dáta sa cestou nesmeli zmeniť.
    payload = build_payload(
        material.model_dump(),
        movement.model_dump() if movement else None,
        operation.data.zmazanie,
    )
    if checksum(payload) != operation.kontrolny_sucet:
        raise HTTPException(status_code=422, detail="Kontrolný súčet nesedí.")

    # 2. Konflikty – materiál smie meniť iba jeho vlastník.
    if material.sklad_id != operation.zdrojovy_uzol:
        raise HTTPException(status_code=409, detail="Uzol môže replikovať iba svoje materiály.")

    with get_connection() as connection:
        if operation.data.zmazanie:
            changed = connection.execute(
                "DELETE FROM materialy WHERE id = %s", (material.id,)
            ).rowcount
        else:
            changed = connection.execute(
                """
                INSERT INTO materialy (id, sklad_id, nazov, mnozstvo_kg, verzia, upravene)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE
                SET nazov = EXCLUDED.nazov,
                    mnozstvo_kg = EXCLUDED.mnozstvo_kg,
                    verzia = EXCLUDED.verzia,
                    upravene = EXCLUDED.upravene
                WHERE materialy.verzia < EXCLUDED.verzia
                """,
                (material.id, material.sklad_id, material.nazov,
                 material.mnozstvo_kg, material.verzia, material.upravene),
            ).rowcount

            if movement is not None:
                changed += connection.execute(
                    """
                    INSERT INTO pohyby (id, material_id, sklad_id, typ,
                                        mnozstvo_kg, vysledna_verzia, vytvorene)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO NOTHING
                    """,
                    (movement.id, movement.material_id, movement.sklad_id, movement.typ,
                     movement.mnozstvo_kg, movement.vysledna_verzia, movement.vytvorene),
                ).rowcount

    # „uz_aktualna“ = duplicitné / staršie doručenie, nič sa nezmenilo.
    return {
        "operacia_id": str(operation.operacia_id),
        "uzol": NODE_ID,
        "stav": "aplikovana" if changed else "uz_aktualna",
    }


@router.put("/sync/stav")
def set_sync(toggle: SyncToggle):
    with get_connection() as connection:
        connection.execute(
            "UPDATE stav_uzla SET synchronizacia_zapnuta = %s WHERE id = 1", (toggle.zapnuta,)
        )
    return {"uzol": NODE_ID, "zapnuta": toggle.zapnuta}
