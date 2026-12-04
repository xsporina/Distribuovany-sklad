from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field


class MaterialCreate(BaseModel):
    nazov: str = Field(min_length=1, max_length=100)


class MaterialUpdate(BaseModel):
    nazov: str = Field(min_length=1, max_length=100)


class MaterialMovement(BaseModel):
    typ: Literal["prijem", "vydaj"]
    mnozstvo_kg: Decimal = Field(
        gt=0,
        max_digits=14,
        decimal_places=2,
    )


class MaterialState(BaseModel):
    id: str = Field(min_length=1, max_length=50)
    sklad_id: str = Field(min_length=1)
    nazov: str = Field(min_length=1, max_length=100)
    mnozstvo_kg: Decimal = Field(
        ge=0,
        max_digits=14,
        decimal_places=2,
    )
    verzia: int = Field(ge=1)
    upravene: AwareDatetime


class MovementState(BaseModel):
    id: str = Field(min_length=1, max_length=50)
    material_id: str = Field(min_length=1, max_length=50)
    sklad_id: str = Field(min_length=1)
    typ: Literal["prijem", "vydaj"]
    mnozstvo_kg: Decimal = Field(
        gt=0,
        max_digits=14,
        decimal_places=2,
    )
    vysledna_verzia: int = Field(ge=1)
    vytvorene: AwareDatetime


class SyncPayload(BaseModel):
    material: MaterialState
    pohyb: MovementState | None = None
    zmazanie: bool = False


class SyncToggle(BaseModel):
    zapnuta: bool


class SyncOperation(BaseModel):
    operacia_id: UUID
    zdrojovy_uzol: str = Field(min_length=1)
    kontrolny_sucet: str = Field(pattern=r"^[0-9a-f]{64}$")
    data: SyncPayload
