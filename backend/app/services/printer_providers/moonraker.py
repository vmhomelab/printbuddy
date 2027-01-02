from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin, urlparse, urlunparse

import httpx

from backend.app.services.bambu_mqtt import FilaSwitchState, NozzleInfo, PrintOptions
from backend.app.services.printer_providers._http_common import serialized_status_update
from backend.app.services.printer_providers.base import PrinterClientBase

logger = logging.getLogger(__name__)


@dataclass
class MoonrakerPrinterState:
    connected: bool = False
    state: str = "unknown"
    current_print: str | None = None
    subtask_name: str | None = None
    progress: float = 0.0
    remaining_time: int = 0
    layer_num: int = 0
    total_layers: int = 0
    temperatures: dict[str, Any] = field(default_factory=dict)
    raw_status: dict[str, Any] = field(default_factory=dict)
    raw_data: dict[str, Any] = field(default_factory=dict)
    gcode_file: str | None = None
    subtask_id: str | None = None
    hms_errors: list[Any] = field(default_factory=list)
    kprofiles: list[Any] = field(default_factory=list)
    sdcard: bool = False
    store_to_sdcard: bool = False
    timelapse: bool = False
    ipcam: bool = False
    wifi_signal: int | None = None
    wired_network: bool = False
    door_open: bool = False
    nozzles: list[Any] = field(default_factory=lambda: [NozzleInfo(), NozzleInfo()])
    nozzle_rack: list[dict[str, Any]] = field(default_factory=list)
    print_options: PrintOptions = field(default_factory=PrintOptions)
    stg_cur: int = -1
    stg: list[int] = field(default_factory=list)
    airduct_mode: int = 0
    speed_level: int = 2
    chamber_light: bool = False
    # Capability flags discovered from Moonraker objects (None/False = not present)
    chamber_light_supported: bool = False
    chamber_temp_supported: bool = False
    chamber_heater_supported: bool = False
    chamber_temp_max: float | None = None
    active_extruder: int = 0
    tray_now: int = 255
    ams_status_main: int = 0
    ams_status_sub: int = 0
    mc_print_sub_stage: int = 0
    ams_extruder_map: dict[str, int] = field(default_factory=dict)
    fila_switch: FilaSwitchState = field(default_factory=FilaSwitchState)
    last_ams_update: float = 0.0
    printable_objects: dict[str, str] = field(default_factory=dict)
    cooling_fan_speed: int | None = None
    big_fan1_speed: int | None = None
    big_fan2_speed: int | None = None
    heatbreak_fan_speed: int | None = None
    firmware_version: str | None = None
    developer_mode: bool | None = None


def _map_moonraker_state(raw_state: Any) -> str:
    """Map Klipper/Moonraker print states onto Printbuddy's existing status names."""
    state = str(raw_state or "").lower()
    return {
        "printing": "RUNNING",
        "paused": "PAUSE",
        "complete": "FINISH",
        "cancelled": "FAILED",
        "error": "FAILED",
        "standby": "IDLE",
        "ready": "IDLE",
    }.get(state, str(raw_state or "unknown"))


def _heater_temperature(values: dict[str, Any]) -> float:
    return float(values.get("temperature") or 0.0) if isinstance(values, dict) else 0.0


def _heater_target(values: dict[str, Any]) -> float:
    return float(values.get("target") or 0.0) if isinstance(values, dict) else 0.0


def _is_heating(values: dict[str, Any]) -> bool:
    current = _heater_temperature(values)
    target = _heater_target(values)
    return target > 0 and target - current > 1.0


def _moonraker_temperatures(status: dict[str, Any]) -> dict[str, Any]:
    """Normalize Moonraker heater objects to the temperature keys used by the UI."""
    extruder = status.get("extruder", {}) if isinstance(status, dict) else {}
    bed = status.get("heater_bed", {}) if isinstance(status, dict) else {}
    temps: dict[str, Any] = {
        "nozzle": _heater_temperature(extruder),
        "nozzle_target": _heater_target(extruder),
        "nozzle_heating": _is_heating(extruder),
        "bed": _heater_temperature(bed),
        "bed_target": _heater_target(bed),
        "bed_heating": _is_heating(bed),
    }

    for name, values in status.items():
        if isinstance(values, dict) and ("temperature" in values or "target" in values):
            temps[name] = values
    return temps


def _moonraker_fan_percent(values: Any) -> int | None:
    """Convert Moonraker fan speed values to a 0-100 percentage."""
    if not isinstance(values, dict) or "speed" not in values:
        return None
    try:
        speed = float(values.get("speed") or 0.0)
    except (TypeError, ValueError):
        return None
    percent = speed * 100 if speed <= 1.0 else speed
    return max(0, min(100, round(percent)))


def _safe_int(value: Any) -> int | None:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _safe_float(value: Any) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


_GENERIC_KLIPPER_EXTRUDER_RE = re.compile(r"^extruder(\d*)$")


def _moonraker_motion(status: dict[str, Any]) -> tuple[dict[str, float] | None, float | None]:
    """Return the toolhead position (``{"x", "y", "z"}``) and the active Z offset.

    ``gcode_move.gcode_position`` is the position in G-code coordinates, i.e. the
    value Mainsail/Fluidd show and the one manual jogs refer to. ``toolhead.position``
    is the fallback for firmware that does not expose ``gcode_move``. The Z offset
    (babystepping / ``SET_GCODE_OFFSET``) lives in ``gcode_move.homing_origin``.
    """
    gcode_move = status.get("gcode_move") if isinstance(status.get("gcode_move"), dict) else {}
    toolhead = status.get("toolhead") if isinstance(status.get("toolhead"), dict) else {}

    position: dict[str, float] | None = None
    for raw in (gcode_move.get("gcode_position"), toolhead.get("position")):
        if isinstance(raw, (list, tuple)) and len(raw) >= 3:
            values = [_safe_float(v) for v in raw[:3]]
            if all(v is not None for v in values):
                position = {axis: round(v, 3) for axis, v in zip(("x", "y", "z"), values, strict=True)}  # type: ignore[arg-type]
                break

    z_offset: float | None = None
    homing_origin = gcode_move.get("homing_origin")
    if isinstance(homing_origin, (list, tuple)) and len(homing_origin) >= 3:
        z = _safe_float(homing_origin[2])
        if z is not None:
            z_offset = round(z, 4)
    return position, z_offset


def _generic_moonraker_tool_slots(status: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize generic multi-tool Klipper state without replacing real feeders."""
    if not isinstance(status, dict) or any(key.startswith("filament_feed ") for key in status):
        return []
    extruders: list[tuple[int, str, dict[str, Any]]] = []
    for name, values in status.items():
        match = _GENERIC_KLIPPER_EXTRUDER_RE.fullmatch(name)
        if match and isinstance(values, dict):
            extruders.append((int(match.group(1) or 0), name, values))
    extruders.sort(key=lambda item: item[0])
    if len(extruders) < 2:
        return []
    toolhead = status.get("toolhead") if isinstance(status.get("toolhead"), dict) else {}
    active_extruder = toolhead.get("extruder")

    def sensor_state(*names: str) -> bool | None:
        for sensor_name in names:
            sensor = status.get(sensor_name)
            if isinstance(sensor, dict) and "filament_detected" in sensor:
                return bool(sensor["filament_detected"])
        return None

    return [
        {
            "id": index,
            "extruder": name,
            "nozzle_diameter": str(values.get("nozzle_diameter") or ""),
            "active": name == active_extruder,
            "filament_present": sensor_state(f"filament_switch_sensor filament{index}"),
            "docked": sensor_state(f"filament_switch_sensor docked{index}"),
            "path_present": sensor_state(f"filament_switch_sensor path_{index}", f"filament_switch_sensor path{index}"),
        }
        for index, name, values in extruders
    ]


def _list_value(values: Any, index: int, default: Any = None) -> Any:
    if isinstance(values, list) and 0 <= index < len(values):
        return values[index]
    return default


def _split_metadata_list(value: Any) -> list[str]:
    """Split Moonraker multi-extruder metadata (``"PLA;PETG"`` or a list) into items."""
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item or "").strip()]
    if isinstance(value, str):
        return [item.strip() for item in value.replace(",", ";").split(";") if item.strip()]
    return []


def _largest_moonraker_thumbnail(thumbnails: Any) -> str | None:
    """Return the ``relative_path`` of the largest thumbnail Moonraker extracted."""
    best_path: str | None = None
    best_area = -1
    for thumb in thumbnails if isinstance(thumbnails, list) else []:
        if not isinstance(thumb, dict):
            continue
        relative_path = str(thumb.get("relative_path") or "").strip()
        if not relative_path:
            continue
        area = (_safe_int(thumb.get("width")) or 0) * (_safe_int(thumb.get("height")) or 0)
        if area > best_area:
            best_area = area
            best_path = relative_path
    return best_path


def normalize_moonraker_file_metadata(meta: Any, filename: str | None = None) -> dict[str, Any]:
    """Map Moonraker ``/server/files/metadata`` to Printbuddy's canonical fields.

    Moonraker parses slicer comments from every uploaded G-code file
    (PrusaSlicer, SuperSlicer, OrcaSlicer, Cura, ...). Moonraker archives are
    G-code based, so this replaces the 3MF parsing Bambu archives get.
    ``filament_total`` is a length in millimetres and is kept as length; grams
    are only taken from the slicer's own ``filament_weight_total``.
    """
    if not isinstance(meta, dict) or not meta:
        return {}

    raw_filename = str(meta.get("filename") or filename or "").strip().lstrip("/")
    normalized: dict[str, Any] = {
        "source": "moonraker_file_metadata",
        "raw_filename": raw_filename,
        "raw_metadata": meta,
    }

    estimated_time = _safe_float(meta.get("estimated_time"))
    if estimated_time is not None and estimated_time > 0:
        normalized["print_time_seconds"] = int(estimated_time)

    layer_height = _safe_float(meta.get("layer_height"))
    if layer_height is not None and layer_height > 0:
        normalized["layer_height"] = layer_height
        layer_count = _safe_int(meta.get("layer_count"))
        object_height = _safe_float(meta.get("object_height"))
        if layer_count is not None and layer_count > 0:
            normalized["total_layers"] = layer_count
        elif object_height is not None and object_height > 0:
            normalized["total_layers"] = max(1, round(object_height / layer_height))

    filament_total = _safe_float(meta.get("filament_total"))
    if filament_total is not None and filament_total > 0:
        normalized["filament_total_mm"] = filament_total

    grams = _safe_float(meta.get("filament_weight_total"))
    if grams is not None and grams > 0:
        normalized["filament_used_grams"] = round(grams, 2)

    filament_types = _split_metadata_list(meta.get("filament_type"))
    if filament_types:
        normalized["filament_type"] = filament_types[0]
        if len(set(filament_types)) > 1:
            normalized["filament_types"] = filament_types

    filament_name = str(meta.get("filament_name") or "").strip()
    if filament_name:
        normalized["filament_name"] = filament_name

    colors = [
        color if color.startswith("#") else f"#{color}" for color in _split_metadata_list(meta.get("filament_colors"))
    ]
    if colors:
        normalized["filament_colors"] = colors

    nozzle_diameter = _safe_float(meta.get("nozzle_diameter"))
    if nozzle_diameter is not None and nozzle_diameter > 0:
        normalized["nozzle_diameter"] = nozzle_diameter

    for source_key, target_key in (
        ("first_layer_extr_temp", "nozzle_temperature"),
        ("first_layer_bed_temp", "bed_temperature"),
    ):
        value = _safe_int(meta.get(source_key))
        if value is not None and value > 0:
            normalized[target_key] = value

    weights = meta.get("filament_weights")
    if isinstance(weights, list):
        slots: list[dict[str, Any]] = []
        for idx, raw_weight in enumerate(weights):
            weight = _safe_float(raw_weight)
            if weight is None or weight <= 0:
                continue
            slot: dict[str, Any] = {"slot_id": idx + 1, "used_g": round(weight, 2)}
            if idx < len(filament_types):
                slot["type"] = filament_types[idx]
            if idx < len(colors):
                slot["color"] = colors[idx]
            slots.append(slot)
        if len(slots) > 1:
            normalized["filament_slots"] = slots

    for key in ("slicer", "thumbnails"):
        value = meta.get(key)
        if value:
            normalized[key] = value

    thumbnail = _largest_moonraker_thumbnail(meta.get("thumbnails"))
    if thumbnail:
        # Thumbnail paths are relative to the G-code file's directory.
        parent = str(Path(raw_filename).parent) if raw_filename else ""
        normalized["thumbnail_path"] = f"{parent}/{thumbnail}" if parent not in {"", "."} else thumbnail

    return normalized


def _normalize_creality_cfs_color(value: Any) -> str | None:
    raw = str(value or "").strip()
    if raw in {"", "-1", "none", "None"}:
        return None
    normalized = raw.lstrip("#")
    if len(normalized) == 7 and normalized.startswith("0"):
        normalized = normalized[1:]
    if len(normalized) == 6 and all(char in "0123456789abcdefABCDEF" for char in normalized):
        return f"#{normalized}"
    return raw


def _creality_cfs_material_lookup(same_material: Any) -> dict[str, str]:
    lookup: dict[str, str] = {}
    if not isinstance(same_material, list):
        return lookup
    for entry in same_material:
        if not isinstance(entry, list) or len(entry) < 4:
            continue
        material_name = str(entry[3] or "").strip()
        slots = entry[2]
        if not material_name or not isinstance(slots, list):
            continue
        for slot in slots:
            slot_name = str(slot or "").strip()
            if slot_name:
                lookup[slot_name] = material_name
    return lookup


def _normalize_creality_active_letter(value: Any) -> str | None:
    raw = str(value or "").strip().upper()
    if raw in {"", "NONE", "-1", "NULL"}:
        return None
    return raw if raw in {"A", "B", "C", "D"} else None


# PHYSICAL_EXTRUDER_NUM in Snapmaker U1 firmware (Set & Send / Snapmaker Orca).
_SNAPMAKER_U1_TOOLHEADS = 4


def _normalize_snapmaker_u1_color(value: Any) -> str | None:
    """Normalize Snapmaker U1 filament colors from RGB integers/strings.

    Public U1 Klipper code parses RFID/tag payloads into fields such as
    ``RGB_1`` and ``ARGB_COLOR``. Device-local Moonraker status payloads may
    expose either those names or frontend-style string colors; accept both.
    """
    if value is None:
        return None
    if isinstance(value, int):
        rgb = value & 0xFFFFFF
        return f"#{rgb:06X}"
    raw = str(value).strip()
    if not raw or raw.lower() in {"none", "null", "unknown", "-1"}:
        return None
    if raw.startswith("0x"):
        try:
            return f"#{int(raw, 16) & 0xFFFFFF:06X}"
        except ValueError:
            return None
    normalized = raw.lstrip("#")
    if len(normalized) == 8 and all(char in "0123456789abcdefABCDEF" for char in normalized):
        # Snapmaker U1 print_task_config reports colors as RRGGBBAA strings
        # (for example E72F1DFF). Older anticipated RFID payloads may report
        # ARGB strings; prefer RRGGBB when the trailing byte looks like alpha.
        normalized = normalized[:6] if normalized[-2:].upper() in {"00", "FF"} else normalized[-6:]
    if len(normalized) == 6 and all(char in "0123456789abcdefABCDEF" for char in normalized):
        return f"#{normalized}"
    return raw


def _snapmaker_first_value(values: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in values and values.get(key) not in (None, ""):
            return values.get(key)
    return None


def _snapmaker_clean_text(value: Any) -> str:
    raw = str(value or "").strip()
    return "" if raw.lower() in {"", "none", "null", "unknown", "-1"} else raw


def _snapmaker_list_value(config: dict[str, Any], key: str, index: int) -> Any:
    value = config.get(key) if isinstance(config, dict) else None
    if isinstance(value, list) and 0 <= index < len(value):
        return value[index]
    return None


def _snapmaker_u1_task_filament_metadata(config: dict[str, Any], index: int) -> dict[str, Any]:
    """Extract real U1 slot metadata from print_task_config arrays.

    Real U1 exports show per-slot material data in ``print_task_config`` rather
    than ``filament_parameters``. ``filament_edit`` is false for RFID/official
    Snapmaker rolls and true for manually edited/default slots. Slots with
    filament_type NONE are physically present but unset, so do not surface the
    default white color as a real spool color.
    """
    if not isinstance(config, dict):
        return {}

    material = _snapmaker_clean_text(_snapmaker_list_value(config, "filament_type", index))
    subtype = _snapmaker_clean_text(_snapmaker_list_value(config, "filament_sub_type", index))
    vendor = _snapmaker_clean_text(_snapmaker_list_value(config, "filament_vendor", index))
    exists = bool(_snapmaker_list_value(config, "filament_exist", index))
    official = bool(_snapmaker_list_value(config, "filament_official", index))
    edited = bool(_snapmaker_list_value(config, "filament_edit", index))
    sku = _safe_int(_snapmaker_list_value(config, "filament_sku", index))
    spool_id = _safe_int(_snapmaker_list_value(config, "filament_spool_id", index))
    color = None
    if material:
        color = _normalize_snapmaker_u1_color(_snapmaker_list_value(config, "filament_color_rgba", index))
        if color is None:
            color = _normalize_snapmaker_u1_color(_snapmaker_list_value(config, "filament_color", index))

    source = "unset"
    if material:
        source = "manual" if edited else "rfid"

    return {
        "material": material,
        "subtype": subtype,
        "vendor": vendor,
        "color": color,
        "exists": exists,
        "official": official,
        "edited": edited,
        "sku": sku,
        "spool_id": spool_id if spool_id and spool_id > 0 else None,
        "source": source,
    }


def _snapmaker_u1_filament_metadata(values: dict[str, Any]) -> dict[str, Any]:
    """Extract material/color/weight from known and anticipated U1 spool payloads."""
    if not isinstance(values, dict):
        return {}
    source = values
    for key in ("filament", "filament_info", "spool", "tray", "rfid", "tag"):
        nested = values.get(key)
        if isinstance(nested, dict):
            source = {**values, **nested}
            break

    material = _snapmaker_first_value(
        source,
        (
            "MAIN_TYPE",
            "main_type",
            "material",
            "tray_type",
            "type",
            "filament_type",
            "filament_material",
        ),
    )
    subtype = _snapmaker_first_value(source, ("SUB_TYPE", "sub_type", "subtype", "tray_sub_brands"))
    vendor = _snapmaker_first_value(source, ("VENDOR", "vendor", "MANUFACTURER", "manufacturer", "brand"))
    color = _normalize_snapmaker_u1_color(
        _snapmaker_first_value(
            source,
            ("RGB_1", "rgb_1", "ARGB_COLOR", "argb_color", "color", "tray_color", "rgba", "filament_color"),
        )
    )
    weight = _safe_float(_snapmaker_first_value(source, ("WEIGHT", "weight", "label_weight", "initial_weight")))
    remaining_weight = _safe_float(
        _snapmaker_first_value(
            source,
            (
                "remaining_weight",
                "remain_weight",
                "weight_remaining",
                "remaining_weight_g",
                "remain_weight_g",
                "remaining_g",
            ),
        )
    )
    remain = _safe_int(_snapmaker_first_value(source, ("remain", "remaining", "remain_percent", "remaining_percent")))
    if remain is None and remaining_weight is not None and weight and weight > 0:
        remain = max(0, min(100, round((remaining_weight / weight) * 100)))
    return {
        "material": str(material).strip() if material not in (None, "") else "",
        "subtype": str(subtype).strip() if subtype not in (None, "") else "",
        "vendor": str(vendor).strip() if vendor not in (None, "") else "",
        "color": color,
        "weight": weight,
        "remaining_weight": remaining_weight,
        "remain": remain,
        "raw": source,
    }


_CHAMBER_FAN_MARKERS = ("chamber", "cavity", "exhaust", "filter", "enclosure", "circulation")
_AUX_FAN_MARKERS = ("aux", "auxiliary", "side", "boost")
_PART_FAN_MARKERS = ("cooling", "part", "model", "print")
_CHAMBER_MARKERS = ("chamber", "cavity", "enclosure")
_LIGHT_MARKERS = ("caselight", "case_light", "chamber_light", "chamberlight", "light", "led")


def _classify_generic_fan(fan_name: str) -> str | None:
    """Classify a ``fan_generic`` by name into a Printbuddy fan role.

    Order matters: chamber and auxiliary markers are checked before the part
    cooling markers so names such as ``auxiliary_cooling_fan`` (QIDI) map to
    the auxiliary fan, while ``cooling_fan`` maps to part cooling.
    """
    name = fan_name.lower()
    if any(marker in name for marker in _CHAMBER_FAN_MARKERS):
        return "chamber"
    if any(marker in name for marker in _AUX_FAN_MARKERS):
        return "aux"
    if any(marker in name for marker in _PART_FAN_MARKERS):
        return "part"
    return None


def _apply_moonraker_fans(state: MoonrakerPrinterState, status: dict[str, Any]) -> None:
    """Map reported Klipper/Moonraker fan objects onto Printbuddy fan badges.

    Moonraker object names are printer-config dependent. Keep unsupported fans as
    None so the frontend can hide missing capabilities, while preserving 0% for
    fans that exist but are currently off.
    """
    state.cooling_fan_speed = None
    state.big_fan1_speed = None
    state.big_fan2_speed = None
    state.heatbreak_fan_speed = None
    has_standard_part_fan = False

    for name, values in status.items():
        percent = _moonraker_fan_percent(values)
        if percent is None:
            continue

        normalized = name.lower()
        if normalized == "fan":
            # The standard Klipper [fan] always wins over a fan_generic part fan.
            state.cooling_fan_speed = percent
            has_standard_part_fan = True
        elif normalized.startswith("heater_fan "):
            fan_name = normalized.removeprefix("heater_fan ")
            if state.heatbreak_fan_speed is None or any(
                marker in fan_name for marker in ("hotend", "heatbreak", "extruder", "nozzle")
            ):
                state.heatbreak_fan_speed = percent
        elif normalized.startswith("fan_generic "):
            role = _classify_generic_fan(normalized.removeprefix("fan_generic "))
            if role == "chamber":
                state.big_fan2_speed = percent
            elif role == "aux":
                state.big_fan1_speed = percent
            elif role == "part" and not has_standard_part_fan:
                state.cooling_fan_speed = percent


def _remaining_minutes(print_stats: dict[str, Any], progress: float) -> int:
    """Estimate remaining print time from Moonraker duration fields.

    Prefer Moonraker's slicer estimate when available. Fall back to elapsed
    duration/progress for older or sparse firmware payloads.
    """
    print_duration = float(print_stats.get("print_duration") or 0.0)
    estimated_time = _safe_float(print_stats.get("estimated_time"))
    if estimated_time and estimated_time > 0:
        return int(max(estimated_time - print_duration, 0.0) // 60)
    if progress <= 0 or print_duration <= 0:
        return 0
    total_seconds = print_duration / min(progress / 100.0, 1.0)
    remaining_seconds = max(total_seconds - print_duration, 0.0)
    return int(remaining_seconds // 60)


def _moonraker_progress_percent(virtual_sdcard: dict[str, Any], display_status: dict[str, Any]) -> float:
    """Return the best available Moonraker print progress percentage.

    Some K2 Plus firmware samples keep ``virtual_sdcard.progress`` / ``display_status.progress`` stale during short prints. When Moonraker also reports file byte position and size, prefer the furthest trustworthy value.
    """
    candidates: list[float] = []
    for progress in (virtual_sdcard.get("progress"), display_status.get("progress")):
        fractional = _safe_float(progress)
        if fractional is not None:
            candidates.append(max(0.0, min(fractional * 100.0, 100.0)))

    file_position = _safe_float(virtual_sdcard.get("file_position"))
    file_size = _safe_float(virtual_sdcard.get("file_size") or virtual_sdcard.get("total_size"))
    if file_position is not None and file_size and file_size > 0:
        candidates.append(max(0.0, min((file_position / file_size) * 100.0, 100.0)))

    return max(candidates) if candidates else 0.0


def _moonraker_url_candidates(base_url: str) -> list[str]:
    """Return Moonraker probe URLs, including :7125 fallback for Fluidd UI URLs."""
    parsed = urlparse(base_url)
    if not parsed.scheme or not parsed.hostname:
        return [base_url.rstrip("/") + "/"]

    primary = base_url.rstrip("/") + "/"
    candidates = [primary]

    # Users often paste the Fluidd/Mainsail UI URL (http://printer/) instead
    # of the Moonraker API URL. Fluidd talks to Moonraker on 7125, so try that
    # as a second candidate when the supplied URL is not already explicit 7125.
    # Some Elegoo/Fluidd images do the inverse: port 7125 is not reachable from
    # the add-on/container network, but the UI host proxies Moonraker at :80.
    # Therefore an explicit :7125 URL also gets a no-port fallback.
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"

    if parsed.port != 7125:
        fallback = urlunparse((parsed.scheme or "http", f"{host}:7125", "", "", "", "")).rstrip("/") + "/"
        if fallback not in candidates:
            candidates.append(fallback)
    else:
        fallback = urlunparse((parsed.scheme or "http", host, "", "", "", "")).rstrip("/") + "/"
        if fallback not in candidates:
            candidates.append(fallback)
    return candidates


def _moonraker_error_message(exc: httpx.HTTPStatusError) -> str:
    """Klipper's own error text from a failed Moonraker request (e.g. a gcode error)."""
    try:
        data = exc.response.json()
    except ValueError:
        return str(exc)
    error = data.get("error") if isinstance(data, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    return str(message).strip() if message else str(exc)


def _creality_cfs_slot_name(tray_id: int) -> str | None:
    if tray_id < 0 or tray_id > 15:
        return None
    unit = tray_id // 4 + 1
    letter = "ABCD"[tray_id % 4]
    return f"T{unit}{letter}"


def _creality_cfs_active_tray_id(value: Any) -> int | None:
    raw = str(value or "").strip().upper()
    if raw in {"", "NONE", "-1"}:
        return None
    if raw in "ABCD":
        return "ABCD".index(raw)
    if raw.startswith("T") and len(raw) >= 3 and raw[1].isdigit() and raw[2] in "ABCD":
        unit = int(raw[1]) - 1
        return unit * 4 + "ABCD".index(raw[2])
    return None


def _qidi_slot_number(value: Any) -> int | None:
    """``"slot2"`` -> 2; only the 16 Box slots (0-15) count as loaded."""
    match = re.fullmatch(r"slot(\d+)", str(value or "").strip())
    if not match:
        return None
    number = int(match.group(1))
    return number if 0 <= number < 16 else None


def _qidi_slot_label(box_index: int, position: int) -> str:
    """QIDI's own slot naming, as in ``auto_refill``: Box 1 slot B -> ``1B``."""
    return f"{box_index + 1}{'ABCD'[position]}"


def _qidi_color(value: Any) -> str | None:
    if isinstance(value, list):
        value = value[0] if value else None
    return _normalize_creality_cfs_color(value)


def _macro_object_to_command_name(object_name: str) -> str | None:
    prefix = "gcode_macro "
    if not object_name.startswith(prefix):
        return None
    macro = object_name[len(prefix) :].strip()
    return macro or None


def _moonraker_camera_origin(base_url: str) -> str:
    """Origin used to absolutize relative Moonraker webcam paths.

    Webcam streams are almost always served by the Fluidd/Mainsail/CosmOS
    reverse-proxy on port 80 (or the UI host), not by Moonraker's API port
    7125. Relative paths like ``/webcam/?action=stream`` must therefore resolve
    against the UI host — otherwise we produce broken URLs such as
    ``http://printer:7125/webcam/?action=stream``.
    """
    parsed = urlparse(base_url)
    if not parsed.scheme or not parsed.hostname:
        return base_url.rstrip("/") + "/"

    host = parsed.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"

    # Moonraker API port → prefer default HTTP origin for relative camera paths.
    if parsed.port == 7125:
        return urlunparse((parsed.scheme or "http", host, "", "", "", "")).rstrip("/") + "/"

    netloc = parsed.netloc or host
    return urlunparse((parsed.scheme or "http", netloc, "", "", "", "")).rstrip("/") + "/"


def _absolute_moonraker_camera_url(base_url: str, value: Any) -> str | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    parsed = urlparse(raw)
    if parsed.scheme and parsed.netloc:
        return raw
    return urljoin(_moonraker_camera_origin(base_url), raw.lstrip("/"))


def _normalize_moonraker_webcam(base_url: str, webcam: dict[str, Any]) -> dict[str, Any] | None:
    stream_url = _absolute_moonraker_camera_url(
        base_url,
        webcam.get("stream_url")
        or webcam.get("streamUrl")
        or webcam.get("urlStream")
        or webcam.get("url_stream")
        or webcam.get("url"),
    )
    snapshot_url = _absolute_moonraker_camera_url(
        base_url,
        webcam.get("snapshot_url")
        or webcam.get("snapshotUrl")
        or webcam.get("urlSnapshot")
        or webcam.get("url_snapshot"),
    )
    if not stream_url and snapshot_url:
        stream_url = snapshot_url
    if not stream_url:
        return None
    camera_type = "snapshot" if snapshot_url and stream_url == snapshot_url else "mjpeg"
    return {
        "name": str(webcam.get("name") or webcam.get("id") or "Moonraker camera"),
        "stream_url": stream_url,
        "snapshot_url": snapshot_url,
        "camera_type": camera_type,
        "enabled": bool(webcam.get("enabled", True)),
        "raw": webcam,
    }


logger = logging.getLogger(__name__)

_MOONRAKER_ACTIVE_PRINT_STATES = frozenset({"RUNNING", "PAUSE"})

# Webcam config changes rarely; re-check it every 10 minutes.
_WEBCAM_CACHE_TTL_SECONDS = 600.0

# Klipper's object list only changes on a config reload/restart, but the status
# poll needs it several times per cycle (fans, chamber, tool heads) and light/
# fan/chamber commands need it too. Cache it briefly instead of re-fetching it
# on every request; it is also dropped on (re)connect and whenever Klippy is
# not ready or a status poll fails.
_MOONRAKER_OBJECTS_CACHE_TTL_SECONDS = 300.0


class MoonrakerPrinterClient(PrinterClientBase):
    """Minimal Klipper/Mainsail provider backed by Moonraker.

    Mainsail is a UI; the printer control API is normally Moonraker. This first
    scaffold validates connectivity and exposes a state shape that can be mapped
    into the existing status pipeline in follow-up work. Bambu-specific commands
    intentionally return False instead of pretending to be supported.
    """

    def __init__(
        self,
        base_url: str,
        auth_token: str | None = None,
        timeout: float = 5.0,
        printer_model: str | None = None,
        on_state_change: Any | None = None,
        on_print_start: Any | None = None,
        on_print_complete: Any | None = None,
        on_bed_temp_update: Any | None = None,
        on_layer_change: Any | None = None,
    ) -> None:
        if not base_url:
            raise ValueError("Moonraker base URL is required for Klipper/Mainsail printers")
        self.base_url = base_url.rstrip("/") + "/"
        self.base_url_candidates = _moonraker_url_candidates(base_url)
        self.auth_token = auth_token
        self.timeout = timeout
        self.printer_model = printer_model or ""
        self._gcodes_path_prefixes: list[str] | None = None
        self.state = MoonrakerPrinterState()
        self._chamber_max_temp_cache: dict[str, float] = {}
        self.on_state_change = on_state_change
        self.on_print_start = on_print_start
        self.on_print_complete = on_print_complete
        self.on_bed_temp_update = on_bed_temp_update
        self.on_layer_change = on_layer_change
        # Highest layer already announced for the current print (#89).
        self._last_emitted_layer = 0
        self._last_state: str | None = None
        self._has_status_sample = False
        self._last_bed_temp: float | None = None
        self._current_print_started_at: float | None = None
        # Progress from the last sample taken while a job was running. Klipper
        # firmwares whose end G-code calls SDCARD_RESET_FILE (e.g. Qidi) jump
        # from ``printing`` straight to ``standby`` with progress reset to 0,
        # so the finished/stopped decision must not rely on the IDLE sample.
        self._last_running_progress: float = 0.0
        # First enabled Moonraker webcam, refreshed by refresh_background_caches.
        self._webcam_cache: dict[str, Any] | None = None
        self._webcam_cache_at = 0.0
        self._current_file_metadata: dict[str, Any] = {}
        self._current_file_metadata_name: str | None = None
        # Firmware message of the last failed CFS/print-start command, for the
        # API and print-dispatch error shown to the user.
        self.last_error: str | None = None
        # One pooled HTTP client per printer: keep-alive avoids a fresh TCP
        # connect (and DNS lookup) for each of the several requests a status
        # poll makes. httpx.Client is safe to share between threads.
        self._http: httpx.Client | None = None
        self._http_lock = threading.Lock()
        self._objects_cache: list[str] | None = None
        self._objects_cache_at = 0.0
        # Snapmaker U1 SpoolLink exposes Spoolman IDs on print_task_config but
        # not remain %. Cache Moonraker's spoolman proxy results briefly so
        # status polling does not re-fetch the full spool list every cycle.
        # Values: remain %, remaining_weight g, brand, material, color_name.
        self._spoolman_remain_cache: dict[int, dict[str, Any]] = {}
        self._spoolman_remain_cache_at: float = 0.0

    @property
    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.auth_token}"} if self.auth_token else {}

    def _http_client(self) -> httpx.Client:
        with self._http_lock:
            if self._http is None:
                self._http = httpx.Client(timeout=self.timeout)
            return self._http

    def _close_http_client(self) -> None:
        with self._http_lock:
            client, self._http = self._http, None
        if client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001 - closing is best effort
                pass

    def _http_get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self._http_client().get(url, **kwargs)

    def _http_post(self, url: str, **kwargs: Any) -> httpx.Response:
        return self._http_client().post(url, **kwargs)

    def _invalidate_objects_cache(self) -> None:
        self._objects_cache = None

    def _get(self, path: str, *, base_url: str | None = None) -> dict[str, Any]:
        response = self._http_get(
            urljoin(base_url or self.base_url, path.lstrip("/")), headers=self._headers, timeout=self.timeout
        )
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict) and isinstance(data.get("result"), dict):
            return data["result"]
        return data if isinstance(data, dict) else {"value": data}

    def _jsonrpc(self, method: str, params: dict[str, Any] | None = None) -> Any:
        response = self._http_post(
            urljoin(self.base_url, "server/jsonrpc"),
            headers={**self._headers, "Content-Type": "application/json"},
            json={"jsonrpc": "2.0", "method": method, "params": params or {}, "id": 1},
            timeout=self.timeout,
        )
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            return None
        if data.get("error"):
            return None
        return data.get("result")

    def _spoolman_remain_by_id(self, spool_ids: set[int]) -> dict[int, dict[str, Any]]:
        """Map Spoolman spool IDs to remain % and spool identity fields.

        Snapmaker U1 Extended Firmware / SpoolLink stores per-lane Spoolman IDs
        in ``print_task_config.filament_spool_id`` but does not publish remain %
        on ``filament_feed``. Moonraker's spoolman proxy is the authoritative
        source for remaining weight and brand/material labels on those printers.
        """
        wanted = {sid for sid in spool_ids if isinstance(sid, int) and sid > 0}
        if not wanted:
            return {}

        now = time.monotonic()
        cache_fresh = (now - self._spoolman_remain_cache_at) < 30.0
        if cache_fresh and wanted.issubset(self._spoolman_remain_cache.keys()):
            return {sid: self._spoolman_remain_cache[sid] for sid in wanted}

        try:
            spools = self._jsonrpc(
                "server.spoolman.proxy",
                {"request_method": "GET", "path": "/v1/spool"},
            )
        except Exception:  # noqa: BLE001 - Spoolman is optional; keep tray status usable
            return {sid: self._spoolman_remain_cache[sid] for sid in wanted if sid in self._spoolman_remain_cache}

        if not isinstance(spools, list):
            return {sid: self._spoolman_remain_cache[sid] for sid in wanted if sid in self._spoolman_remain_cache}

        refreshed: dict[int, dict[str, Any]] = {}
        for spool in spools:
            if not isinstance(spool, dict):
                continue
            sid = _safe_int(spool.get("id"))
            if sid is None or sid <= 0:
                continue
            remaining = _safe_float(spool.get("remaining_weight"))
            filament = spool.get("filament") if isinstance(spool.get("filament"), dict) else {}
            if not isinstance(filament, dict):
                filament = {}
            initial = _safe_float(filament.get("weight"))
            if remaining is None or initial is None or initial <= 0:
                continue
            pct = max(0, min(100, round((remaining / initial) * 100)))
            vendor = filament.get("vendor") if isinstance(filament.get("vendor"), dict) else {}
            brand = _snapmaker_clean_text(vendor.get("name")) if isinstance(vendor, dict) else ""
            material = _snapmaker_clean_text(filament.get("material"))
            color_name = _snapmaker_clean_text(filament.get("name"))
            refreshed[sid] = {
                "remain": pct,
                "remaining_weight": remaining,
                "brand": brand or None,
                "material": material or None,
                "color_name": color_name or None,
            }

        if refreshed:
            self._spoolman_remain_cache.update(refreshed)
            self._spoolman_remain_cache_at = now

        return {sid: self._spoolman_remain_cache[sid] for sid in wanted if sid in self._spoolman_remain_cache}

    def _query_objects(self, object_names: list[str]) -> dict[str, Any]:
        query = "printer/objects/query?" + "&".join(quote(name, safe="") for name in object_names)
        objects = self._get(query)
        return objects.get("status", objects) if isinstance(objects, dict) else {}

    def _is_elegoo_printer(self) -> bool:
        return "elegoo" in self.printer_model.lower()

    def _configured_gcodes_path_prefixes(self) -> list[str]:
        """Return absolute Klipper gcode storage paths for Elegoo/Moonraker aliases.

        Elegoo firmware variants commonly use either ``~/gcode_files``
        (``/home/mks/gcode_files``) or the newer Moonraker default
        ``~/printer_data/gcodes``. Query Klipper's virtual_sdcard config when
        available, then fall back to both known MKS paths so paths captured by
        old jobs or UIs still resolve.
        """
        if self._gcodes_path_prefixes is not None:
            return self._gcodes_path_prefixes

        prefixes: list[str] = []
        try:
            config = self._query_objects(["configfile"]).get("configfile", {})
            settings = config.get("settings", {}) if isinstance(config, dict) else {}
            virtual_sdcard = settings.get("virtual_sdcard", {}) if isinstance(settings, dict) else {}
            raw_path = str(virtual_sdcard.get("path") or "").strip()
            if raw_path:
                if raw_path == "~":
                    raw_path = "/home/mks"
                elif raw_path.startswith("~/"):
                    raw_path = f"/home/mks/{raw_path[2:]}"
                prefixes.append(raw_path.rstrip("/"))
        except Exception:  # noqa: BLE001 - path aliasing must not break file operations
            pass

        for fallback in ("/home/mks/gcode_files", "/home/mks/printer_data/gcodes"):
            if fallback not in prefixes:
                prefixes.append(fallback)
        self._gcodes_path_prefixes = prefixes
        return prefixes

    def _normalize_gcodes_path(self, remote_path: str) -> str:
        """Normalize user/provider paths into Moonraker's gcodes root."""
        normalized = remote_path.strip()
        if self._is_elegoo_printer():
            # Bambu-style paths can leak into generic queue/file flows. On Elegoo
            # machines, /model means the Klipper virtual_sdcard gcode directory.
            if normalized == "/model" or normalized == "model":
                return ""
            if normalized.startswith("/model/"):
                normalized = normalized[len("/model/") :]
            elif normalized.startswith("model/"):
                normalized = normalized[len("model/") :]

            for prefix in self._configured_gcodes_path_prefixes():
                if normalized == prefix:
                    return ""
                if normalized.startswith(f"{prefix}/"):
                    normalized = normalized[len(prefix) + 1 :]
                    break

        normalized = normalized.strip("/")
        if normalized.startswith("gcodes/"):
            normalized = normalized[len("gcodes/") :]
        return normalized

    def _available_objects(self) -> list[str]:
        cached = self._objects_cache
        if cached is not None and time.monotonic() - self._objects_cache_at < _MOONRAKER_OBJECTS_CACHE_TTL_SECONDS:
            return list(cached)
        objects = self._get("printer/objects/list")
        available = objects.get("objects", []) if isinstance(objects, dict) else []
        names = [name for name in available if isinstance(name, str)] if isinstance(available, list) else []
        self._objects_cache = names
        self._objects_cache_at = time.monotonic()
        return list(names)

    def _available_fan_objects(self, available: list[str] | None = None) -> list[str]:
        if available is None:
            available = self._available_objects()
        return [
            str(name)
            for name in available
            if name == "fan" or name.startswith("fan_generic ") or name.startswith("heater_fan ")
        ]

    def _query_fan_status(self, available: list[str] | None = None) -> dict[str, Any]:
        try:
            fan_objects = self._available_fan_objects(available)
            if not fan_objects:
                return {}
            return self._query_objects(fan_objects)
        except Exception:  # noqa: BLE001 - fans are optional; keep core status healthy if discovery fails
            return {}

    def _target_fan_object(self, fan: str) -> str | None:
        """Return the Klipper fan object to control for a Printbuddy fan role."""
        normalized_fan = fan.strip().lower().replace("-", "_")
        available = self._available_fan_objects()
        role_aliases = {
            "part": "part",
            "model": "part",
            "model_fan": "part",
            "cooling": "part",
            "aux": "aux",
            "auxiliary": "aux",
            "auxiliary_fan": "aux",
            "chamber": "chamber",
            "box": "chamber",
            "box_fan": "chamber",
        }
        role = role_aliases.get(normalized_fan)
        if role is None:
            return None
        if role == "part" and "fan" in available:
            return "fan"
        for object_name in available:
            if not object_name.startswith("fan_generic "):
                continue
            if _classify_generic_fan(object_name.removeprefix("fan_generic ")) == role:
                return object_name
        return None

    @staticmethod
    def _chamber_heater_object(available: list[str]) -> str | None:
        for name in available:
            if name.startswith("heater_generic ") and any(
                marker in name.removeprefix("heater_generic ").lower() for marker in _CHAMBER_MARKERS
            ):
                return name
        return None

    @staticmethod
    def _chamber_sensor_object(available: list[str]) -> str | None:
        candidates = [
            name
            for name in available
            if name.startswith(("temperature_sensor ", "temperature_fan "))
            and any(marker in name.split(" ", 1)[1].lower() for marker in _CHAMBER_MARKERS)
        ]
        # Prefer a plain chamber sensor over safety/protection sensors.
        candidates.sort(key=lambda name: "protect" in name.lower())
        return candidates[0] if candidates else None

    @staticmethod
    def _chamber_light_object(available: list[str]) -> str | None:
        for name in available:
            if name.startswith("output_pin ") and any(
                marker in name.removeprefix("output_pin ").lower() for marker in _LIGHT_MARKERS
            ):
                return name
        return None

    def _chamber_objects(self, available: list[str]) -> list[str]:
        heater = self._chamber_heater_object(available)
        sensor = None if heater else self._chamber_sensor_object(available)
        light = self._chamber_light_object(available)
        return [name for name in (heater, sensor, light) if name]

    def _query_chamber_status(self, available: list[str] | None = None) -> dict[str, Any]:
        try:
            if available is None:
                available = self._available_objects()
            objects = self._chamber_objects(available)
            if not objects:
                return {}
            return self._query_objects(objects)
        except Exception:  # noqa: BLE001 - chamber/light objects are optional
            return {}

    def _chamber_max_temperature(self, heater_object: str) -> float | None:
        """Return the configured max_temp of the chamber heater (cached)."""
        cached = self._chamber_max_temp_cache.get(heater_object)
        if cached is not None:
            return cached
        try:
            config = self._query_objects(["configfile"]).get("configfile", {})
            settings = config.get("settings", {}) if isinstance(config, dict) else {}
            section = settings.get(heater_object.lower()) or settings.get(heater_object) or {}
            max_temp = _safe_float(section.get("max_temp")) if isinstance(section, dict) else None
        except Exception:  # noqa: BLE001 - limits are best effort
            return None
        if max_temp is not None:
            self._chamber_max_temp_cache[heater_object] = max_temp
        return max_temp

    def _apply_chamber_status(self, status: dict[str, Any], available: list[str]) -> None:
        heater = self._chamber_heater_object(available)
        sensor = None if heater else self._chamber_sensor_object(available)
        light = self._chamber_light_object(available)

        self.state.chamber_heater_supported = heater is not None
        self.state.chamber_temp_max = self._chamber_max_temperature(heater) if heater else None

        values = status.get(heater) if heater else status.get(sensor) if sensor else None
        if isinstance(values, dict) and "chamber" not in self.state.temperatures:
            self.state.temperatures["chamber"] = _heater_temperature(values)
            if heater:
                self.state.temperatures["chamber_target"] = _heater_target(values)
                self.state.temperatures["chamber_heating"] = _is_heating(values)
        self.state.chamber_temp_supported = "chamber" in self.state.temperatures

        self.state.chamber_light_supported = light is not None
        light_values = status.get(light) if light else None
        if isinstance(light_values, dict) and "value" in light_values:
            self.state.chamber_light = (_safe_float(light_values.get("value")) or 0.0) > 0

    def _available_cfs_objects(self, available: list[str] | None = None) -> list[str]:
        if available is None:
            available = self._available_objects()
        wanted = ["box", "box_cfs_runtime", "filament_rack", "filament_switch_sensor filament_sensor"]
        return [name for name in wanted if name in available]

    def _query_cfs_status(self, available: list[str] | None = None) -> dict[str, Any]:
        try:
            cfs_objects = self._available_cfs_objects(available)
            if not cfs_objects:
                return {}
            return self._query_objects(cfs_objects)
        except Exception:  # noqa: BLE001 - CFS is optional; keep core Moonraker status healthy
            return {}

    def _available_qidi_box_objects(self, available: list[str] | None = None) -> list[str]:
        """QIDI Box objects (Plus4, Q2, Max4 with the QIDI Box multi-material unit)."""
        if available is None:
            available = self._available_objects()
        if "box_extras" not in available:
            return []
        return [name for name in ("box_extras", "multi_color_controller", "save_variables") if name in available]

    def _query_qidi_box_status(self, available: list[str] | None = None) -> dict[str, Any]:
        try:
            box_objects = self._available_qidi_box_objects(available)
            if not box_objects:
                return {}
            return self._query_objects(box_objects)
        except Exception:  # noqa: BLE001 - the QIDI Box is optional; keep core Moonraker status healthy
            return {}

    def _available_snapmaker_u1_objects(self, available: list[str] | None = None) -> list[str]:
        """Return Snapmaker U1 specific objects plus discovered extruders/sensors.

        U1's public Klipper code exposes four extruder objects, two
        ``filament_feed`` modules, and ``temperature_sensor cavity`` for chamber
        temperature. Object discovery keeps this harmless for normal Moonraker
        printers and allows newer device-local spool metadata objects to be used
        when present.
        """
        if available is None:
            available = self._available_objects()
        available_set = set(available)
        wanted = [
            "temperature_sensor cavity",
            "filament_feed left",
            "filament_feed right",
            "filament_parameters",
            "print_task_config",
            "toolhead",
        ]
        wanted.extend(["extruder", "extruder1", "extruder2", "extruder3"])
        wanted.extend(
            name
            for name in available_set
            if any(token in name.lower() for token in ("snapmaker", "spool", "rfid", "nfc"))
        )
        return [name for name in dict.fromkeys(wanted) if name in available_set]

    def _query_snapmaker_u1_status(self, available: list[str] | None = None) -> dict[str, Any]:
        try:
            u1_objects = self._available_snapmaker_u1_objects(available)
            if not u1_objects:
                return {}
            return self._query_objects(u1_objects)
        except Exception:  # noqa: BLE001 - U1 objects are optional; do not break generic Moonraker
            return {}

    def _available_macro_names(self) -> set[str]:
        objects = self._get("printer/objects/list")
        available = objects.get("objects", []) if isinstance(objects, dict) else []
        return {macro for name in available if isinstance(name, str) and (macro := _macro_object_to_command_name(name))}

    def _send_cfs_slot_macro(self, prefix: str, tray_id: int | None = None) -> bool:
        effective_tray_id = tray_id if tray_id is not None else self.state.tray_now
        slot = _creality_cfs_slot_name(int(effective_tray_id)) if effective_tray_id is not None else None
        if slot is None:
            return False
        macro = f"{prefix}{slot}"
        if macro not in self._available_macro_names():
            return False
        return self.send_gcode(macro)

    def _send_macro_if_available(self, macro: str) -> bool:
        if macro not in self._available_macro_names():
            return False
        return self.send_gcode(macro)

    def is_k2_openhost_cfs(self) -> bool:
        """True for a K2 running K2-OpenHost (Kalico) with its own CFS "Box" driver.

        That driver has its own commands (BOX_SELECT_SLOT, BOX_PRINT_MAP, ...)
        and no Creality M8200, so the Creality load/unload/print-slot paths
        must not run against it.
        """
        cfs = self.state.raw_data.get("cfs")
        return isinstance(cfs, dict) and cfs.get("type") == "k2_openhost_cfs"

    def _has_creality_cfs(self) -> bool:
        if self.is_k2_openhost_cfs():
            return False
        if isinstance(self.state.raw_data.get("cfs"), dict):
            return True
        for ams_unit in self.state.raw_data.get("ams") or []:
            if isinstance(ams_unit, dict) and ams_unit.get("module_type") == "cfs":
                return True
        return False

    def _creality_cfs_tray_ids(self) -> set[int]:
        tray_ids: set[int] = set()
        for ams_unit in self.state.raw_data.get("ams") or []:
            if not isinstance(ams_unit, dict) or ams_unit.get("module_type") != "cfs":
                continue
            try:
                ams_id = int(ams_unit.get("id", 0))
            except (TypeError, ValueError):
                continue
            for tray in ams_unit.get("tray") or []:
                if not isinstance(tray, dict):
                    continue
                try:
                    tray_id = int(tray.get("id", 0))
                except (TypeError, ValueError):
                    continue
                tray_ids.add(ams_id * 4 + tray_id)
        return tray_ids

    def _target_cfs_tray_from_mapping(self, ams_mapping: list[int] | None) -> int | None:
        if not ams_mapping or not self._has_creality_cfs():
            return None
        cfs_tray_ids = self._creality_cfs_tray_ids()
        for mapped in ams_mapping:
            try:
                tray_id = int(mapped)
            except (TypeError, ValueError):
                continue
            if tray_id < 0:
                continue
            if not cfs_tray_ids or tray_id in cfs_tray_ids:
                return tray_id
        return None

    def _current_cfs_tray_id(self) -> int | None:
        if self.state.tray_now is not None and self.state.tray_now != 255:
            try:
                return int(self.state.tray_now)
            except (TypeError, ValueError):
                pass
        box = self.state.raw_data.get("box")
        if isinstance(box, dict):
            for unit_index, unit_name in enumerate(("T1", "T2", "T3", "T4")):
                unit = box.get(unit_name)
                if not isinstance(unit, dict) or str(unit.get("state") or "").lower() != "connect":
                    continue
                active = _creality_cfs_active_tray_id(unit.get("filament"))
                if active is not None:
                    return unit_index * 4 + active
        return None

    # Homing plus CFS heat-and-load can outlast the HTTP window of send_gcode(),
    # so the slot only becomes active some time after the command "returned".
    _CFS_VERIFY_TIMEOUT_S = 90.0
    _CFS_VERIFY_INTERVAL_S = 3.0

    def _refresh_and_verify_cfs_slot(self, tray_id: int) -> bool:
        deadline = time.monotonic() + self._CFS_VERIFY_TIMEOUT_S
        while True:
            try:
                self.request_status_update()
            except Exception:
                return False
            if self._current_cfs_tray_id() == tray_id:
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(self._CFS_VERIFY_INTERVAL_S)

    # ------------------------------------------------------------------
    # K2-OpenHost (Kalico) CFS control: BOX_* commands, see the firmware's
    # docs/box-status-api.md. Slot numbers are global
    # ((box address - 1) * 4 + local), the external spool is the last
    # physical slot + 1.
    # ------------------------------------------------------------------

    def _openhost_slot(self, tray_id: int) -> int | None:
        """Firmware slot number for a Printbuddy tray id (254/255 = external spool)."""
        cfs = self.state.raw_data.get("cfs")
        if not isinstance(cfs, dict):
            return None
        if tray_id in (254, 255):
            return _safe_int(cfs.get("external_slot"))
        slots = cfs.get("slot_index_by_tray")
        return _safe_int(slots.get(tray_id)) if isinstance(slots, dict) else None

    def _openhost_command(self, script: str) -> bool:
        """Send a BOX_* command; keep the firmware's refusal text in last_error."""
        self.last_error = None
        try:
            return self.send_gcode(script)
        except httpx.HTTPStatusError as exc:
            self.last_error = _moonraker_error_message(exc)
            logger.warning("K2-OpenHost CFS command %r refused: %s", script, self.last_error)
            return False

    def _openhost_printer_busy(self) -> bool:
        if self.state.state in {"RUNNING", "PAUSE"}:
            self.last_error = "Finish or cancel the current print before changing CFS filament"
            return True
        return False

    def _openhost_load(self, tray_id: int) -> bool:
        if self._openhost_printer_busy():
            return False
        slot = self._openhost_slot(int(tray_id))
        if slot is None:
            self.last_error = f"CFS slot {tray_id} is not available"
            return False
        # Full change like the printer UI: unload the current filament, load
        # and purge the new one.
        return self._openhost_command(f"BOX_SELECT_SLOT SLOT={slot}")

    def _openhost_unload(self) -> bool:
        if self._openhost_printer_busy():
            return False
        return self._openhost_command("BOX_UNLOAD")

    def _openhost_print_tools(self, filename: str) -> list[int] | None:
        """Tools the file uses, as the firmware reads them (BOX_PRINT_INFO).

        Returns None when the firmware refused the command (last_error set).
        """
        quoted = filename.replace('"', "")
        if not self._openhost_command(f'BOX_PRINT_INFO FILENAME="{quoted}"'):
            return None
        status = self._query_objects(["box"])
        box = status.get("box") if isinstance(status, dict) else None
        info = box.get("print_info") if isinstance(box, dict) else None
        if not isinstance(info, dict) or str(info.get("filename") or "").lstrip("/") != filename.lstrip("/"):
            return []
        tools = []
        for item in info.get("tools") or []:
            tool = _safe_int(item.get("tool")) if isinstance(item, dict) else None
            if tool is not None and tool >= 0:
                tools.append(tool)
        return sorted(set(tools))

    def _apply_openhost_print_map(self, filename: str, ams_mapping: list[int] | None) -> bool:
        """Send the print dialog's tool -> slot choice as BOX_PRINT_MAP.

        ``ams_mapping[tool]`` is the Printbuddy tray id chosen for that tool
        (-1 = none). The firmware needs every tool the file uses mapped
        exactly once, so without a complete choice no map is sent and the
        firmware maps the tools itself, as before.
        """
        if not ams_mapping or all(_safe_int(tray) is None or _safe_int(tray) < 0 for tray in ams_mapping):
            return True
        tools = self._openhost_print_tools(filename)
        if tools is None:
            return False
        if not tools:
            logger.info("K2-OpenHost: %s has no tool metadata; starting without a CFS tool map", filename)
            return True
        pairs: list[str] = []
        for tool in tools:
            tray = _safe_int(ams_mapping[tool]) if tool < len(ams_mapping) else None
            if tray is None or tray < 0:
                logger.info(
                    "K2-OpenHost: no slot chosen for T%d of %s; the firmware maps the tools itself", tool, filename
                )
                return True
            slot = self._openhost_slot(tray)
            if slot is None:
                self.last_error = f"CFS slot {tray} chosen for T{tool} is not available"
                return False
            pairs.append(f"{tool}:{slot}")
        return self._openhost_command("BOX_PRINT_MAP MAP=" + ",".join(pairs))

    def _prepare_creality_cfs_slot_for_print(self, ams_mapping: list[int] | None) -> bool:
        target_tray_id = self._target_cfs_tray_from_mapping(ams_mapping)
        if target_tray_id is None:
            return True
        if _creality_cfs_slot_name(target_tray_id) is None:
            return False

        current_tray_id = self._current_cfs_tray_id()
        if current_tray_id == target_tray_id:
            return True
        if current_tray_id is not None and current_tray_id != 255:
            if not self.ams_unload_filament(current_tray_id):
                return False
            try:
                self.request_status_update()
            except Exception:
                return False
        if not self.ams_load_filament(target_tray_id):
            return False
        return self._refresh_and_verify_cfs_slot(target_tray_id)

    def _normalize_file_entries(self, entries: Any, normalized: str) -> list[dict[str, Any]]:
        files: list[dict[str, Any]] = []
        seen_dirs: set[str] = set()
        prefix = normalized.strip("/")
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict):
                continue
            raw_path = str(entry.get("path") or entry.get("filename") or entry.get("name") or "").lstrip("/")
            if not raw_path:
                continue

            if prefix:
                if raw_path == prefix:
                    continue
                if raw_path.startswith(f"{prefix}/"):
                    relative_path = raw_path[len(prefix) + 1 :]
                    display_path = raw_path
                else:
                    continue
            else:
                relative_path = raw_path
                display_path = raw_path

            if not relative_path:
                continue

            if "/" in relative_path:
                directory_name = relative_path.split("/", 1)[0]
                directory_path = f"{prefix}/{directory_name}" if prefix else directory_name
                if directory_path in seen_dirs:
                    continue
                seen_dirs.add(directory_path)
                files.append(
                    {
                        "name": directory_name,
                        "type": "directory",
                        "size": None,
                        "modified": None,
                        "path": f"/{directory_path}",
                    }
                )
                continue

            name = relative_path
            modified_raw = entry.get("modified")
            modified = None
            if isinstance(modified_raw, int | float):
                modified = datetime.fromtimestamp(float(modified_raw), tz=timezone.utc).isoformat()
            elif modified_raw is not None:
                modified = str(modified_raw)
            file_type = "directory" if entry.get("type") == "directory" or entry.get("dirname") else "file"
            files.append(
                {
                    "name": name,
                    "type": file_type,
                    "size": entry.get("size"),
                    "modified": modified,
                    "path": f"/{display_path}",
                }
            )
        return files

    def discover_webcams(self) -> list[dict[str, Any]]:
        """Return normalized Moonraker webcam entries, if the server exposes any."""
        # Prefer a confirmed working API URL (e.g. CosmOS on :80 when the form
        # still has the default :7125) before resolving relative camera paths.
        if not self.state.connected:
            try:
                self.connect()
            except Exception:
                pass
        return self._fetch_webcams()

    def _fetch_webcams(self) -> list[dict[str, Any]]:
        result = self._get("server/webcams/list")
        webcams = result.get("webcams") if isinstance(result, dict) else None
        if webcams is None and isinstance(result, dict):
            webcams = result.get("result")
        normalized: list[dict[str, Any]] = []
        for webcam in webcams if isinstance(webcams, list) else []:
            if not isinstance(webcam, dict):
                continue
            candidate = _normalize_moonraker_webcam(self.base_url, webcam)
            if candidate:
                normalized.append(candidate)
        return normalized

    @property
    def primary_webcam(self) -> dict[str, Any] | None:
        """First enabled webcam Moonraker reported, from the background cache.

        Lets notification snapshots and finish photos use the printer's own
        camera when the user never configured an external camera URL.
        """
        return self._webcam_cache

    def refresh_background_caches(self) -> None:
        """Refresh slow-changing data off the event loop (called by the status poller)."""
        if not self.state.connected:
            return
        now = time.monotonic()
        if self._webcam_cache_at and now - self._webcam_cache_at < _WEBCAM_CACHE_TTL_SECONDS:
            return
        self._webcam_cache_at = now
        try:
            webcams = self._fetch_webcams()
        except Exception as exc:  # noqa: BLE001 - webcam discovery is optional
            logger.debug("Moonraker webcam discovery failed for %s: %s", self.base_url, exc)
            return
        self._webcam_cache = next((cam for cam in webcams if cam.get("enabled")), None)

    def _apply_k2_openhost_box(self, box: dict[str, Any]) -> None:
        """Map the K2-OpenHost (Kalico) CFS state to Printbuddy's AMS units.

        The driver reports one flat ``slots`` list (global ``index``, ``present``,
        ``loaded``, ``material``, ``color``, ``brand``, ``name``,
        ``rfid_percent``, ``external``) and ``boxes`` (``address``, ``online``,
        the ``slots`` indices of that unit, ``temp_c``, ``humidity_pct``).
        Each box becomes one 4-tray unit; the external spool holder becomes
        the virtual tray 254.
        """
        slots_by_index: dict[int, dict[str, Any]] = {}
        external: dict[str, Any] | None = None
        for slot in box.get("slots") or []:
            if not isinstance(slot, dict):
                continue
            if slot.get("external"):
                external = slot
                continue
            index = _safe_int(slot.get("index"))
            if index is not None and index >= 0:
                slots_by_index[index] = slot

        boxes = [unit for unit in box.get("boxes") or [] if isinstance(unit, dict)]
        if not boxes:
            # Older driver revisions: group the slots in fours.
            boxes = [
                {"address": group + 1, "online": True, "slots": [i for i in sorted(slots_by_index) if i // 4 == group]}
                for group in sorted({i // 4 for i in slots_by_index})
            ]

        loaded_slot = _safe_int(box.get("loaded_slot"))
        self.state.tray_now = 255
        ams_units: list[dict[str, Any]] = []
        active_slots: list[str] = []
        # Printbuddy tray id (unit * 4 + position) -> driver slot index; the
        # CFS controls address slots by the driver's index.
        slot_index_by_tray: dict[int, int] = {}

        for unit in boxes:
            if unit.get("online") is False:
                continue
            ams_id = (_safe_int(unit.get("address")) or 1) - 1
            if ams_id < 0 or ams_id > 3:
                continue
            trays: list[dict[str, Any]] = []
            for position, raw_index in enumerate((unit.get("slots") or [])[:4]):
                index = _safe_int(raw_index)
                slot = slots_by_index.get(index) if index is not None else None
                tray_id = ams_id * 4 + position
                name = _creality_cfs_slot_name(tray_id) or f"T{ams_id + 1}{position + 1}"
                if index is not None:
                    slot_index_by_tray[tray_id] = index
                present = bool(slot and slot.get("present"))
                is_active = present and index is not None and index == loaded_slot
                if is_active:
                    active_slots.append(name)
                    self.state.tray_now = tray_id
                trays.append(
                    {
                        "id": position,
                        "slot": name,
                        "tray_type": str(slot.get("material") or "") if present else "",
                        "tray_sub_brands": str(slot.get("name") or "") if present else "",
                        "tray_color": _normalize_creality_cfs_color(slot.get("color")) if present else None,
                        "remain": _safe_int(slot.get("rfid_percent")) if present else None,
                        "active": is_active,
                        # 11 = spool present, 9 = empty slot (Bambu tray states)
                        "state": 11 if present else 9,
                        "tray_uuid": name,
                        "tag_uid": "",
                        "vendor": str(slot.get("brand") or "") if present else "",
                    }
                )
            if trays:
                ams_units.append(
                    {
                        "id": ams_id,
                        "name": f"CFS T{ams_id + 1}",
                        # Distinct from Creality's "cfs": the UI offers load/unload
                        # only for this driver's BOX_* commands.
                        "module_type": "k2oh_cfs",
                        "humidity_raw": _safe_int(unit.get("humidity_pct", box.get("humidity_pct"))),
                        "temp": _safe_int(unit.get("temp_c", box.get("temp_c"))),
                        "state": unit.get("state"),
                        "tray": trays,
                    }
                )

        if not ams_units:
            return
        self.state.raw_data["ams"] = ams_units
        if external and external.get("present"):
            self.state.raw_data["vt_tray"] = [
                {
                    "id": 254,
                    "tray_type": str(external.get("material") or ""),
                    "tray_sub_brands": str(external.get("name") or ""),
                    "tray_color": _normalize_creality_cfs_color(external.get("color")),
                    "remain": _safe_int(external.get("rfid_percent")),
                    "tag_uid": "",
                    "tray_uuid": "",
                }
            ]
            if external.get("loaded"):
                self.state.tray_now = 254
        self.state.raw_data["cfs"] = {
            "type": "k2_openhost_cfs",
            "api_version": box.get("api_version"),
            "api_revision": box.get("api_revision"),
            "state": box.get("state"),
            "status": box.get("status"),
            "loaded_slot": loaded_slot,
            "active_slots": active_slots,
            "slot_index_by_tray": slot_index_by_tray,
            "external_slot": _safe_int(external.get("index")) if external else None,
            "print_mapping": box.get("print_mapping"),
            "print_info": box.get("print_info"),
            "filament_detected": box.get("filament_detected"),
            "runout_swap_enabled": box.get("runout_swap_enabled"),
        }
        self.state.raw_data["box"] = box

    def is_qidi_box(self) -> bool:
        """True when a QIDI Box was found in the last status poll."""
        return isinstance(self.state.raw_data.get("qidi_box"), dict)

    def _apply_qidi_box(self, status: dict[str, Any]) -> None:
        """Map the QIDI Box state to Printbuddy's AMS units.

        ``box_extras.boxes`` always holds four entries (up to four Boxes per
        printer); ``is_online`` says which are connected. Each Box has four
        slots with ``filament_info`` (material, colour, vendor, QIDI filament
        code). Slots are numbered globally (``slot<box * 4 + i>``, as in
        ``LOAD_FILAMENT_CONTROL SLOT=`` and ``value_t<n>``), so the Printbuddy
        tray id is the QIDI slot number; ``slot16`` is the external spool.

        The firmware's own slot state lives in ``save_variables``
        (``slot<n>``: 0 empty, 1 in the Box, 2 in the extruder, 3 in the
        feeder, negative = error/unknown/pending). It is preferred over
        ``box_extras``: ``box_inserted_<i>`` only says a spool is present, and
        ``loaded_slot`` switches as soon as filament reaches the hub and stays
        there after a failed load, so the active slot is the one in the
        extruder (state 2), else ``slot_sync``. Without ``save_variables``
        both fall back to ``box_extras``.

        ``enable_box`` is not read for display: the firmware sets it per print
        (0 = that print used the external spool), not to switch the Box off.
        """
        box_extras = status.get("box_extras") if isinstance(status, dict) else None
        if not isinstance(box_extras, dict):
            return
        controller = status.get("multi_color_controller") if isinstance(status, dict) else None
        saved = status.get("save_variables") if isinstance(status, dict) else None
        variables = saved.get("variables") if isinstance(saved, dict) else None
        if not isinstance(variables, dict):
            variables = None

        slot_states: dict[int, int | None] = {}
        if variables is not None:
            for number in range(16):
                slot_states[number] = _safe_int(variables.get(f"slot{number}"))
            in_extruder = [number for number, state in slot_states.items() if state == 2]
            active_slot = in_extruder[0] if in_extruder else _qidi_slot_number(variables.get("slot_sync"))
        else:
            active_slot = _qidi_slot_number(box_extras.get("loaded_slot"))

        self.state.tray_now = 255
        ams_units: list[dict[str, Any]] = []
        active_slots: list[str] = []
        online_slots: list[int] = []

        for box_index, unit in enumerate((box_extras.get("boxes") or [])[:4]):
            if not isinstance(unit, dict) or not unit.get("is_online"):
                continue
            filament_info = {
                _safe_int(info.get("index")): info
                for info in unit.get("filament_info") or []
                if isinstance(info, dict) and _safe_int(info.get("index")) is not None
            }
            trays: list[dict[str, Any]] = []
            for position in range(4):
                tray_id = box_index * 4 + position
                online_slots.append(tray_id)
                name = _qidi_slot_label(box_index, position)
                info = filament_info.get(position) or {}
                material = str(info.get("filament_type") or "").strip()
                slot_state = slot_states.get(tray_id)
                if variables is not None and slot_state is not None:
                    spool = slot_state != 0
                else:
                    spool = bool(_safe_int(unit.get(f"box_inserted_{position}")))
                present = spool and bool(material)
                is_active = present and active_slot == tray_id
                if is_active:
                    active_slots.append(name)
                    self.state.tray_now = tray_id
                from_rfid = bool(_safe_int(info.get("info_from_rfid")))
                remain = _safe_int(info.get("filament_per")) if present and from_rfid else None
                trays.append(
                    {
                        "id": position,
                        "slot": name,
                        "tray_type": material if present else "",
                        "tray_sub_brands": str(info.get("filament_str") or "") if present else "",
                        "tray_color": _qidi_color(info.get("color_rgb_str")) if present else None,
                        # -1 = unknown fill level (only RFID spools report one)
                        "remain": remain if remain is not None else -1,
                        "active": is_active,
                        # 11 = spool present, 9 = empty slot (Bambu tray states)
                        "state": 11 if present else 9,
                        "tray_uuid": name,
                        "tag_uid": "",
                        "vendor": str(info.get("vendor_str") or "") if present else "",
                        "qidi_filament_id": str(info.get("filament_id") or "") if present else "",
                        "qidi_slot_state": slot_state,
                        "nozzle_temp_min": _safe_int(info.get("min_temp")) if present else None,
                        "nozzle_temp_max": _safe_int(info.get("max_temp")) if present else None,
                    }
                )
            ams_units.append(
                {
                    "id": box_index,
                    "name": f"QIDI Box {box_index + 1}",
                    "module_type": "qidi_box",
                    "humidity_raw": _safe_int(unit.get("aht20_humidity")),
                    "temp": _safe_int(unit.get("aht20_temp")),
                    "dry_state": _safe_int(unit.get("dry_state")),
                    "dry_end_time": _safe_int(unit.get("end_time")),
                    "tray": trays,
                }
            )

        if not ams_units:
            return
        self.state.raw_data["ams"] = ams_units

        extra = controller.get("extra") if isinstance(controller, dict) else None
        external = extra.get("filament_info") if isinstance(extra, dict) else None
        if isinstance(external, dict) and str(external.get("filament_type") or "").strip():
            self.state.raw_data["vt_tray"] = [
                {
                    "id": 254,
                    "tray_type": str(external.get("filament_type") or ""),
                    "tray_sub_brands": str(external.get("filament_str") or ""),
                    "tray_color": _qidi_color(external.get("color_rgb_str")),
                    "remain": -1,
                    "tag_uid": "",
                    "tray_uuid": "",
                    "vendor": str(external.get("vendor_str") or ""),
                }
            ]

        task = controller.get("task") if isinstance(controller, dict) else None
        self.state.raw_data["qidi_box"] = {
            "type": "qidi_box",
            "active_slot": active_slot,
            "active_slots": active_slots,
            "online_slots": online_slots,
            "loaded_slot": _qidi_slot_number(box_extras.get("loaded_slot")),
            "enable_box": _safe_int(variables.get("enable_box")) if variables is not None else None,
            "tool_mapping": {
                tool: str(variables.get(f"value_t{tool}") or "")
                for tool in range(16)
                if variables is not None and variables.get(f"value_t{tool}")
            },
            # A running Box flow (load/unload/eject) blocks new Box commands.
            "flow_id": task.get("flow_id") if isinstance(task, dict) else None,
            "auto_refill": box_extras.get("auto_refill"),
            "is_tool_change": box_extras.get("is_tool_change"),
        }

    # ------------------------------------------------------------------
    # QIDI Box control. Commands and pitfalls as documented by the Valve Oil
    # project's QIDI Box observations (firmware 01.01.06-01.01.07):
    # - LOAD/UNLOAD_FILAMENT_CONTROL SLOT=<n> take the global slot 0-15.
    # - A slot on no connected Box (also slot 16, the external spool, without
    #   valid saved filament) shuts Klipper down, so only online slots are
    #   ever sent.
    # - FLOW_STOP can hang Klipper's G-code lock; it is never sent.
    # ------------------------------------------------------------------

    def _qidi_box_command(self, script: str) -> bool:
        """Send a QIDI Box command; keep the firmware's refusal text in last_error."""
        self.last_error = None
        try:
            return self.send_gcode(script)
        except httpx.HTTPStatusError as exc:
            self.last_error = _moonraker_error_message(exc)
            logger.warning("QIDI Box command %r refused: %s", script, self.last_error)
            return False

    def _qidi_box_busy(self) -> bool:
        if self.state.state in {"RUNNING", "PAUSE"}:
            self.last_error = "Finish or cancel the current print before changing QIDI Box filament"
            return True
        box = self.state.raw_data.get("qidi_box") or {}
        if box.get("flow_id") is not None:
            self.last_error = "The QIDI Box is still loading or unloading; wait until it is done"
            return True
        return False

    def _qidi_online_slot(self, tray_id: Any) -> int | None:
        slot = _safe_int(tray_id)
        box = self.state.raw_data.get("qidi_box") or {}
        if slot is None or slot not in (box.get("online_slots") or []):
            return None
        return slot

    def _qidi_box_load(self, tray_id: int) -> bool:
        if self._qidi_box_busy():
            return False
        slot = self._qidi_online_slot(tray_id)
        if slot is None:
            self.last_error = f"QIDI Box slot {tray_id} is not on a connected Box"
            return False
        return self._qidi_box_command(f"LOAD_FILAMENT_CONTROL SLOT={slot}")

    def _qidi_box_unload(self, tray_id: int | None = None) -> bool:
        if self._qidi_box_busy():
            return False
        box = self.state.raw_data.get("qidi_box") or {}
        slot = self._qidi_online_slot(tray_id if tray_id is not None else box.get("active_slot"))
        if slot is None:
            self.last_error = "No QIDI Box slot is loaded"
            return False
        return self._qidi_box_command(f"UNLOAD_FILAMENT_CONTROL SLOT={slot}")

    def _apply_qidi_box_print_map(self, ams_mapping: list[int] | None) -> bool:
        """Save the print dialog's tool -> slot choice before the print starts.

        ``ams_mapping[tool]`` is the Printbuddy tray id chosen for tool T<n>
        (-1 = none). QIDI's print start and ``T<n>`` read ``enable_box`` and
        ``value_t<n>``, which otherwise keep whatever the last print left.
        Box slots save ``enable_box`` 1 and ``value_t<n>`` = ``slot<m>``; a
        print that uses only the external spool (254/255) saves
        ``enable_box`` 0, as QIDI's own touchscreen does. Without a choice
        nothing is saved. Mixing the external spool with Box slots is
        refused: QIDI maps the external spool to slot 16, which no tool
        change can reach.
        """
        if not ams_mapping:
            return True
        chosen: dict[int, int] = {}
        for tool, raw in enumerate(ams_mapping[:16]):
            tray = _safe_int(raw)
            if tray is not None and tray >= 0:
                chosen[tool] = tray
        if not chosen:
            return True
        external = {tool for tool, tray in chosen.items() if tray in (254, 255)}
        if external and len(external) != len(chosen):
            self.last_error = "A QIDI print can use either the external spool or Box slots, not both"
            return False
        if external:
            return self._qidi_box_command("SAVE_VARIABLE VARIABLE=enable_box VALUE=0")
        commands = ["SAVE_VARIABLE VARIABLE=enable_box VALUE=1"]
        for tool, tray in sorted(chosen.items()):
            slot = self._qidi_online_slot(tray)
            if slot is None:
                self.last_error = f"QIDI Box slot {tray} chosen for T{tool} is not on a connected Box"
                return False
            commands.append(f"SAVE_VARIABLE VARIABLE=value_t{tool} VALUE='\"slot{slot}\"'")
        return self._qidi_box_command("\n".join(commands))

    def _apply_creality_cfs_box(self, status: dict[str, Any]) -> None:
        box = status.get("box") if isinstance(status, dict) else None
        if not isinstance(box, dict):
            return
        runtime = status.get("box_cfs_runtime") if isinstance(status, dict) else None
        if isinstance(box.get("slots"), list) or (
            isinstance(runtime, dict) and runtime.get("firmware_family") == "k2oh"
        ):
            self._apply_k2_openhost_box(box)
            return

        filament_rack = status.get("filament_rack") if isinstance(status, dict) else None
        sensor = status.get("filament_switch_sensor filament_sensor") if isinstance(status, dict) else None
        material_by_slot = _creality_cfs_material_lookup(box.get("same_material"))
        ams_units: list[dict[str, Any]] = []
        active_slots: list[str] = []
        self.state.tray_now = 255

        for ams_id, unit_name in enumerate(("T1", "T2", "T3", "T4")):
            unit = box.get(unit_name)
            if not isinstance(unit, dict) or str(unit.get("state") or "").lower() != "connect":
                continue

            active_letter = _normalize_creality_active_letter(unit.get("filament"))
            humidity = _safe_int(unit.get("dry_and_humidity"))
            temperature = _safe_int(unit.get("temperature"))
            trays: list[dict[str, Any]] = []

            for tray_id, letter in enumerate(("A", "B", "C", "D")):
                slot = f"{unit_name}{letter}"
                remain = _safe_int(_list_value(unit.get("remain_len"), tray_id))
                material_code = str(_list_value(unit.get("material_type"), tray_id, "") or "").strip()
                color = _normalize_creality_cfs_color(_list_value(unit.get("color_value"), tray_id))
                vendor = _list_value(unit.get("vender"), tray_id, "")
                material_name = material_by_slot.get(slot) or (material_code if material_code not in {"", "-1"} else "")
                is_active = active_letter == letter
                if is_active:
                    active_slots.append(slot)
                    self.state.tray_now = ams_id * 4 + tray_id
                trays.append(
                    {
                        "id": tray_id,
                        "slot": slot,
                        "tray_type": material_name,
                        "material_code": material_code,
                        "tray_color": color,
                        "remain": remain,
                        "active": is_active,
                        "state": 11,
                        "tray_uuid": slot,
                        "tag_uid": "",
                        "vendor": vendor,
                    }
                )

            ams_units.append(
                {
                    "id": ams_id,
                    "name": f"CFS {unit_name}",
                    "humidity": humidity,
                    "temp": temperature,
                    "state": unit.get("state"),
                    "mode": unit.get("mode"),
                    "version": unit.get("version"),
                    "sn": unit.get("sn"),
                    "tray": trays,
                }
            )

        if not ams_units:
            return

        self.state.raw_data["ams"] = ams_units
        self.state.raw_data["cfs"] = {
            "type": "creality_cfs",
            "state": box.get("state"),
            "enabled": box.get("enable"),
            "auto_refill": box.get("auto_refill"),
            "active_slots": active_slots,
            "filament_detected": sensor.get("filament_detected") if isinstance(sensor, dict) else None,
        }
        self.state.raw_data["box"] = box
        if isinstance(filament_rack, dict):
            self.state.raw_data["filament_rack"] = filament_rack

    def _apply_snapmaker_u1_status(self, status: dict[str, Any]) -> None:
        if not isinstance(status, dict):
            return

        cavity = status.get("temperature_sensor cavity")
        if isinstance(cavity, dict):
            self.state.temperatures["chamber"] = _heater_temperature(cavity)
            self.state.temperatures["chamber_target"] = _heater_target(cavity)
            self.state.temperatures["temperature_sensor cavity"] = cavity

        extruder_names = ["extruder", "extruder1", "extruder2", "extruder3"]
        nozzles: list[NozzleInfo] = []
        for index, name in enumerate(extruder_names):
            extruder = status.get(name)
            if not isinstance(extruder, dict):
                continue
            nozzle = NozzleInfo(nozzle_diameter=str(extruder.get("nozzle_diameter") or ""))
            nozzles.append(nozzle)
            suffix = "" if index == 0 else f"_{index + 1}"
            self.state.temperatures[f"nozzle{suffix}"] = _heater_temperature(extruder)
            self.state.temperatures[f"nozzle{suffix}_target"] = _heater_target(extruder)
            self.state.temperatures[f"nozzle{suffix}_heating"] = _is_heating(extruder)
        if nozzles:
            self.state.nozzles = nozzles

        toolhead = status.get("toolhead")
        active_extruder_name = toolhead.get("extruder") if isinstance(toolhead, dict) else None
        active_index: int | None = None
        if isinstance(active_extruder_name, str) and active_extruder_name in extruder_names:
            active_index = extruder_names.index(active_extruder_name)
        self.state.active_extruder = active_index if active_index is not None else -1

        task_config = status.get("print_task_config") if isinstance(status.get("print_task_config"), dict) else {}
        feed_slots: dict[int, dict[str, Any]] = {}
        for module_name in ("filament_feed left", "filament_feed right"):
            module = status.get(module_name)
            if not isinstance(module, dict):
                continue
            for key, values in module.items():
                if not isinstance(values, dict) or not key.startswith("extruder"):
                    continue
                raw_index = key.removeprefix("extruder")
                extruder_index = _safe_int(raw_index) if raw_index else 0
                if extruder_index is None:
                    continue
                metadata = _snapmaker_u1_filament_metadata(values)
                task_metadata = _snapmaker_u1_task_filament_metadata(task_config, extruder_index)
                detected = bool(values.get("filament_detected"))
                channel_state = str(values.get("channel_state") or "").strip().lower()
                channel_action_state = str(values.get("channel_action_state") or "").strip().lower()
                loaded_to_extruder = channel_state == "load_finish" or channel_action_state == "load_finish"
                material = task_metadata.get("material") or metadata["material"] or ("Unknown" if detected else "")
                # RFID/feed payloads often omit remain; use -1 (unknown) so the UI
                # does not treat a missing value as 0% empty. Spoolman enrichment
                # below overwrites this when filament_spool_id is present.
                remain = metadata["remain"] if metadata.get("remain") is not None else -1
                feed_slots[extruder_index] = {
                    "id": extruder_index,
                    "slot": f"U1-E{extruder_index}",
                    "tray_type": material,
                    "tray_sub_brands": task_metadata.get("subtype") or metadata["subtype"],
                    "tray_color": task_metadata.get("color") or metadata["color"],
                    "remain": remain,
                    "remaining_weight": metadata["remaining_weight"],
                    "weight": metadata["weight"],
                    "active": active_index is not None and extruder_index == active_index,
                    "state": 11 if detected else 9,
                    "tray_uuid": f"snapmaker-u1-e{extruder_index}",
                    "tag_uid": str(values.get("CARD_UID") or values.get("card_uid") or ""),
                    "vendor": task_metadata.get("vendor") or metadata["vendor"],
                    "filament_detected": detected,
                    "loaded_to_feeder": detected,
                    "loaded_to_extruder": loaded_to_extruder,
                    "module": module_name.removeprefix("filament_feed "),
                    "channel_state": values.get("channel_state"),
                    "channel_action_state": values.get("channel_action_state"),
                    "channel_error": values.get("channel_error"),
                    "filament_source": task_metadata.get("source") or "unknown",
                    "filament_official": task_metadata.get("official"),
                    "filament_edit": task_metadata.get("edited"),
                    "filament_sku": task_metadata.get("sku"),
                    "filament_exist": task_metadata.get("exists"),
                    "filament_spool_id": task_metadata.get("spool_id"),
                    "raw": values,
                }

        for name, values in status.items():
            if not isinstance(values, dict) or name in {"filament_feed left", "filament_feed right"}:
                continue
            lowered = name.lower()
            if not any(token in lowered for token in ("snapmaker", "spool", "rfid", "nfc")):
                continue
            metadata = _snapmaker_u1_filament_metadata(values)
            extruder_index = _safe_int(
                _snapmaker_first_value(values, ("extruder", "extruder_index", "tool", "tool_index", "slot", "tray"))
            )
            if extruder_index is None:
                continue
            slot = feed_slots.setdefault(
                extruder_index,
                {
                    "id": extruder_index,
                    "slot": f"U1-E{extruder_index}",
                    "active": active_index is not None and extruder_index == active_index,
                    "state": 11,
                    "tray_uuid": f"snapmaker-u1-e{extruder_index}",
                    "tag_uid": "",
                },
            )
            if metadata["material"]:
                slot["tray_type"] = metadata["material"]
            if metadata["subtype"]:
                slot["tray_sub_brands"] = metadata["subtype"]
            if metadata["color"]:
                slot["tray_color"] = metadata["color"]
            if metadata["remain"] is not None:
                slot["remain"] = metadata["remain"]
            if metadata["remaining_weight"] is not None:
                slot["remaining_weight"] = metadata["remaining_weight"]
            if metadata["weight"] is not None:
                slot["weight"] = metadata["weight"]
            if metadata["vendor"]:
                slot["vendor"] = metadata["vendor"]
            slot["raw_spool"] = values

        if feed_slots:
            trays = [feed_slots[index] for index in sorted(feed_slots)]
            spool_ids = {
                sid for tray in trays if (sid := _safe_int(tray.get("filament_spool_id"))) is not None and sid > 0
            }
            if spool_ids:
                remain_by_id = self._spoolman_remain_by_id(spool_ids)
                for tray in trays:
                    sid = _safe_int(tray.get("filament_spool_id"))
                    if sid is None or sid not in remain_by_id:
                        continue
                    info = remain_by_id[sid]
                    tray["remain"] = info["remain"]
                    tray["remaining_weight"] = info["remaining_weight"]
                    if info.get("brand"):
                        tray["filament_spool_brand"] = info["brand"]
                    if info.get("material"):
                        tray["filament_spool_material"] = info["material"]
                    if info.get("color_name"):
                        tray["filament_spool_color_name"] = info["color_name"]
            active_slots = [tray["slot"] for tray in trays if tray.get("active")]
            loaded_to_extruder_slots = [tray["slot"] for tray in trays if tray.get("loaded_to_extruder")]
            loaded_to_feeder_slots = [tray["slot"] for tray in trays if tray.get("loaded_to_feeder")]
            self.state.tray_now = active_index if active_index is not None else 255
            self.state.raw_data["ams"] = [
                {
                    "id": 0,
                    "name": "Snapmaker U1 Feeders",
                    "tray": trays,
                    "module_type": "snapmaker_u1",
                }
            ]
            self.state.raw_data["snapmaker_u1"] = {
                "type": "snapmaker_u1",
                "active_extruder": active_index,
                "active_slots": active_slots,
                "loaded_to_feeder_slots": loaded_to_feeder_slots,
                "loaded_to_extruder_slots": loaded_to_extruder_slots,
                "print_task_config": task_config,
                "feed_modules": {
                    key: status.get(key)
                    for key in ("filament_feed left", "filament_feed right")
                    if isinstance(status.get(key), dict)
                },
            }

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        response = self._http_post(
            urljoin(self.base_url, path.lstrip("/")), json=payload, headers=self._headers, timeout=self.timeout
        )
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict) and isinstance(data.get("result"), dict):
            return data["result"]
        return data if isinstance(data, dict) else {"value": data}

    def list_files(self, path: str = "/", *, storage: str | None = None) -> list[dict[str, Any]]:
        roots = [storage] if storage else ["gcodes", "local", "sdcard"]
        normalized = self._normalize_gcodes_path(path)
        last_error: Exception | None = None
        saw_successful_root = False
        for root_candidate in roots:
            if not root_candidate:
                continue
            root = str(root_candidate).strip().strip("/") or "gcodes"
            query = f"server/files/list?root={quote(root)}"
            if normalized:
                query += f"&path={quote(normalized)}"
            try:
                result = self._get(query)
            except Exception as exc:  # noqa: BLE001 - try alternate Moonraker roots below
                last_error = exc
                continue
            entries = result.get("result", result) if isinstance(result, dict) else result
            saw_successful_root = True
            if isinstance(entries, dict):
                entries = entries.get("files") or entries.get("children") or []
            files = self._normalize_file_entries(entries, normalized)
            if files or storage:
                return files
        if last_error and not saw_successful_root:
            raise last_error
        return []

    def upload_file(
        self, local_path: Path, remote_path: str, *, overwrite: bool = False, storage: str | None = None
    ) -> bool:  # noqa: ARG002
        root = str(storage or "gcodes").strip().strip("/") or "gcodes"
        target = self._normalize_gcodes_path(remote_path) or local_path.name
        with open(local_path, "rb") as fh:
            response = self._http_post(
                urljoin(self.base_url, "server/files/upload"),
                data={"root": root, "path": target.rsplit("/", 1)[0] if "/" in target else ""},
                files={"file": (target.rsplit("/", 1)[-1], fh, "application/octet-stream")},
                headers=self._headers,
                timeout=max(self.timeout, 60.0),
            )
        response.raise_for_status()
        return True

    def connect(self) -> None:
        self._invalidate_objects_cache()
        last_exc: Exception | None = None
        for candidate in self.base_url_candidates:
            try:
                info = self._get("server/info", base_url=candidate)
                self.base_url = candidate
                break
            except Exception as exc:  # noqa: BLE001 - retry with fallback candidate, then re-raise final cause
                last_exc = exc
        else:
            assert last_exc is not None
            raise last_exc
        self.state.connected = True
        self.state.state = _map_moonraker_state(info.get("klippy_state") or info.get("state") or "connected")
        self.state.raw_status = info
        self.state.raw_data = info
        try:
            self.request_status_update()
        except Exception:
            # ``server/info`` proved Moonraker is reachable. A transient object
            # query failure should not make the saved printer appear offline;
            # the next status poll will retry and update the details.
            self.state.connected = True

    def disconnect(self, timeout: float = 0) -> None:  # noqa: ARG002 - kept for Bambu client compatibility
        self.state.connected = False
        self._invalidate_objects_cache()
        self._close_http_client()

    def check_staleness(self) -> bool:
        try:
            self.request_status_update()
        except Exception:
            self.state.connected = False
        return self.state.connected

    def _active_gcode_filename(self) -> str:
        filename = str(self.state.gcode_file or "").strip().lstrip("/")
        if filename:
            return filename
        raw_data = self.state.raw_data if isinstance(self.state.raw_data, dict) else {}
        virtual_sdcard = raw_data.get("virtual_sdcard") if isinstance(raw_data.get("virtual_sdcard"), dict) else {}
        print_stats = raw_data.get("print_stats") if isinstance(raw_data.get("print_stats"), dict) else {}
        return str(virtual_sdcard.get("file_path") or print_stats.get("filename") or "").strip().lstrip("/")

    def get_file_metadata(self, filename: str) -> dict[str, Any]:
        """Fetch and normalize Moonraker's slicer metadata for a G-code file."""
        normalized_name = self._normalize_gcodes_path(filename)
        if not normalized_name:
            return {}
        raw = self._get(f"server/files/metadata?filename={quote(normalized_name, safe='')}")
        return normalize_moonraker_file_metadata(raw, normalized_name)

    def refresh_current_file_metadata(self) -> dict[str, Any]:
        """Return normalized Moonraker metadata for the active G-code file.

        Fetched once per print and cached for the completion payload. Never
        raises so archive/notification paths are not interrupted by a metadata
        hiccup.
        """
        filename = self._active_gcode_filename()
        if not filename:
            return {}
        if self._current_file_metadata_name == filename and self._current_file_metadata:
            return dict(self._current_file_metadata)
        try:
            metadata = self.get_file_metadata(filename)
        except Exception as exc:  # noqa: BLE001 - metadata is best-effort
            logger.debug("Moonraker file metadata lookup failed for %s: %s", filename, exc)
            return {}
        self._current_file_metadata = metadata
        self._current_file_metadata_name = filename
        return dict(metadata)

    def download_thumbnail(self, thumbnail_path: str) -> bytes | None:
        """Download a slicer thumbnail extracted by Moonraker (``.thumbs/...``)."""
        try:
            return self.download_file(thumbnail_path)
        except Exception as exc:  # noqa: BLE001 - thumbnail is best-effort
            logger.debug("Moonraker thumbnail download failed for %s: %s", thumbnail_path, exc)
            return None

    def _build_lifecycle_payload(self) -> dict[str, Any]:
        filename = self.state.subtask_name or self.state.current_print or self.state.gcode_file or "Unknown"
        payload: dict[str, Any] = {
            "filename": filename,
            "subtask_name": filename,
            "progress": self.state.progress,
            "remaining_time": self.state.remaining_time * 60 if self.state.remaining_time else None,
            "status": self.state.state,
            "raw_data": self.state.raw_data,
        }
        metadata = self.refresh_current_file_metadata() if filename != "Unknown" else {}
        if metadata:
            payload["file_metadata"] = metadata
        print_stats = self.state.raw_data.get("print_stats") if isinstance(self.state.raw_data, dict) else None
        if isinstance(print_stats, dict):
            used_mm = _safe_float(print_stats.get("filament_used"))
            if used_mm is not None and used_mm >= 0:
                payload["actual_filament_used_mm"] = round(used_mm, 2)
        return payload

    def _timelapse_layer(self) -> int:
        """Layer index that drives layer-timelapse frame captures (#89).

        Klipper firmwares that fill ``print_stats.info.current_layer`` (via
        SET_PRINT_STATS_INFO) report real layers. Others -- the Snapmaker U1
        among them -- leave it at 0, so the timelapse never got a trigger.
        For those, derive a stand-in from print progress: the slicer's layer
        count when Moonraker's file metadata has one, else 1 % steps. This is
        only a capture trigger; ``state.layer_num`` stays what the printer said.
        """
        if self.state.layer_num > 0:
            return self.state.layer_num
        progress = self.state.progress
        if not isinstance(progress, (int, float)) or progress <= 0:
            return 0
        total = self.state.total_layers
        if total <= 0:
            metadata_total = self._current_file_metadata.get("total_layers")
            total = metadata_total if isinstance(metadata_total, int) and metadata_total > 0 else 0
        if total > 0:
            return min(total, int(progress / 100.0 * total) + 1)
        return int(progress) + 1

    def _emit_layer_change(self) -> None:
        if not self.on_layer_change or self.state.state != "RUNNING":
            return
        layer = self._timelapse_layer()
        if layer > self._last_emitted_layer:
            self._last_emitted_layer = layer
            self.on_layer_change(layer)

    def _emit_status_callbacks(self, previous_state: str | None) -> None:
        if self.on_state_change:
            self.on_state_change(self.state)

        bed_temp = self.state.temperatures.get("bed") if self.state.temperatures else None
        if isinstance(bed_temp, (int, float)) and bed_temp != self._last_bed_temp:
            self._last_bed_temp = float(bed_temp)
            if self.on_bed_temp_update:
                self.on_bed_temp_update(float(bed_temp))

        current_state = self.state.state
        previous_running = previous_state in {"RUNNING", "PAUSE"}
        current_running = current_state in {"RUNNING", "PAUSE"}

        # Do not fire a synthetic start on the very first poll. If Printbuddy
        # starts while a printer is already running, the restart-recovery path
        # owns that case; this edge detector is for new Moonraker transitions.
        if previous_state is not None and not previous_running and current_running:
            self._current_print_started_at = time.monotonic()
            self._last_running_progress = 0.0
            # A re-uploaded file may reuse the old name; fetch fresh metadata per print.
            self._current_file_metadata = {}
            self._current_file_metadata_name = None
            self._last_emitted_layer = 0
            if self.on_print_start:
                self.on_print_start(self._build_lifecycle_payload())
        elif previous_running and not current_running:
            payload = self._build_lifecycle_payload()
            if self._current_print_started_at is not None:
                payload["actual_time_seconds"] = max(1, int(time.monotonic() - self._current_print_started_at))
                self._current_print_started_at = None
            if current_state == "FAILED":
                payload["status"] = "failed"
            elif current_state == "FINISH":
                payload["status"] = "completed"
            elif current_state == "IDLE":
                payload["status"] = self._resolve_idle_job_status(payload.get("filename"))
            else:
                payload["status"] = "stopped"
            if self.on_print_complete:
                self.on_print_complete(payload)

        if current_running:
            self._emit_layer_change()

    def _last_history_job_status(self, filename: str | None) -> str | None:
        """Return Moonraker's recorded end status for the most recent job.

        Moonraker's job history records ``completed`` / ``cancelled`` / ``error``
        from Klipper's own ``print_stats`` transitions, so it stays accurate
        even when the poll missed the short-lived ``complete`` state. Returns
        ``None`` when history is unavailable, still in progress, or belongs to
        a different file.
        """
        try:
            result = self._get("server/history/list?limit=1&order=desc")
        except Exception as exc:  # noqa: BLE001 - history component is optional
            logger.debug("Moonraker job history lookup failed: %s", exc)
            return None
        jobs = result.get("jobs") if isinstance(result, dict) else None
        if not isinstance(jobs, list) or not jobs or not isinstance(jobs[0], dict):
            return None
        job = jobs[0]
        status = str(job.get("status") or "").lower()
        if not status or status == "in_progress":
            return None
        job_file = str(job.get("filename") or "")
        if filename and filename != "Unknown" and job_file:
            if job_file.lstrip("/").rsplit("/", 1)[-1] != str(filename).lstrip("/").rsplit("/", 1)[-1]:
                return None
        return status

    def _resolve_idle_job_status(self, filename: str | None) -> str:
        """Classify a RUNNING/PAUSE -> IDLE transition as completed or stopped."""
        history_status = self._last_history_job_status(filename)
        if history_status == "completed":
            return "completed"
        if history_status == "cancelled":
            return "stopped"
        if history_status in {"error", "klippy_shutdown", "klippy_disconnect"}:
            return "failed"
        return "completed" if self._last_running_progress >= 99 else "stopped"

    @serialized_status_update
    def request_status_update(self) -> bool:
        previous_state = self._last_state if self._has_status_sample else None
        try:
            status = self._query_objects(
                ["webhooks", "print_stats", "virtual_sdcard", "display_status", "extruder", "heater_bed"]
            )
        except Exception:
            # Moonraker/Klippy may have restarted with a different config.
            self._invalidate_objects_cache()
            raise
        webhooks = status.get("webhooks") if isinstance(status, dict) else None
        if isinstance(webhooks, dict) and str(webhooks.get("state") or "ready").lower() != "ready":
            # Klippy is starting up/shutdown: its object list is incomplete.
            self._invalidate_objects_cache()
        try:
            available_objects = self._available_objects()
        except Exception:  # noqa: BLE001 - optional object discovery must not break core status polling
            available_objects = []
        fan_status = self._query_fan_status(available_objects)
        if fan_status:
            status.update(fan_status)
        cfs_status = self._query_cfs_status(available_objects)
        if cfs_status:
            status.update(cfs_status)
        qidi_box_status = self._query_qidi_box_status(available_objects)
        if qidi_box_status:
            status.update(qidi_box_status)
        snapmaker_u1_status = self._query_snapmaker_u1_status(available_objects)
        if snapmaker_u1_status:
            status.update(snapmaker_u1_status)
        generic_tool_objects = [
            name
            for name in available_objects
            if _GENERIC_KLIPPER_EXTRUDER_RE.fullmatch(name)
            or name in {"toolhead", "gcode_move"}
            or re.fullmatch(r"filament_switch_sensor (?:filament|docked|path_?)\d+", name)
        ]
        if generic_tool_objects:
            try:
                status.update(self._query_objects(generic_tool_objects))
            except Exception:  # noqa: BLE001 - optional tool telemetry must not break core status polling
                pass
        chamber_status = self._query_chamber_status(available_objects)
        if chamber_status:
            status.update(chamber_status)
        self.state.connected = True
        self.state.raw_status = status
        self.state.raw_data = status
        self._apply_creality_cfs_box(status)
        self._apply_qidi_box(status)

        print_stats = status.get("print_stats", {}) if isinstance(status, dict) else {}
        virtual_sdcard = status.get("virtual_sdcard", {}) if isinstance(status, dict) else {}
        display_status = status.get("display_status", {}) if isinstance(status, dict) else {}

        raw_state = print_stats.get("state") or self.state.state
        self.state.state = _map_moonraker_state(raw_state)
        reported_file = print_stats.get("filename") or virtual_sdcard.get("file_path")
        if reported_file:
            self.state.gcode_file = str(reported_file)
            self.state.current_print = self.state.gcode_file
            self.state.subtask_name = self.state.gcode_file

        print_info = print_stats.get("info")
        if isinstance(print_info, dict):
            current_layer = _safe_int(print_info.get("current_layer"))
            total_layers = _safe_int(print_info.get("total_layer") or print_info.get("total_layers"))
            if current_layer is not None:
                self.state.layer_num = current_layer
            if total_layers is not None:
                self.state.total_layers = total_layers

        raw_progress = _moonraker_progress_percent(virtual_sdcard, display_status)
        if self.state.state == "FINISH":
            self.state.progress = 100.0
            self.state.remaining_time = 0
        elif self.state.state in {"IDLE", "FAILED"}:
            self.state.progress = 0.0
            self.state.remaining_time = 0
        else:
            self.state.progress = raw_progress
            self.state.remaining_time = _remaining_minutes(print_stats, self.state.progress)
        self.state.temperatures = _moonraker_temperatures(status)
        self._apply_snapmaker_u1_status(status)
        tool_slots = _generic_moonraker_tool_slots(status)
        if tool_slots:
            self.state.raw_data["tool_slots"] = tool_slots
            self.state.active_extruder = next((slot["id"] for slot in tool_slots if slot["active"]), -1)
            self.state.nozzles = [NozzleInfo(nozzle_diameter=slot["nozzle_diameter"]) for slot in tool_slots]
        else:
            self.state.raw_data.pop("tool_slots", None)
        position, z_offset = _moonraker_motion(status)
        if position is not None:
            self.state.raw_data["position"] = position
        else:
            self.state.raw_data.pop("position", None)
        if z_offset is not None:
            self.state.raw_data["z_offset"] = z_offset
        else:
            self.state.raw_data.pop("z_offset", None)
        self._apply_chamber_status(status, available_objects)
        _apply_moonraker_fans(self.state, status)
        self._emit_status_callbacks(previous_state)
        if self.state.state in {"RUNNING", "PAUSE"}:
            self._last_running_progress = self.state.progress
        self._last_state = self.state.state
        self._has_status_sample = True
        return True

    def download_file(self, remote_path: str) -> bytes | None:
        normalized = self._normalize_gcodes_path(remote_path)
        response = self._http_get(
            urljoin(self.base_url, f"server/files/gcodes/{normalized}"),
            headers=self._headers,
            timeout=max(self.timeout, 60.0),
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.content

    def download_file_to(self, remote_path: str, dest: Path, *, max_bytes: int | None = None) -> int | None:
        """Stream a G-code file from Moonraker into ``dest``.

        Returns the size written, or None when the file is not on the printer
        or is larger than ``max_bytes`` (``dest`` is removed then). Streaming
        keeps large G-code files out of memory.
        """
        normalized = self._normalize_gcodes_path(remote_path)
        url = urljoin(self.base_url, f"server/files/gcodes/{quote(normalized)}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        written = 0
        try:
            with self._http_client().stream(
                "GET", url, headers=self._headers, timeout=max(self.timeout, 120.0)
            ) as response:
                if response.status_code == 404:
                    return None
                response.raise_for_status()
                declared = _safe_int(response.headers.get("content-length"))
                if max_bytes is not None and declared is not None and declared > max_bytes:
                    return None
                with dest.open("wb") as handle:
                    for chunk in response.iter_bytes(1024 * 1024):
                        written += len(chunk)
                        if max_bytes is not None and written > max_bytes:
                            handle.close()
                            dest.unlink(missing_ok=True)
                            return None
                        handle.write(chunk)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        return written

    def delete_file(self, remote_path: str, *, storage: str | None = None) -> bool:
        root = str(storage or "gcodes").strip().strip("/") or "gcodes"
        normalized = self._normalize_gcodes_path(remote_path)
        self._post("server/files/delete_file", {"path": f"{root}/{normalized}"})
        return True

    def send_gcode(self, script: str) -> bool:
        if not script.strip():
            return False
        try:
            self._post("printer/gcode/script", {"script": script})
        except httpx.ReadTimeout:
            # K2 Plus / Creality Moonraker can execute long-running commands such
            # as G28 and still miss the short HTTP response window. Refresh status
            # once; if Moonraker is reachable afterwards, treat the command as
            # accepted rather than surfacing a false UI failure.
            self.request_status_update()
        return True

    def set_nozzle_temperature(self, target: int | float) -> bool:
        return self.send_gcode(f"M104 S{int(target)}")

    def set_bed_temperature(self, target: int | float) -> bool:
        return self.send_gcode(f"M140 S{int(target)}")

    def set_fan_speed(self, fan: str, speed: int) -> bool:
        normalized_fan = fan.strip().lower().replace("-", "_")
        clamped_speed = max(0, min(100, int(speed)))
        target_object = self._target_fan_object(normalized_fan)
        if target_object is None:
            raise ValueError(f"Fan '{fan}' is not available for this Moonraker printer")
        if target_object == "fan":
            return self.send_gcode(f"M106 S{round(clamped_speed * 255 / 100)}")
        if target_object.startswith("fan_generic "):
            klipper_fan_name = target_object.removeprefix("fan_generic ")
            return self.send_gcode(f"SET_FAN_SPEED FAN={klipper_fan_name} SPEED={clamped_speed / 100:.2f}")
        raise ValueError(f"Fan '{fan}' is not controllable through Moonraker")

    def set_chamber_temperature(self, target: int | float) -> bool:
        """Set the chamber heater target; 0 turns the heater off.

        Uses the printer's own ``M141`` macro when defined (QIDI clamps the
        target there), otherwise ``SET_HEATER_TEMPERATURE``. The target is
        always clamped to the heater's configured ``max_temp``.
        """
        available = self._available_objects()
        heater = self._chamber_heater_object(available)
        if heater is None:
            raise ValueError("This Moonraker printer has no chamber heater")
        max_temp = self._chamber_max_temperature(heater)
        clamped = max(0, int(target))
        if max_temp is not None:
            clamped = min(clamped, int(max_temp))
        macros = {name.lower() for name in available if name.lower().startswith("gcode_macro ")}
        if "gcode_macro m141" in macros:
            sent = self.send_gcode(f"M141 S{clamped}")
        else:
            heater_name = heater.removeprefix("heater_generic ")
            sent = self.send_gcode(f"SET_HEATER_TEMPERATURE HEATER={heater_name} TARGET={clamped}")
        if sent:
            self.state.temperatures["chamber_target"] = float(clamped)
        return sent

    def set_chamber_light(self, on: bool) -> bool:
        light = self._chamber_light_object(self._available_objects())
        if light is None:
            return False
        pin_name = light.removeprefix("output_pin ")
        sent = self.send_gcode(f"SET_PIN PIN={pin_name} VALUE={1 if on else 0}")
        if sent:
            self.state.chamber_light = bool(on)
        return sent

    def home_axes(self, axes: list[str] | None = None) -> bool:
        script = ("G28 " + " ".join(a.upper() for a in axes)) if axes else "G28"
        return self.send_gcode(script)

    def extrude(self, length: float, speed: int = 300) -> bool:
        return self.send_gcode(f"M83\nG1 E{length:.2f} F{speed}\nM82")

    def ams_load_filament(self, tray_id: int, extruder_id: int | None = None) -> bool:  # noqa: ARG002
        """Load/select a Creality CFS slot using the hardware-verified M8200 path."""
        if self.is_k2_openhost_cfs():
            return self._openhost_load(tray_id)
        if self.is_qidi_box():
            return self._qidi_box_load(tray_id)
        if _creality_cfs_slot_name(tray_id) is None:
            return False
        # Klipper's legacy M-code parser has no ``KEY=VALUE`` form: ``I=6`` is
        # ignored and the macro falls back to slot 0 (T1A). Use ``I6``.
        script = f"M8200 P\nM8200 L I{int(tray_id)}\nM8200 O"
        if not self._toolhead_fully_homed():
            # M8200 aborts with "Must home axis first" on an idle, unhomed printer.
            script = f"G28\n{script}"
        return self.send_gcode(script)

    def _toolhead_fully_homed(self) -> bool:
        """True unless Klipper reports X/Y/Z as not all homed.

        If the state cannot be read we assume homed and keep the previous
        behaviour rather than homing a printer on a guess.
        """
        try:
            toolhead = self._query_objects(["toolhead"]).get("toolhead")
        except Exception:  # noqa: BLE001 - best effort, never block a load on it
            return True
        if not isinstance(toolhead, dict) or "homed_axes" not in toolhead:
            return True
        return set("xyz") <= set(str(toolhead.get("homed_axes") or "").lower())

    def ams_unload_filament(self, tray_id: int | None = None) -> bool:
        """Unload the currently loaded Creality CFS filament using M8200."""
        if self.is_k2_openhost_cfs():
            return self._openhost_unload()
        if self.is_qidi_box():
            return self._qidi_box_unload(tray_id)
        if tray_id is not None and _creality_cfs_slot_name(int(tray_id)) is None:
            return False
        return self.send_gcode("M8200 P\nM8200 C\nM8200 R\nM8200 O")

    def ams_refresh_tray(self, ams_id: int, slot_id: int) -> tuple[bool, str]:  # noqa: ARG002
        """CFS RFID refresh is disabled after real K2 firmware crash reports."""
        return False, "CFS RFID refresh is disabled for Creality K2 printers"

    def adjust_z_offset(self, amount: float) -> bool:
        return self.send_gcode(f"SET_GCODE_OFFSET Z_ADJUST={amount} MOVE=1")

    def save_config(self) -> bool:
        return self.send_gcode("SAVE_CONFIG")

    def _is_snapmaker_u1(self) -> bool:
        """True when live status has already identified this Moonraker as a U1."""
        snapmaker = self.state.raw_data.get("snapmaker_u1")
        if isinstance(snapmaker, dict) and snapmaker.get("type") == "snapmaker_u1":
            return True
        for ams_unit in self.state.raw_data.get("ams") or []:
            if isinstance(ams_unit, dict) and ams_unit.get("module_type") == "snapmaker_u1":
                return True
        return False

    def _apply_snapmaker_u1_extruder_map(self, ams_mapping: list[int] | None) -> bool:
        """Send the print dialog's slicer slot -> toolhead choice before start.

        ``ams_mapping[config]`` is the Printbuddy tray id for that slicer filament
        (-1 = unmatched). On a U1 unit 0 that tray id is the physical extruder
        index. The firmware remaps ``T`` commands from this map and refuses
        ``SET_PRINT_*`` once a print is running, so the script must land before
        ``printer/print/start``. Empty / all-unmapped lists start without a map.
        """
        if not ams_mapping:
            return True
        pairs: list[tuple[int, int]] = []
        used: list[int] = []
        for config, raw in enumerate(ams_mapping):
            tray = _safe_int(raw)
            if tray is None or tray < 0 or tray >= _SNAPMAKER_U1_TOOLHEADS:
                continue
            pairs.append((config, tray))
            if tray not in used:
                used.append(tray)
        if not pairs:
            return True
        script = "\n".join(
            [f"SET_PRINT_EXTRUDER_MAP CONFIG_EXTRUDER={config} MAP_EXTRUDER={tray}" for config, tray in pairs]
            + ["SET_PRINT_USED_EXTRUDERS EXTRUDERS=" + ",".join(str(tray) for tray in used)]
        )
        try:
            if not self.send_gcode(script):
                self.last_error = "Failed to send U1 extruder map"
                return False
        except httpx.HTTPStatusError as exc:
            self.last_error = _moonraker_error_message(exc)
            logger.warning("Snapmaker U1 extruder map refused: %s", self.last_error)
            return False
        return True

    def start_print(self, filename: str, plate_id: int = 1, **kwargs: Any) -> bool:  # noqa: ARG002
        normalized = self._normalize_gcodes_path(filename)
        self.last_error = None
        if self.is_k2_openhost_cfs() and not self._apply_openhost_print_map(normalized, kwargs.get("ams_mapping")):
            return False
        if self.is_qidi_box() and not self._apply_qidi_box_print_map(kwargs.get("ams_mapping")):
            return False
        if not self._prepare_creality_cfs_slot_for_print(kwargs.get("ams_mapping")):
            return False
        if self._is_snapmaker_u1() and not self._apply_snapmaker_u1_extruder_map(kwargs.get("ams_mapping")):
            return False
        try:
            self._post("printer/print/start", {"filename": normalized})
        except httpx.ReadTimeout:
            # Some Moonraker/Elegoo stacks accept the start command and begin
            # printing, but do not return headers before the short control
            # timeout expires. Verify printer state before surfacing a false
            # background-dispatch failure.
            try:
                self.request_status_update()
            except Exception:
                raise
            current = self.state.current_print or self.state.gcode_file or ""
            if self.state.state == "RUNNING" or current.endswith(normalized):
                return True
            raise
        return True

    def _confirm_state_after_rejection(
        self,
        exc: httpx.HTTPStatusError,
        accepted_states: set[str] | None = None,
        *,
        rejected_states: set[str] | None = None,
    ) -> bool:
        """Decide what a Moonraker HTTP 400 on a print-control command means.

        A 400 can be an external state race (someone paused from the printer
        screen between our last poll and this command) or a genuine command
        rejection. Refresh status and only report success when the printer is
        already in the requested target state; otherwise re-raise the original
        error so the caller sees the rejection.
        """
        try:
            self.request_status_update()
        except Exception as refresh_exc:  # noqa: BLE001 - surface the original rejection, not the refresh failure
            logger.warning("Moonraker status refresh after HTTP 400 failed: %s", refresh_exc)
            raise exc from refresh_exc
        state = self.state.state
        if accepted_states is not None and state in accepted_states:
            return True
        if rejected_states is not None and state not in rejected_states:
            return True
        raise exc

    def _post_control(
        self, path: str, accepted_states: set[str] | None = None, *, rejected_states: set[str] | None = None
    ) -> bool:
        try:
            self._post(path, {})
        except httpx.HTTPStatusError as exc:
            if exc.response is not None and exc.response.status_code == 400:
                return self._confirm_state_after_rejection(exc, accepted_states, rejected_states=rejected_states)
            raise
        return True

    def stop_print(self) -> bool:
        if self._has_status_sample and self.state.state not in _MOONRAKER_ACTIVE_PRINT_STATES:
            return True
        # Success after a 400 only if the printer is no longer printing.
        return self._post_control("printer/print/cancel", rejected_states=_MOONRAKER_ACTIVE_PRINT_STATES)

    def pause_print(self) -> bool:
        if self._has_status_sample and self.state.state == "PAUSE":
            return True
        if self._has_status_sample and self.state.state != "RUNNING":
            return False
        return self._post_control("printer/print/pause", {"PAUSE"})

    def resume_print(self) -> bool:
        if self._has_status_sample and self.state.state == "RUNNING":
            return True
        if self._has_status_sample and self.state.state != "PAUSE":
            return False
        return self._post_control("printer/print/resume", {"RUNNING"})


def create_moonraker_client(printer: Any, **callbacks: Any) -> MoonrakerPrinterClient:  # noqa: ARG001
    base_url = printer.api_url or f"http://{printer.ip_address}:7125"
    return MoonrakerPrinterClient(
        base_url=base_url,
        auth_token=getattr(printer, "auth_token", None),
        printer_model=getattr(printer, "model", None),
        on_state_change=callbacks.get("on_state_change"),
        on_print_start=callbacks.get("on_print_start"),
        on_print_complete=callbacks.get("on_print_complete"),
        on_bed_temp_update=callbacks.get("on_bed_temp_update"),
        on_layer_change=callbacks.get("on_layer_change"),
    )
