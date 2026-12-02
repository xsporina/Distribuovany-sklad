"""Kanonická podoba replikovaných dát a ich kontrolný súčet.

Odosielateľ aj príjemca prevedú dáta na rovnaký tvar (množstvo ako reťazec
s dvoma desatinnými miestami, časy v UTC, zoradené kľúče). Kontrolný súčet
preto nezávisí od toho, ako JSON cestou prečíta PostgreSQL alebo Pydantic.
"""

import hashlib
import json
from collections.abc import Mapping
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

_TWO_PLACES = Decimal("0.01")


def _quantity(value: Decimal) -> str:
    return str(Decimal(value).quantize(_TWO_PLACES))


def _timestamp(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat()


def material_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "warehouse_id": row["warehouse_id"],
        "name": row["name"],
        "quantity_kg": _quantity(row["quantity_kg"]),
        "version": int(row["version"]),
        "modified_at": _timestamp(row["modified_at"]),
        "deleted_at": _timestamp(row["deleted_at"]),
    }


def movement_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "material_id": row["material_id"],
        "warehouse_id": row["warehouse_id"],
        "type": row["type"],
        "quantity_kg": _quantity(row["quantity_kg"]),
        "resulting_version": int(row["resulting_version"]),
        "created_at": _timestamp(row["created_at"]),
    }


def build_payload(
    material: Mapping[str, Any],
    movement: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "material": material_payload(material),
        "movement": movement_payload(movement) if movement is not None else None,
    }


def checksum(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
