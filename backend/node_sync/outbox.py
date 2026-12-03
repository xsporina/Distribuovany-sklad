from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from psycopg import Cursor
from psycopg.types.json import Jsonb

from backend.config import PEER_IDS
from backend.node_sync.payload import build_payload, checksum


def enqueue_material_change(
    cursor: Cursor[Any],
    material: Mapping[str, Any],
    movement: Mapping[str, Any] | None = None,
    deleted: bool = False,
) -> None:
    """Zapíše zmenu do outboxu v tej istej transakcii ako samotnú zmenu."""
    payload = build_payload(material, movement, deleted)
    payload_checksum = checksum(payload)
    operation_id = uuid4()

    for target in PEER_IDS:
        cursor.execute(
            """
            INSERT INTO outbox (
                operacia_id,
                cielovy_uzol,
                material_id,
                verzia_materialu,
                data,
                kontrolny_sucet
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                operation_id,
                target,
                material["id"],
                material["verzia"],
                Jsonb(payload),
                payload_checksum,
            ),
        )
