"""API routes for Home Assistant select entities bound to a printer."""

import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.auth import (
    RequestPrinterScope,
    RequirePermissionIfAuthEnabled,
    RequirePrinterPermissionIfAuthEnabled,
)
from backend.app.core.database import get_db
from backend.app.core.permissions import Permission
from backend.app.core.printer_scope import PrinterScope
from backend.app.models.printer import Printer
from backend.app.models.printer_ha_select import PrinterHASelect
from backend.app.models.user import User
from backend.app.schemas.printer_ha_select import (
    HASelectEntity,
    PrinterHASelectChooseRequest,
    PrinterHASelectCreate,
    PrinterHASelectResponse,
    PrinterHASelectState,
    PrinterHASelectUpdate,
)
from backend.app.services.ha_select_manager import ha_select_manager
from backend.app.services.homeassistant import homeassistant_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ha-selects", tags=["ha-selects"])

Surface = Literal["card", "camera"]

# Reuse the smart-plug permissions (matching ha_sensors.py) so existing custom
# roles that manage or control Home Assistant entities keep working seamlessly.
_READ = RequirePermissionIfAuthEnabled(Permission.SMART_PLUGS_READ)
_CREATE = RequirePermissionIfAuthEnabled(Permission.SMART_PLUGS_CREATE)
_UPDATE = RequirePermissionIfAuthEnabled(Permission.SMART_PLUGS_UPDATE)
_DELETE = RequirePermissionIfAuthEnabled(Permission.SMART_PLUGS_DELETE)
_CONTROL = RequirePermissionIfAuthEnabled(Permission.SMART_PLUGS_CONTROL)

_HA_NOT_CONFIGURED = (
    "Home Assistant not configured. Please set HA URL and token in Settings → Network → Home Assistant."
)


async def _refresh_quietly(item: PrinterHASelect, db: AsyncSession) -> PrinterHASelect | PrinterHASelectResponse:
    """Take a first reading without failing the create/update that preceded it."""
    fallback = PrinterHASelectResponse.model_validate(item)
    try:
        await ha_select_manager.refresh_one(db, item)
        return item
    except Exception as e:
        logger.warning("Could not read %s right after saving it: %s", fallback.entity_id, e)
        try:
            await db.rollback()
        except Exception as rollback_err:
            logger.warning(
                "Failed to roll back session after refresh error for %s: %s", fallback.entity_id, rollback_err
            )
        return fallback


async def _load_select(db: AsyncSession, select_id: int, printer_scope: PrinterScope) -> PrinterHASelect:
    """Return the select row if its printer is in scope, otherwise 404."""
    item = await db.get(PrinterHASelect, select_id)
    if not item or not printer_scope.allows(item.printer_id):
        raise HTTPException(404, "Select not found")
    return item


async def _visible_selects(
    db: AsyncSession,
    printer_clause,
    surface: Surface | None = None,
) -> list[PrinterHASelect]:
    """Selects matching *printer_clause*, optionally filtered to a UI surface."""
    query = select(PrinterHASelect).where(printer_clause)
    if surface == "card":
        query = query.where(PrinterHASelect.show_on_printer_card.is_(True))
    elif surface == "camera":
        query = query.where(PrinterHASelect.show_in_camera_view.is_(True))
    result = await db.execute(query.order_by(PrinterHASelect.sort_order, PrinterHASelect.id))
    return list(result.scalars().all())


def _state(item: PrinterHASelect) -> PrinterHASelectState:
    """A select's live state from the poller cache, else its last persisted state."""
    cached = ha_select_manager.get_reading(item.id)
    if cached is not None:
        options = list(cached.options)
        state = cached.state
        reachable = cached.reachable
    else:
        raw_options = item.last_options if isinstance(item.last_options, list) else []
        options = [opt for opt in raw_options if isinstance(opt, str)]
        state = item.last_state
        reachable = False
    return PrinterHASelectState(
        id=item.id,
        name=item.name,
        entity_id=item.entity_id,
        state=state,
        options=options,
        reachable=reachable,
        show_on_printer_card=item.show_on_printer_card,
        show_in_camera_view=item.show_in_camera_view,
        last_changed=item.last_changed,
    )


@router.get("/", response_model=list[PrinterHASelectResponse])
async def list_ha_selects(
    printer_id: int | None = None,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User | None = _READ,
    printer_scope: PrinterScope = RequestPrinterScope,
):
    """List configured select entities, grouped by printer in display order."""
    query = select(PrinterHASelect)
    if (scope_clause := printer_scope.where(PrinterHASelect.printer_id)) is not None:
        query = query.where(scope_clause)
    if printer_id is not None:
        query = query.where(PrinterHASelect.printer_id == printer_id)
    result = await db.execute(
        query.order_by(PrinterHASelect.printer_id, PrinterHASelect.sort_order, PrinterHASelect.id)
    )
    return list(result.scalars().all())


# Must precede /{select_id} so "entities" is not parsed as an integer id.
@router.get("/entities", response_model=list[HASelectEntity])
async def list_bindable_select_entities(
    search: str | None = None,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User | None = _READ,
):
    """List ``select.*`` and ``input_select.*`` entities from Home Assistant."""
    from backend.app.api.routes.settings import get_homeassistant_settings

    ha_settings = await get_homeassistant_settings(db)
    if not ha_settings["ha_url"] or not ha_settings["ha_token"]:
        raise HTTPException(400, _HA_NOT_CONFIGURED)

    entities = await homeassistant_service.list_select_entities(ha_settings["ha_url"], ha_settings["ha_token"], search)
    return [HASelectEntity(**e) for e in entities]


@router.get("/by-printer/{printer_id}/states", response_model=list[PrinterHASelectState])
async def get_printer_select_states(
    printer_id: int,
    surface: Surface | None = None,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User | None = RequirePrinterPermissionIfAuthEnabled(Permission.SMART_PLUGS_READ),
):
    """Live state of a printer's select entities from the poller cache."""
    items = await _visible_selects(db, PrinterHASelect.printer_id == printer_id, surface=surface)
    return [_state(item) for item in items]


@router.post("/", response_model=PrinterHASelectResponse)
async def create_ha_select(
    data: PrinterHASelectCreate,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User | None = _CREATE,
    printer_scope: PrinterScope = RequestPrinterScope,
):
    """Bind a Home Assistant select entity to a printer."""
    printer_scope.ensure(data.printer_id)
    printer = await db.get(Printer, data.printer_id)
    if not printer:
        raise HTTPException(404, "Printer not found")

    existing = await db.execute(
        select(PrinterHASelect).where(
            PrinterHASelect.printer_id == data.printer_id,
            PrinterHASelect.entity_id == data.entity_id,
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(400, f"{data.entity_id} is already bound to this printer")

    item = PrinterHASelect(**data.model_dump())
    entity_id = item.entity_id
    db.add(item)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(400, f"{entity_id} is already bound to this printer") from None
    await db.refresh(item)
    logger.info("Bound HA select %s to printer %s as '%s'", item.entity_id, item.printer_id, item.name)

    return await _refresh_quietly(item, db)


@router.get("/{select_id}", response_model=PrinterHASelectResponse)
async def get_ha_select(
    select_id: int,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User | None = _READ,
    printer_scope: PrinterScope = RequestPrinterScope,
):
    return await _load_select(db, select_id, printer_scope)


@router.patch("/{select_id}", response_model=PrinterHASelectResponse)
async def update_ha_select(
    select_id: int,
    data: PrinterHASelectUpdate,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User | None = _UPDATE,
    printer_scope: PrinterScope = RequestPrinterScope,
):
    item = await _load_select(db, select_id, printer_scope)
    updates = data.model_dump(exclude_unset=True)

    new_entity = updates.get("entity_id")
    entity_changed = bool(new_entity and new_entity != item.entity_id)
    if entity_changed:
        clash = await db.execute(
            select(PrinterHASelect).where(
                PrinterHASelect.printer_id == item.printer_id,
                PrinterHASelect.entity_id == new_entity,
                PrinterHASelect.id != item.id,
            )
        )
        if clash.scalar_one_or_none():
            raise HTTPException(400, f"{new_entity} is already bound to this printer")

    for field, value in updates.items():
        setattr(item, field, value)

    if entity_changed:
        item.last_state = None
        item.last_options = None
        item.last_changed = None

    entity_id = item.entity_id
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(400, f"{entity_id} is already bound to this printer") from None
    await db.refresh(item)

    if entity_changed:
        ha_select_manager.forget(item.id)
        return await _refresh_quietly(item, db)
    return item


@router.delete("/{select_id}")
async def delete_ha_select(
    select_id: int,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User | None = _DELETE,
    printer_scope: PrinterScope = RequestPrinterScope,
):
    item = await _load_select(db, select_id, printer_scope)
    name = item.name
    await db.delete(item)
    await db.commit()
    ha_select_manager.forget(select_id)
    logger.info("Removed HA select '%s'", name)
    return {"message": f"Select '{name}' removed"}


@router.post("/{select_id}/select", response_model=PrinterHASelectState)
async def choose_ha_select_option(
    select_id: int,
    body: PrinterHASelectChooseRequest,
    db: AsyncSession = Depends(get_db, scope="function"),
    _: User | None = _CONTROL,
    printer_scope: PrinterScope = RequestPrinterScope,
):
    """Set the active option of a bound Home Assistant select entity."""
    item = await _load_select(db, select_id, printer_scope)
    if not await ha_select_manager.configure(db):
        raise HTTPException(400, _HA_NOT_CONFIGURED)

    reading = ha_select_manager.get_reading(item.id)
    if reading is None or not reading.reachable or body.option not in reading.options:
        reading = await ha_select_manager.refresh_one(db, item)

    if not reading.reachable:
        raise HTTPException(503, f"Home Assistant entity {item.entity_id} is unavailable")

    if body.option not in reading.options:
        raise HTTPException(422, f"Option '{body.option}' is not valid for {item.entity_id}")

    entity_id = item.entity_id
    if not await homeassistant_service.select_option(entity_id, body.option):
        raise HTTPException(503, f"Failed to set {entity_id} in Home Assistant")

    recorded = await ha_select_manager.record_selection(
        db, item, body.option, reading.options, expected_entity_id=entity_id
    )
    if recorded is None:
        current = await db.get(PrinterHASelect, select_id, populate_existing=True)
        if current is None:
            raise HTTPException(404, "Select not found")
        raise HTTPException(409, "Select entity was changed while applying option")
    return _state(item)
