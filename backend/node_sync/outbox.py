"""Zápis zmeny do outboxu – trvalá evidencia neodoslaných operácií."""

from uuid import uuid4

from psycopg.types.json import Jsonb

from backend.config import PEER_IDS
from backend.node_sync.payload import build_payload, checksum


def enqueue_material_change(cursor, material, movement=None, deleted=False) -> None:
    """Zapíše zmenu do outboxu – pre každý ostatný uzol jeden riadok.
    Beží v tej istej transakcii ako samotná zmena: buď sa uloží oboje, alebo nič."""
    payload = build_payload(material, movement, deleted)
    payload_checksum = checksum(payload)
    operation_id = uuid4()  # rovnaké ID pre všetky cieľové uzly

    for target in PEER_IDS:
        cursor.execute(
            """
            INSERT INTO outbox (operacia_id, cielovy_uzol, material_id,
                                verzia_materialu, data, kontrolny_sucet)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (operation_id, target, material["id"], material["verzia"],
             Jsonb(payload), payload_checksum),
        )
