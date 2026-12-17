"""Schemas for Home Assistant select entities bound to a printer."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.app.schemas.not_null import IgnoresNullForRequiredColumns

# Matches _SELECT_DOMAINS in backend/app/services/homeassistant.py.
SELECT_ENTITY_PATTERN = r"^(select|input_select)\.[a-z0-9_]+$"


class PrinterHASelectBase(BaseModel):
    printer_id: int
    name: str = Field(..., min_length=1, max_length=100)
    # max_length matches String(255) so oversized entity ids fail with 422
    # rather than a PostgreSQL DataError 500.
    entity_id: str = Field(..., max_length=255, pattern=SELECT_ENTITY_PATTERN)
    show_on_printer_card: bool = True
    show_in_camera_view: bool = False
    sort_order: int = Field(default=0, ge=0, le=999)

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class PrinterHASelectCreate(PrinterHASelectBase):
    pass


class PrinterHASelectUpdate(IgnoresNullForRequiredColumns):
    """Partial update for a bound Home Assistant select entity."""

    __orm_table__ = "printer_ha_selects"

    name: str | None = Field(default=None, min_length=1, max_length=100)
    entity_id: str | None = Field(default=None, max_length=255, pattern=SELECT_ENTITY_PATTERN)
    show_on_printer_card: bool | None = None
    show_in_camera_view: bool | None = None
    sort_order: int | None = Field(default=None, ge=0, le=999)

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class PrinterHASelectResponse(PrinterHASelectBase):
    # Keep reads tolerant of legacy/unbounded SQLite rows, matching PrinterHASensorResponse.
    entity_id: str

    id: int
    last_state: str | None = None
    last_options: list[str] | None = None
    last_changed: datetime | None = None
    last_checked: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class PrinterHASelectState(BaseModel):
    """One select entity's live state and options for the printer card or camera toolbar."""

    id: int
    name: str
    entity_id: str
    state: str | None = None
    options: list[str] = Field(default_factory=list)
    reachable: bool = True
    show_on_printer_card: bool = True
    show_in_camera_view: bool = False
    last_changed: datetime | None = None


class PrinterHASelectChooseRequest(BaseModel):
    """Option to activate on a bound select entity (exact casing preserved)."""

    option: str


class HASelectEntity(BaseModel):
    """A bindable ``select.*`` or ``input_select.*`` entity offered by the picker."""

    entity_id: str
    friendly_name: str
    state: str | None = None
    domain: str
    options: list[str] = Field(default_factory=list)
