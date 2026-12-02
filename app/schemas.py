from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field


class MaterialCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class MaterialUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class MaterialMovement(BaseModel):
    type: Literal["receipt", "issue"]
    quantity_kg: Decimal = Field(
        gt=0,
        max_digits=14,
        decimal_places=2,
    )


class MaterialState(BaseModel):
    id: str = Field(min_length=1, max_length=50)
    warehouse_id: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=100)
    quantity_kg: Decimal = Field(
        ge=0,
        max_digits=14,
        decimal_places=2,
    )
    version: int = Field(ge=1)
    modified_at: AwareDatetime
    deleted_at: AwareDatetime | None = None


class MovementState(BaseModel):
    id: str = Field(min_length=1, max_length=50)
    material_id: str = Field(min_length=1, max_length=50)
    warehouse_id: str = Field(min_length=1)
    type: Literal["receipt", "issue"]
    quantity_kg: Decimal = Field(
        gt=0,
        max_digits=14,
        decimal_places=2,
    )
    resulting_version: int = Field(ge=1)
    created_at: AwareDatetime


class SyncPayload(BaseModel):
    material: MaterialState
    movement: MovementState | None = None


class SyncOperation(BaseModel):
    operation_id: UUID
    source_node_id: str = Field(min_length=1)
    checksum: str = Field(pattern=r"^[0-9a-f]{64}$")
    payload: SyncPayload
