import os
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from psycopg import Cursor
from psycopg.types.json import Jsonb

from app.payload import build_payload, checksum


def peer_ids() -> list[str]:
    node_id = os.environ["NODE_ID"]
    return sorted(
        {
            peer.strip()
            for peer in os.environ["PEER_IDS"].split(",")
            if peer.strip() and peer.strip() != node_id
        }
    )


def enqueue_material_change(
    cursor: Cursor[Any],
    material: Mapping[str, Any],
    movement: Mapping[str, Any] | None = None,
) -> None:
    """Zapíše zmenu do outboxu v tej istej transakcii ako samotnú zmenu."""
    payload = build_payload(material, movement)
    payload_checksum = checksum(payload)
    operation_id = uuid4()

    for target in peer_ids():
        cursor.execute(
            """
            INSERT INTO outbox (
                operation_id,
                target_node_id,
                material_id,
                material_version,
                payload,
                checksum
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                operation_id,
                target,
                material["id"],
                material["version"],
                Jsonb(payload),
                payload_checksum,
            ),
        )
