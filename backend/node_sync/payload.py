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
        "sklad_id": row["sklad_id"],
        "nazov": row["nazov"],
        "mnozstvo_kg": _quantity(row["mnozstvo_kg"]),
        "verzia": int(row["verzia"]),
        "upravene": _timestamp(row["upravene"]),
    }


def movement_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "material_id": row["material_id"],
        "sklad_id": row["sklad_id"],
        "typ": row["typ"],
        "mnozstvo_kg": _quantity(row["mnozstvo_kg"]),
        "vysledna_verzia": int(row["vysledna_verzia"]),
        "vytvorene": _timestamp(row["vytvorene"]),
    }


def build_payload(
    material: Mapping[str, Any],
    movement: Mapping[str, Any] | None = None,
    deleted: bool = False,
) -> dict[str, Any]:
    """Zmena materiálu (s pohybom alebo bez neho), alebo jeho zmazanie."""
    return {
        "material": material_payload(material),
        "pohyb": movement_payload(movement) if movement is not None else None,
        "zmazanie": deleted,
    }


def checksum(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
