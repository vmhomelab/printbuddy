"""Hotend rack of an H3C / P3C, for slicing (#99, ported from upstream #3987).

The H3C is one extruder with nine hotends (the P3C seven), and a filament has
to land on a hotend of the type it needs: TPU 75A 2.85 mm prints only on the
TPU285 hotend. Sliced without the rack, Bambu Studio cuts the file for one
Standard hotend and the printer refuses it (HMS 0500-80D0).

The rack is read from the printer's live ``nozzle_rack`` state and sent to the
Bambu Studio sidecar as ``extruderNozzleCount`` / ``extruderNozzleVolumeType``
/ ``extruderNozzleDiameter``. Everything here fails open: a printer that is
offline, or a rack that cannot be read completely, yields ``None`` and the
slice goes on exactly as before.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.printer import Printer
from backend.app.services.printer_manager import printer_manager
from backend.app.utils.printer_models import model_rack_ams, normalize_printer_model, normalize_printer_model_id

logger = logging.getLogger(__name__)

# A hotend in its holder reports id 16 + its position; the one on the toolhead
# reports id 0 and its home position as ``addr_id``.
MOUNTED_NOZZLE_ID = 0
RACK_NOZZLE_ID_BASE = 16

# A rack hotend's type as Bambu Studio reads it from the printer: the second
# letter of the reported code, ``HT01`` being the TPU 2.85 mm hotend. Spelt as
# the CLI's ``extruder_nozzle_volume_type`` values.
_RACK_HOTEND_TYPES = {
    "S": "Standard",
    "H": "High Flow",
    "E": "High Flow",
    "U": "TPU High Flow",
    "T": "TPU285",
    "B": "E3D High Flow",
}

# The model names a rack printer is stored under (short name and model id).
_RACK_MODEL_ALIASES = {
    "H3C": ("H3C", "N10"),
    "N10": ("H3C", "N10"),
    "P3C": ("P3C", "N11"),
    "N11": ("P3C", "N11"),
}


@dataclass(frozen=True, slots=True)
class HotendRack:
    """The hotends of a rack printer, in rack order (index = home position)."""

    volume_types: tuple[str, ...]
    diameters: tuple[str, ...]


def rack_model(model: str | None) -> str | None:
    """The canonical rack model (``H3C``/``P3C``) for any spelling, else None.

    Chains ``normalize_printer_model`` and ``normalize_printer_model_id``:
    ``"Bambu Lab H3C"`` needs the first, the model id ``"N10"`` the second,
    and ``model_rack_ams`` itself only knows the short names.
    """
    if not model:
        return None
    short = normalize_printer_model(model) or model
    short = normalize_printer_model_id(short) or short
    if model_rack_ams(short) is None:
        return None
    return "H3C" if short.strip().upper() in _RACK_MODEL_ALIASES["H3C"] else "P3C"


def _rack_size(printer_json: str) -> int | None:
    """The hotends the printer profile's one extruder holds (``extruder_max_nozzle_count``)."""
    try:
        counts = json.loads(printer_json).get("extruder_max_nozzle_count")
    except (ValueError, TypeError, AttributeError):
        return None
    if not isinstance(counts, list) or len(counts) != 1:
        return None
    try:
        size = int(str(counts[0]))
    except ValueError:
        return None
    return size if size > 1 else None


def hotend_rack(status: object, size: int | None = None) -> HotendRack | None:
    """The rack's hotends from the printer's ``nozzle_rack``, or None.

    ``size`` is how many hotends the printer profile says the rack holds;
    without it, every position up to the highest the printer reports. None
    when a position is not listed or a hotend's type or diameter cannot be
    read: a rack described wrongly would put a filament on the wrong hotend.
    """
    by_position: dict[int, dict] = {}
    for entry in getattr(status, "nozzle_rack", None) or []:
        if not isinstance(entry, dict):
            continue
        nozzle_id = entry.get("id")
        addr_id = entry.get("addr_id")
        # bool is an int subclass; a stray ``True`` must not become position 1.
        if nozzle_id == MOUNTED_NOZZLE_ID and isinstance(addr_id, int) and not isinstance(addr_id, bool):
            by_position[addr_id] = entry
        elif isinstance(nozzle_id, int) and not isinstance(nozzle_id, bool) and nozzle_id >= RACK_NOZZLE_ID_BASE:
            by_position.setdefault(nozzle_id - RACK_NOZZLE_ID_BASE, entry)
    if size is None:
        size = max(by_position, default=-1) + 1
    if size < 2:
        return None
    types: list[str] = []
    diameters: list[str] = []
    for position in range(size):
        entry = by_position.get(position)
        if entry is None:
            return None
        code = str(entry.get("type") or "").strip().upper()
        volume_type = _RACK_HOTEND_TYPES.get(code[1:2])
        diameter = str(entry.get("diameter") or "").strip()
        if volume_type is None or not re.fullmatch(r"\d+(\.\d+)?", diameter) or float(diameter) <= 0:
            return None
        types.append(volume_type)
        diameters.append(diameter)
    return HotendRack(tuple(types), tuple(diameters))


async def auto_hotend_rack(
    db: AsyncSession,
    *,
    target_model: str | None,
    printer_json: str,
    allows: Callable[[int], bool],
) -> HotendRack | None:
    """The hotend rack of the first connected printer of the model, by name, the caller may use.

    Only for a rack model (H3C, P3C). The rack size comes from the printer
    profile when it says (a stock or cloud preset is often a stub), else from
    the printer. Never raises: anything that stops this leaves the slice as it was.
    """
    model = rack_model(target_model)
    if model is None:
        return None
    size = _rack_size(printer_json)
    try:
        aliases = [alias.lower() for alias in _RACK_MODEL_ALIASES[model]]
        query = (
            select(Printer)
            .where(func.lower(Printer.model).in_(aliases))
            .where(Printer.is_active == True)  # noqa: E712
            .order_by(Printer.name)
        )
        for printer in (await db.execute(query)).scalars().all():
            if not allows(printer.id):
                continue
            status = printer_manager.get_status(printer.id)
            if status is None or not status.connected:
                continue
            rack = hotend_rack(status, size)
            if rack is not None:
                logger.info(
                    "Hotend rack %s (diameters %s) from printer %s",
                    ",".join(rack.volume_types),
                    ",".join(rack.diameters),
                    printer.id,
                )
                return rack
    except Exception as exc:
        logger.warning("Hotend rack not read from the printers, slicing for one hotend: %s", exc)
    return None
