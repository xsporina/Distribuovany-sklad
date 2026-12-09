"""Integrita: kontrolný súčet (SHA-256) replikovaných dát.

Odosielateľ aj príjemca prevedú dáta na rovnaký tvar (množstvo ako text
s dvoma desatinnými miestami, čas v UTC, zoradené kľúče) a z neho počítajú
súčet. Ak sa dáta cestou poškodia, súčty sa nezhodujú a príjemca operáciu
odmietne. Rovnaký súčet používa aj manifest uzla (/status).
"""

import hashlib
import json
from datetime import timezone
from decimal import Decimal


def material_payload(row) -> dict:
    return {
        "id": row["id"],
        "sklad_id": row["sklad_id"],
        "nazov": row["nazov"],
        "mnozstvo_kg": str(Decimal(row["mnozstvo_kg"]).quantize(Decimal("0.01"))),
        "verzia": int(row["verzia"]),
        "upravene": row["upravene"].astimezone(timezone.utc).isoformat(),
    }


def movement_payload(row) -> dict:
    return {
        "id": row["id"],
        "material_id": row["material_id"],
        "sklad_id": row["sklad_id"],
        "typ": row["typ"],
        "mnozstvo_kg": str(Decimal(row["mnozstvo_kg"]).quantize(Decimal("0.01"))),
        "vysledna_verzia": int(row["vysledna_verzia"]),
        "vytvorene": row["vytvorene"].astimezone(timezone.utc).isoformat(),
    }


def build_payload(material, movement=None, deleted=False) -> dict:
    """Jedna replikovaná operácia: zmena materiálu (príp. s pohybom) alebo zmazanie."""
    return {
        "material": material_payload(material),
        "pohyb": movement_payload(movement) if movement is not None else None,
        "zmazanie": deleted,
    }


def checksum(data) -> str:
    text = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
