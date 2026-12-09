"""Tvar dát, ktoré API prijíma (Pydantic ich automaticky skontroluje)."""

from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class MaterialCreate(BaseModel):
    nazov: str = Field(min_length=1, max_length=100)


class MaterialUpdate(BaseModel):
    nazov: str = Field(min_length=1, max_length=100)


class MaterialMovement(BaseModel):
    typ: Literal["prijem", "vydaj"]
    mnozstvo_kg: Decimal = Field(gt=0, max_digits=14, decimal_places=2)


# --- Replikácia medzi uzlami ---------------------------------------------

class MaterialState(BaseModel):
    id: str
    sklad_id: str
    nazov: str
    mnozstvo_kg: Decimal
    verzia: int
    upravene: datetime


class MovementState(BaseModel):
    id: str
    material_id: str
    sklad_id: str
    typ: Literal["prijem", "vydaj"]
    mnozstvo_kg: Decimal
    vysledna_verzia: int
    vytvorene: datetime


class SyncPayload(BaseModel):
    material: MaterialState
    pohyb: MovementState | None = None
    zmazanie: bool = False


class SyncOperation(BaseModel):
    operacia_id: UUID
    zdrojovy_uzol: str
    kontrolny_sucet: str
    data: SyncPayload


class SyncToggle(BaseModel):
    zapnuta: bool
