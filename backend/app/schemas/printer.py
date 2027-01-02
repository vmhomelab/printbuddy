import json
from datetime import datetime
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator, model_validator

from backend.app.schemas.not_null import IgnoresNullForRequiredColumns
from backend.app.schemas.printer_location import normalize_location_name
from backend.app.services.elegoo_camera import (
    build_elegoo_sdcp_camera_url,
    get_effective_camera_source,
)
from backend.app.utils.printer_models import supports_nozzle_flow_type


def normalize_web_ui_url(value: str | None) -> str | None:
    """A printer web-interface link: http(s) with a host and no login, or None.

    The browser opens it as-is, so any other scheme (``javascript:``) is refused,
    and a login in the URL would be shown to every reader of the printer list.
    """
    value = (value or "").strip()
    if not value:
        return None
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("remote_web_ui_url must be an http(s) URL without credentials")
    return value


def _mask_url_login(url: str | None) -> str | None:
    """A stored camera URL with its login secret masked.

    One URL, not a log line: the login runs to the last ``@`` before the
    first ``/`` after the scheme, whitespace, ``?`` and ``#`` included (when
    in doubt it is masked). The user part up to the first ``:`` survives;
    without a ``:`` the login may be a token and goes whole.
    """
    if not url or "://" not in url:
        return url
    start = url.index("://") + 3
    slash = url.find("/", start)
    end = len(url) if slash == -1 else slash
    if "@" not in url[start:end]:
        return url
    login, host = url[start:end].rsplit("@", 1)
    shown = f"{login.split(':', 1)[0]}:[REDACTED]" if ":" in login else "[REDACTED]"
    return f"{url[:start]}{shown}@{host}{url[end:]}"


PrinterProvider = Literal[
    "bambu",
    "klipper",
    "mainsail",
    "fluidd",
    "prusalink",
    "prusaconnect",
    "prusaconnectlocal",
    "elegoo_sdcp",
    "octoprint",
]
MOONRAKER_PROVIDERS = {"klipper", "mainsail", "fluidd"}
HTTP_PROVIDERS = MOONRAKER_PROVIDERS | {"prusalink", "prusaconnect", "prusaconnectlocal", "elegoo_sdcp", "octoprint"}
PRUSA_CONNECT_MOBILE_BASE_URL = "https://connect-mobile-api.prusa3d.com"


def _synthetic_moonraker_serial(value: object) -> str:
    raw = str(value or "moonraker").strip().upper()
    # Keep synthetic serials within the existing DB column while avoiding
    # characters users commonly enter in hostnames / URLs that are awkward in
    # MQTT-topic-shaped UI assumptions elsewhere.
    normalized = "".join(ch if ch.isalnum() else "-" for ch in raw).strip("-") or "MOONRAKER"
    return f"KLIPPER-{normalized}"[:50]


def _synthetic_prusalink_serial(value: object) -> str:
    raw = str(value or "prusalink").strip().upper()
    normalized = "".join(ch if ch.isalnum() else "-" for ch in raw).strip("-") or "PRUSALINK"
    return f"PRUSALINK-{normalized}"[:50]


def _synthetic_prusa_connect_serial(value: object) -> str:
    raw = str(value or "prusaconnect").strip().upper()
    normalized = "".join(ch if ch.isalnum() else "-" for ch in raw).strip("-") or "PRUSACONNECT"
    return f"PRUSACONNECT-{normalized}"[:50]


def _synthetic_prusa_connect_local_serial(value: object) -> str:
    raw = str(value or "device").strip().upper()
    normalized = "".join(ch if ch.isalnum() else "-" for ch in raw).strip("-") or "DEVICE"
    return f"PCL-{normalized}"[:50]


def _prusa_connect_local_device_id(provider_options: object) -> str:
    if not provider_options:
        return ""
    try:
        options = json.loads(provider_options) if isinstance(provider_options, str) else provider_options
    except (TypeError, ValueError):
        return ""
    return str(options.get("pcl_device_id") or "").strip() if isinstance(options, dict) else ""


def _synthetic_elegoo_sdcp_serial(value: object) -> str:
    raw = str(value or "elegoo-sdcp").strip().upper()
    normalized = "".join(ch if ch.isalnum() else "-" for ch in raw).strip("-") or "ELEGOO-SDCP"
    return f"ELEGOO-SDCP-{normalized}"[:50]


def _synthetic_octoprint_serial(value: object) -> str:
    raw = str(value or "octoprint").strip().upper()
    normalized = "".join(ch if ch.isalnum() else "-" for ch in raw).strip("-") or "OCTOPRINT"
    return f"OCTOPRINT-{normalized}"[:50]


def normalize_octoprint_url(value: object) -> str | None:
    """Return an OctoPrint base URL with scheme, e.g. ``octopi.local`` -> ``http://octopi.local``."""
    raw = str(value or "").strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = f"http://{raw}"
    return raw.rstrip("/")


def host_from_url(value: object) -> str | None:
    """Return the hostname of a URL, used as ip_address for URL-only providers."""
    url = normalize_octoprint_url(value)
    return urlparse(url).hostname if url else None


def retarget_api_url_host(api_url: object, old_host: object, new_host: object) -> str | None:
    """Swap the host of an ``api_url`` that was derived from the old IP/hostname.

    Klipper/Moonraker and PrusaLink printers store a base URL built from the
    IP at creation time (e.g. ``http://192.168.1.20:7125``). When the user only
    edits the IP/hostname, that URL must follow, otherwise the client keeps
    connecting to the old address. Scheme, port, credentials and path are
    preserved. Returns ``None`` when the URL does not point at ``old_host``
    (a deliberately custom URL, e.g. a reverse proxy), which is left alone.
    """
    url = str(api_url or "").strip()
    old = str(old_host or "").strip().lower()
    new = str(new_host or "").strip()
    if not url or not old or not new:
        return None
    parsed = urlparse(url if "://" in url else f"http://{url}")
    if (parsed.hostname or "").lower() != old:
        return None
    host = f"[{new}]" if ":" in new else new
    netloc = host if parsed.port is None else f"{host}:{parsed.port}"
    if parsed.username is not None:
        userinfo = parsed.username + (f":{parsed.password}" if parsed.password is not None else "")
        netloc = f"{userinfo}@{netloc}"
    return parsed._replace(netloc=netloc).geturl()


def infer_external_camera_type(camera_url: str) -> str:
    lower_url = camera_url.lower()
    if lower_url.startswith(("rtsp://", "rtsps://")):
        return "rtsp"
    if lower_url.startswith("/dev/video") or lower_url.startswith("usb://"):
        return "usb"
    if any(token in lower_url for token in ("/snapshot", "/frame")) or lower_url.split("?", 1)[0].endswith(
        (".jpg", ".jpeg", ".png", ".webp")
    ):
        return "snapshot"
    return "mjpeg"


def normalize_external_camera_update(update_data: dict) -> dict:
    """Normalize partial printer camera PATCH payloads.

    Creation uses PrinterBase's model validator, but settings edits arrive as a
    partial PrinterUpdate. If the UI/API patches only external_camera_url, leaving
    external_camera_enabled false means the camera button still opens the built-in
    Bambu stream path and the external camera never starts.
    """
    if "external_camera_url" not in update_data:
        return update_data

    camera_url = str(update_data.get("external_camera_url") or "").strip()
    if not camera_url:
        update_data["external_camera_url"] = None
        update_data["external_camera_enabled"] = False
        update_data["external_camera_type"] = None
        return update_data

    update_data["external_camera_url"] = camera_url
    update_data.setdefault("external_camera_enabled", True)
    if not str(update_data.get("external_camera_type") or "").strip():
        update_data["external_camera_type"] = infer_external_camera_type(camera_url)
    return update_data


class PrinterBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)

    @model_validator(mode="before")
    @classmethod
    def _fill_http_provider_defaults(cls, data):
        if not isinstance(data, dict):
            return data
        provider = str(data.get("provider") or "bambu").strip().lower()
        if provider in MOONRAKER_PROVIDERS:
            if not str(data.get("serial_number") or "").strip():
                data["serial_number"] = _synthetic_moonraker_serial(data.get("ip_address") or data.get("api_url"))
            if not str(data.get("access_code") or "").strip():
                data["access_code"] = "moonraker"
            if not data.get("api_url") and data.get("ip_address"):
                data["api_url"] = f"http://{str(data['ip_address']).strip()}:7125"
        elif provider == "prusalink":
            if not str(data.get("serial_number") or "").strip():
                data["serial_number"] = _synthetic_prusalink_serial(data.get("ip_address") or data.get("api_url"))
            if not str(data.get("access_code") or "").strip():
                data["access_code"] = "prusalink"
            if not data.get("api_url") and data.get("ip_address"):
                data["api_url"] = f"http://{str(data['ip_address']).strip()}"
        elif provider == "prusaconnect":
            if not str(data.get("serial_number") or "").strip():
                data["serial_number"] = _synthetic_prusa_connect_serial(data.get("ip_address") or data.get("api_url"))
            if not str(data.get("access_code") or "").strip():
                data["access_code"] = "prusaconnect"
            if not data.get("api_url"):
                data["api_url"] = PRUSA_CONNECT_MOBILE_BASE_URL
        elif provider == "octoprint":
            # OctoPrint is configured by URL; the host doubles as ip_address so
            # the URL is the single source of truth.
            if data.get("api_url"):
                data["api_url"] = normalize_octoprint_url(data["api_url"])
                if not str(data.get("ip_address") or "").strip():
                    data["ip_address"] = host_from_url(data["api_url"])
            if not str(data.get("serial_number") or "").strip():
                data["serial_number"] = _synthetic_octoprint_serial(data.get("ip_address") or data.get("api_url"))
            if not str(data.get("access_code") or "").strip():
                data["access_code"] = "octoprint"
            if not data.get("api_url") and data.get("ip_address"):
                data["api_url"] = f"http://{str(data['ip_address']).strip()}:5000"
        elif provider == "prusaconnectlocal":
            if not str(data.get("serial_number") or "").strip():
                data["serial_number"] = _synthetic_prusa_connect_local_serial(
                    _prusa_connect_local_device_id(data.get("provider_options")) or data.get("ip_address")
                )
            if not str(data.get("access_code") or "").strip():
                data["access_code"] = "pcl"
            if not data.get("api_url") and data.get("ip_address"):
                data["api_url"] = f"http://{str(data['ip_address']).strip()}:8080"
        elif provider == "elegoo_sdcp":
            if not str(data.get("serial_number") or "").strip():
                data["serial_number"] = _synthetic_elegoo_sdcp_serial(data.get("ip_address"))
            if not str(data.get("access_code") or "").strip():
                data["access_code"] = "elegoo-sdcp"
            if not str(data.get("external_camera_url") or "").strip():
                data["external_camera_url"] = build_elegoo_sdcp_camera_url(data.get("ip_address"))
                data["external_camera_type"] = "mjpeg"
                data["external_camera_enabled"] = bool(data["external_camera_url"])
                return data
        if provider in HTTP_PROVIDERS:
            camera_url = str(data.get("external_camera_url") or "").strip()
            if not camera_url:
                data["external_camera_url"] = None
                data["external_camera_type"] = None
                data["external_camera_enabled"] = False
                return data
            data["external_camera_url"] = camera_url
            data["external_camera_enabled"] = True
            if not str(data.get("external_camera_type") or "").strip():
                data["external_camera_type"] = infer_external_camera_type(camera_url)
        return data

    serial_number: str = Field(..., min_length=1, max_length=50)

    @field_validator("serial_number")
    @classmethod
    def _normalize_serial_number(cls, v: str) -> str:
        """Uppercase and trim the serial number.

        Bambu serial numbers are uppercase alphanumeric, and the MQTT report
        topic ``device/<serial>/report`` is case-sensitive. A serial entered
        in the wrong case (or with stray whitespace) connects and subscribes
        without error but never receives a message — the printer publishes to
        the correctly-cased topic, so every status field stays unknown (#1465).
        Normalising on input makes the subscribed topic always match.
        """
        normalized = v.strip().upper()
        if not normalized:
            raise ValueError("serial_number must not be blank")
        return normalized

    ip_address: str = Field(
        ...,
        max_length=253,
        pattern=r"^(\d{1,3}(\.\d{1,3}){3}|[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?)*)$",
    )
    provider: PrinterProvider = "bambu"
    api_url: str | None = Field(default=None, max_length=500)
    provider_options: str | None = Field(default=None, max_length=4000)
    model: str | None = None
    location: str | None = None  # Group/location name
    power_watts: float | None = Field(default=None, ge=0, le=10000)  # Avg power while printing (W)
    auto_archive: bool = True
    reconnect_interval_seconds: int = Field(default=30, ge=10, le=3600)
    external_camera_url: str | None = None
    external_camera_type: str | None = None  # "mjpeg", "rtsp", "snapshot", "usb"
    external_camera_enabled: bool = False
    external_camera_snapshot_url: str | None = None  # Optional single-frame override; #1177
    remote_web_ui_url: str | None = Field(default=None, max_length=500)
    external_camera_use_wallclock_timestamps: bool = False
    camera_rotation: int = 0  # 0, 90, 180, 270 degrees
    camera_light_auto: bool = False  # #1655, used when camera_light_mode is "selected"
    bambu_monitor_only: bool = False  # #88, Bambu only: read status, never write

    @field_validator("remote_web_ui_url", mode="after")
    @classmethod
    def _remote_web_ui_url(cls, value: str | None) -> str | None:
        return normalize_web_ui_url(value)


class PrinterCreate(PrinterBase):
    # access_code / auth_token live on the input shapes only — never on the
    # default PrinterResponse. Direct exposure on PRINTERS_READ would let a
    # Viewer connect to the printer's MQTT (Bambu access code) or HTTP API
    # (PrusaLink / OctoPrint / Moonraker credential) and bypass Printbuddy's
    # RBAC. HTTP providers get a placeholder access_code from
    # PrinterBase._fill_http_provider_defaults.
    access_code: str = Field(..., min_length=1, max_length=20)
    auth_token: str | None = Field(default=None, max_length=500)

    # Input only, not on PrinterBase: SQLite never enforced the column width,
    # so a stored location may be longer, and the response must still read it.
    _location = field_validator("location")(normalize_location_name)


class PlateDetectionROI(BaseModel):
    """Region of interest for plate detection (percentages 0.0-1.0)."""

    x: float = Field(..., ge=0.0, le=1.0)  # X start %
    y: float = Field(..., ge=0.0, le=1.0)  # Y start %
    w: float = Field(..., ge=0.0, le=1.0)  # Width %
    h: float = Field(..., ge=0.0, le=1.0)  # Height %


class PrinterUpdate(IgnoresNullForRequiredColumns):
    __orm_table__ = "printers"
    name: str | None = None
    ip_address: str | None = Field(
        default=None,
        max_length=253,
        pattern=r"^(\d{1,3}(\.\d{1,3}){3}|[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?)*)$",
    )
    access_code: str | None = None
    provider: PrinterProvider | None = None
    api_url: str | None = Field(default=None, max_length=500)
    auth_token: str | None = Field(default=None, max_length=500)
    provider_options: str | None = Field(default=None, max_length=4000)
    model: str | None = None
    location: str | None = None
    _location = field_validator("location")(normalize_location_name)
    power_watts: float | None = Field(default=None, ge=0, le=10000)  # null clears
    is_active: bool | None = None
    auto_archive: bool | None = None
    reconnect_interval_seconds: int | None = Field(default=None, ge=10, le=3600)
    print_hours_offset: float | None = None
    # Wear cost per printing hour (#694); null or 0 turns it off.
    wear_cost_per_hour: float | None = Field(default=None, ge=0, le=100000)
    external_camera_url: str | None = None
    external_camera_type: str | None = None
    external_camera_enabled: bool | None = None
    external_camera_snapshot_url: str | None = None  # #1177
    remote_web_ui_url: str | None = Field(default=None, max_length=500)
    external_camera_use_wallclock_timestamps: bool | None = None
    camera_rotation: int | None = None  # 0, 90, 180, 270 degrees
    camera_light_auto: bool | None = None  # #1655
    bambu_monitor_only: bool | None = None  # #88
    plate_detection_enabled: bool | None = None
    plate_detection_roi: PlateDetectionROI | None = None

    @field_validator("remote_web_ui_url", mode="after")
    @classmethod
    def _remote_web_ui_url(cls, value: str | None) -> str | None:
        return normalize_web_ui_url(value)


class PrinterResponse(PrinterBase):
    id: int
    is_active: bool
    custom_image_filename: str | None = None
    nozzle_count: int = 1  # 1 or 2, auto-detected from MQTT
    # Whether the model is sold with both Standard and High Flow nozzles, so a
    # K-profile's flow type is a real choice rather than a meaningless field.
    # Derived from the model, not from nozzle_count — see
    # printer_models.supports_nozzle_flow_type.
    supports_nozzle_flow_type: bool = True
    print_hours_offset: float = 0.0
    wear_cost_per_hour: float | None = None  # #694
    external_camera_url: str | None = None
    external_camera_type: str | None = None
    external_camera_enabled: bool = False
    external_camera_snapshot_url: str | None = None  # #1177
    external_camera_use_wallclock_timestamps: bool = False
    camera_rotation: int = 0  # 0, 90, 180, 270 degrees
    camera_light_auto: bool = False  # #1655
    bambu_monitor_only: bool = False  # #88
    plate_detection_enabled: bool = False
    plate_detection_roi: PlateDetectionROI | None = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True

    @field_validator("external_camera_url", "external_camera_snapshot_url", mode="after")
    @classmethod
    def _camera_credentials(cls, value: str | None) -> str | None:
        """Readers see the camera URLs without the password in them."""
        return _mask_url_login(value)

    @classmethod
    def from_orm_with_roi(cls, printer) -> "PrinterResponse":
        """Create response from ORM model, converting ROI fields to nested object."""
        effective_camera = get_effective_camera_source(printer)
        data = {
            "id": printer.id,
            "name": printer.name,
            "serial_number": printer.serial_number,
            "ip_address": printer.ip_address,
            "provider": getattr(printer, "provider", "bambu"),
            "api_url": getattr(printer, "api_url", None),
            "provider_options": getattr(printer, "provider_options", None),
            "model": printer.model,
            "location": printer.location,
            "power_watts": getattr(printer, "power_watts", None),
            "custom_image_filename": getattr(printer, "custom_image_filename", None),
            "auto_archive": printer.auto_archive,
            "reconnect_interval_seconds": getattr(printer, "reconnect_interval_seconds", 30),
            "external_camera_url": effective_camera.url,
            "external_camera_type": effective_camera.camera_type,
            "external_camera_enabled": effective_camera.enabled,
            "external_camera_snapshot_url": effective_camera.snapshot_url,
            "remote_web_ui_url": getattr(printer, "remote_web_ui_url", None),
            "external_camera_use_wallclock_timestamps": bool(
                getattr(printer, "external_camera_use_wallclock_timestamps", False)
            ),
            "camera_rotation": printer.camera_rotation,
            "camera_light_auto": getattr(printer, "camera_light_auto", False),
            "bambu_monitor_only": bool(getattr(printer, "bambu_monitor_only", False)),
            "is_active": printer.is_active,
            "nozzle_count": printer.nozzle_count,
            "supports_nozzle_flow_type": supports_nozzle_flow_type(printer.model),
            "print_hours_offset": printer.print_hours_offset,
            "wear_cost_per_hour": getattr(printer, "wear_cost_per_hour", None),
            "plate_detection_enabled": printer.plate_detection_enabled,
            "created_at": printer.created_at,
            "updated_at": printer.updated_at,
        }
        # Build ROI object if any ROI field is set
        if any(
            [
                printer.plate_detection_roi_x is not None,
                printer.plate_detection_roi_y is not None,
                printer.plate_detection_roi_w is not None,
                printer.plate_detection_roi_h is not None,
            ]
        ):
            data["plate_detection_roi"] = PlateDetectionROI(
                x=printer.plate_detection_roi_x or 0.15,
                y=printer.plate_detection_roi_y or 0.35,
                w=printer.plate_detection_roi_w or 0.70,
                h=printer.plate_detection_roi_h or 0.55,
            )
        return cls(**data)


class PrinterResponseWithSecret(PrinterResponse):
    """PrinterResponse + access_code and the full camera URLs. Returned ONLY to callers with
    PRINTERS_UPDATE (Admin / Operator JWTs, or single-trust auth-disabled mode).

    Viewers and API keys never receive this shape — they get the bare
    PrinterResponse without access_code / auth_token, since holding either
    lets the caller talk to the printer (Bambu MQTT or the provider's HTTP
    API) directly and bypass Printbuddy's RBAC.
    """

    access_code: str
    auth_token: str | None = None

    @field_validator("external_camera_url", "external_camera_snapshot_url", mode="after")
    @classmethod
    def _camera_credentials(cls, value: str | None) -> str | None:
        """Editors keep the full camera URLs, to edit them."""
        return value


class HMSErrorResponse(BaseModel):
    code: str
    attr: int = 0  # Attribute value for constructing wiki URL
    module: int
    severity: int  # Bambu alert level: 1 error (stopped), 2 warning (paused), 3 notification, 0 invalid
    actions: list[str] = []  # List of user-facing action keys (e.g. "CHECK_FILAMENT")
    job_id: str | None = None  # Optional job ID for actions that require it (e.g. "CHECK_ASSISTANT")
    # Canonical hex identifier the firmware uses to match HMS-related commands.
    # 16 chars for `hms[]`-array faults (full 64-bit attr+code), 8 chars for
    # `print_error` faults. The frontend echoes this back as
    # HmsActionBody.print_error so we send the firmware-recognised key, not the
    # truncated short_code that historically caused silent command rejection
    # (#1830, H2D wrong-plate verification).
    full_code: str = ""
    # The bundled catalogue's sentence for this fault, so a client does not have
    # to carry its own copy of the same table to tell a user why a print halted
    # (#2926). English only and not localized — the catalogue ships one language.
    # Generated from Bambu Studio's HMS files, keyed by `full_code` and the
    # printer model (#2728). None when Bambu publishes no text for the code,
    # which it does for some codes it lists. A client should treat null as "no
    # text available", never as "no fault" — `full_code` is what identifies the
    # fault, and it is always present.
    description: str | None = None


def hms_error_responses(errors) -> list[HMSErrorResponse]:
    """A printer's live HMS faults (``PrinterState.hms_errors``) as API rows.

    Shared by the printer status route and the webhook status route, so a
    fault reads the same to the UI and to an API-key client (#2919).
    """
    return [
        HMSErrorResponse(
            code=e.code,
            attr=e.attr,
            module=e.module,
            severity=e.severity,
            actions=e.actions,
            job_id=e.job_id,
            full_code=e.full_code,
            description=e.description,
        )
        for e in (errors or [])
    ]


class AMSTray(BaseModel):
    id: int
    tray_color: str | None = None
    tray_type: str | None = None
    tray_sub_brands: str | None = None  # Full name like "PLA Basic", "PETG HF"
    tray_id_name: str | None = None  # Bambu filament ID like "A00-Y2" (can decode to color)
    tray_info_idx: str | None = None  # Filament preset ID like "GFA00"
    remain: int = 0
    k: float | None = None  # Pressure advance value (from tray or K-profile lookup)
    cali_idx: int | None = None  # Calibration index for K-profile lookup
    tag_uid: str | None = None  # RFID tag UID (any tag)
    tray_uuid: str | None = None  # Bambu Lab spool UUID (32-char hex)
    nozzle_temp_min: int | None = None  # Min nozzle temperature
    nozzle_temp_max: int | None = None  # Max nozzle temperature
    drying_temp: int | None = None  # RFID-recommended drying temp
    drying_time: int | None = None  # RFID-recommended drying time (hours)
    state: int | None = None  # AMS tray state: 9=empty, 10=spool present not loaded, 11=loaded
    # Firmware's authoritative "spool physically present" bit (from tray_exist_bits).
    # True for a non-RFID spool the firmware can't identify — the UI shows "?" rather
    # than "Empty" (#2527). None when the bitmask was unavailable (→ state-based fallback).
    exists: bool | None = None
    # Snapmaker U1 Moonraker feeder / SpoolLink fields (generic AMS payloads omit these)
    active: bool | None = None
    loaded_to_feeder: bool | None = None
    loaded_to_extruder: bool | None = None
    filament_detected: bool | None = None
    channel_state: str | None = None
    channel_action_state: str | None = None
    channel_error: str | None = None
    filament_source: str | None = None
    filament_spool_id: int | None = None
    remaining_weight: float | None = None
    filament_spool_brand: str | None = None
    filament_spool_material: str | None = None
    filament_spool_color_name: str | None = None


class AMSUnit(BaseModel):
    id: int
    name: str | None = None
    humidity: int | None = None
    temp: float | None = None
    is_ams_ht: bool = False  # True for AMS-HT (single spool), False for regular AMS (4 spools)
    tray: list[AMSTray] = []
    serial_number: str = ""  # AMS unit serial number (sn from MQTT)
    sw_ver: str = ""  # AMS firmware version (from get_version info.module)
    dry_time: int = 0  # Minutes remaining (0 = not drying, >0 = drying active)
    # True when dry_time > 0 but the countdown has not ticked for over
    # DRY_COUNTDOWN_STALL_SECONDS with no active dry_status phase: the timer is
    # set but no cycle is running (never started, or paused partway).
    dry_countdown_stalled: bool = False
    dry_status: int = 0  # 0=Off, 1=Checking, 2=Drying, 3=Cooling, 4=Stopping, 5=Error
    dry_sub_status: int = 0  # 0=Off, 1=Heating, 2=Dehumidify
    dry_sf_reason: list[int] = []  # Cannot-dry reasons from firmware (see CannotDryReason)
    dry_target_temp: int | None = None  # Active-cycle target °C (Bambu doesn't echo this)
    dry_filament: str | None = None  # Active-cycle filament name we sent
    module_type: str = ""  # "ams", "n3f", "n3s", "n10a" (the H3C's AMS 3H)
    # Bambu Studio's AMS type (bits 0-3 of `info`): 6 = AMS 3H (H3C, nine slots)
    ams_type: int | None = None
    # AMS 3H: the slots (0-8) of the zone that can dry; empty on other units
    dry_zone_slots: list[int] | None = None


class NozzleInfoResponse(BaseModel):
    nozzle_type: str = ""  # "stainless_steel" or "hardened_steel"
    nozzle_diameter: str = ""  # e.g., "0.4"


class NozzleRackSlot(BaseModel):
    """H2C nozzle rack slot (6-position tool-changer dock)."""

    id: int = 0
    nozzle_type: str = ""
    nozzle_diameter: str = ""
    wear: int | None = None
    stat: int | None = None  # Nozzle status (e.g. mounted/docked)
    max_temp: int = 0  # Max temperature rating °C (0 = not set)
    serial_number: str = ""  # Nozzle serial number
    filament_color: str = ""  # RGBA hex ("00000000" = no filament)
    filament_id: str = ""  # Bambu filament ID
    filament_type: str = ""  # Material type (e.g. "PLA", "PETG")


class AmsLabelBody(BaseModel):
    label: str = Field(..., min_length=1, max_length=100)
    ams_serial: str = Field(default="", max_length=50)


class HmsActionBody(BaseModel):
    # Canonical hex identifier (HMSErrorResponse.full_code): 8 chars for
    # `print_error`-sourced faults, 16 chars for `hms[]`-array faults whose
    # full 64-bit code is the firmware's matching key. Length-bounded to
    # those two valid shapes to keep stray input from reaching the dispatcher.
    print_error: str = Field(..., min_length=8, max_length=16, pattern=r"^[0-9A-Fa-f]{8}([0-9A-Fa-f]{8})?$")
    # One of the HMSAction enum values. Length-capped to keep stray input from
    # reaching the dispatcher's `match` statement.
    action: str = Field(..., min_length=1, max_length=64)
    # The `subtask_id` snapshot from the HMSError that surfaced this dialog.
    # Bambu echoes it back in HMS-aware commands. Optional for idle errors.
    job_id: str | None = Field(default=None, max_length=64)


class FilaSwitchResponse(BaseModel):
    """Filament Track Switch (FTS) state — accessory that mediates AMS-to-extruder routing.

    When installed, the AMS info field reports bits 8-11 = 0xE (uninitialized)
    because slots are dynamically routed via the FTS rather than tied to a
    specific extruder. Frontend uses `installed` to suppress the per-extruder
    slot filter in the print modal. See #1162.
    """

    installed: bool = False
    # in[track] = currently loaded slot for that track (-1 = empty)
    in_slots: list[int] = []
    # out[track] = extruder this track terminates at (0 = right, 1 = left)
    out_extruders: list[int] = []
    stat: int = 0
    info: int = 0
    # Whether the switch is set up: every AMS bound to one of its two inlets.
    # A load cannot be routed until it is, so the UI blocks on this rather than
    # sending a command the firmware will drop.
    ready: bool = False


class ExtruderSlotResponse(BaseModel):
    """Which AMS slot one hotend is currently fed from.

    From ``device.extruder.info[i].snow``. Needed because ``tray_now`` is a
    single printer-wide value: on a dual-nozzle machine with both hotends
    loaded it names only one of them, so it cannot say which hotend holds a
    given slot.
    """

    # None when the hotend is not fed from any slot.
    ams_id: int | None = None
    slot_id: int | None = None
    has_filament: bool = False


class PrintOptionsResponse(BaseModel):
    """AI detection and print options from xcam data."""

    # Core AI detectors
    spaghetti_detector: bool = False
    print_halt: bool = False
    halt_print_sensitivity: str = "medium"  # Spaghetti sensitivity
    first_layer_inspector: bool = False
    printing_monitor: bool = False
    buildplate_marker_detector: bool = False
    allow_skip_parts: bool = False
    # Additional AI detectors (decoded from cfg bitmask)
    nozzle_clumping_detector: bool = True
    nozzle_clumping_sensitivity: str = "medium"
    pileup_detector: bool = True
    pileup_sensitivity: str = "medium"
    airprint_detector: bool = True
    airprint_sensitivity: str = "medium"
    auto_recovery_step_loss: bool = True
    filament_tangle_detect: bool = False


class NextPause(BaseModel):
    """The next pause the slicer put into the running print (#2984)."""

    layer: int
    # Minutes until the printer gets there; None while it reports no time left.
    minutes: int | None = None


class PrinterStatus(BaseModel):
    id: int
    name: str
    connected: bool
    state: str | None = None
    current_print: str | None = None
    subtask_name: str | None = None
    gcode_file: str | None = None
    progress: float | None = None
    remaining_time: int | None = None
    layer_num: int | None = None
    total_layers: int | None = None
    temperatures: dict | None = None
    cover_url: str | None = None
    hms_errors: list[HMSErrorResponse] = []
    ams: list[AMSUnit] = []
    ams_exists: bool = False
    vt_tray: list[AMSTray] = []  # Virtual tray / external spool(s)
    sdcard: bool = False  # SD card inserted
    store_to_sdcard: bool = False  # Store sent files on SD card
    timelapse: bool = False  # Timelapse recording active
    ipcam: bool = False  # Live view enabled
    wifi_signal: int | None = None  # WiFi signal strength in dBm
    wired_network: bool = False  # Ethernet connection detected
    door_open: bool = False  # Enclosure door open (X1/P1S/P2S/H2*)
    nozzles: list[NozzleInfoResponse] = []  # Nozzle hardware info (index 0=left/primary, 1=right)
    nozzle_rack: list[NozzleRackSlot] = []  # H2C 6-nozzle tool-changer rack
    tool_slots: list[dict] = []  # Generic multi-tool Klipper local spool slots
    position: dict[str, float] | None = None  # Toolhead position {x, y, z} (Klipper/PrusaConnect)
    z_offset: float | None = None  # Active G-code Z offset in mm (Klipper)
    print_options: PrintOptionsResponse | None = None  # AI detection and print options
    # Calibration stage tracking
    stg_cur: int = -1  # Current stage number (-1 = not calibrating)
    stg_cur_name: str | None = None  # Human-readable current stage name
    stg: list[int] = []  # List of stage numbers in calibration sequence
    # Air conditioning mode (0=cooling, 1=heating)
    airduct_mode: int = 0
    # Print speed level (1=silent, 2=standard, 3=sport, 4=ludicrous)
    speed_level: int = 2
    # Chamber light on/off
    chamber_light: bool = False
    # Capability flags (provider-detected, e.g. from Moonraker objects).
    # None = provider does not report the capability explicitly.
    chamber_light_supported: bool | None = None
    chamber_heater_supported: bool = False
    chamber_temp_max: float | None = None
    # Active extruder for dual nozzle (0=right, 1=left)
    active_extruder: int = 0
    # AMS mapping for dual nozzle: which AMS is connected to which nozzle
    ams_mapping: list[int] = []
    # Per-AMS extruder map: {ams_id: extruder_id} where 0=right, 1=left
    ams_extruder_map: dict[str, int] = {}
    # Filament Track Switch (FTS) accessory — when installed, AMS reports
    # bits 8-11 = 0xE (uninitialized) and routing is dynamic via the FTS. See #1162.
    fila_switch: FilaSwitchResponse | None = None
    # Per-AMS FTS inlet binding: {ams_id: "A" | "B"}, from AMS info bits 24-27.
    # Which of the switch's two inlets each AMS is plumbed into, as set on the
    # printer's "Manual AMS Setup" screen. Empty unless an FTS is installed —
    # an FTS-bound AMS reaches BOTH nozzles, so it has no entry in
    # ams_extruder_map and must not be labelled left or right.
    ams_switch_inlet: dict[str, str] = {}
    # Which AMS slot each hotend is fed from, keyed by extruder id as a string
    # ("0" = right/main, "1" = left/deputy). Empty on printers that do not
    # report ``device.extruder.info``.
    extruder_slots: dict[str, ExtruderSlotResponse] = {}
    # Currently loaded tray (global ID): 254 = external spool, 255 = no filament
    tray_now: int = 255
    # The trays this print has drawn from, in order: [[global tray ID, layer the
    # switch happened at], ...]. A tray outside the job's AMS mapping is a backup
    # spool the printer switched to (AMS Filament Backup); the queue card shows it
    # in place of the slot that ran out. Reset at the start of each print.
    tray_change_log: list[list[int]] = []
    # Runout / filament-replacement guidance (#2587). Populated only while the
    # print is PAUSED. Both are globalised tray IDs (ams_id*4+slot, or 128-135 for
    # AMS-HT, or 254 for external) so the frontend can highlight them with the same
    # logic it uses for tray_now:
    #   expected_tray = the slot the firmware now expects filament in (from tray_tar).
    #                   None when idle, not paused, or the slot can't be resolved
    #                   (multi-AMS ambiguity) — the UI then says "check the printer".
    #   previous_tray = the slot loaded before the pause, i.e. the one that ran out
    #                   (from tray_pre). None when unknown.
    expected_tray: int | None = None
    previous_tray: int | None = None
    # AMS status for filament change tracking
    # Main status: 0=idle, 1=filament_change, 2=rfid_identifying, 3=assist, 4=calibration
    ams_status_main: int = 0
    # Sub status: specific step within filament change (when main=1)
    # Known values: 4=retraction, 6=load verification, 7=purge
    ams_status_sub: int = 0
    # mc_print_sub_stage - filament change step indicator used by OrcaSlicer/BambuStudio
    mc_print_sub_stage: int = 0
    # Timestamp of last AMS data update (for RFID refresh detection)
    last_ams_update: float = 0.0
    # Number of printable objects in current print (for skip objects feature)
    printable_objects_count: int = 0
    # The next pause the slicer put into the print, while it is running (#2984)
    next_pause: NextPause | None = None
    # Fan speeds (0-100 percentage, None if not available for this model)
    cooling_fan_speed: int | None = None  # Part cooling fan
    big_fan1_speed: int | None = None  # Auxiliary fan
    big_fan2_speed: int | None = None  # Chamber/exhaust fan
    heatbreak_fan_speed: int | None = None  # Hotend heatbreak fan
    # Second auxiliary part cooling fan (airduct part id 10). Named for the P2S,
    # where it is the left fan (an accessory kit); on the X2D it is the RIGHT one
    # and big_fan1_speed (part 2) the left (#3373). The name stays for API clients.
    # None = not installed / not reported by this model.
    left_aux_fan_speed: int | None = None
    # Chamber exhaust fan present (P2S/X2D External Exhaust Fan kit; airduct part id 3).
    exhaust_fan_present: bool = False
    # Firmware version (from info.module[name="ota"].sw_ver)
    firmware_version: str | None = None
    # Provider-specific connection/diagnostic details safe for display in the UI.
    connection_details: dict[str, Any] | None = None
    # Developer LAN mode: True = enabled, False = disabled (MQTT encryption), None = unknown
    developer_mode: bool | None = None
    # AMS Filament Backup ("auto-switch" to a second spool when one runs out).
    # True = ON, False = OFF, None = unknown / unsupported (A1 family — protocol field
    # not yet identified). UI treats None as "status unavailable", not as a hard disable.
    ams_filament_backup: bool | None = None
    # Queue: printer is awaiting the user to acknowledge the build plate is cleared
    # after a finished/failed print. Persisted across restarts (#961).
    awaiting_plate_clear: bool = False
    # AMS drying support
    supports_drying: bool = False
    # AMS "Print While Drying" — drying mid-print. Verified per Bambu wiki release notes;
    # see _DRY_WHILE_PRINTING_MIN_FIRMWARE in printer_manager.py for the matrix.
    supports_drying_while_printing: bool = False
    # The AMS can dry, but only from the printer's own screen (P1 series, #2533).
    # supports_drying is False on these; the UI keeps the control visible but disabled
    # and says why, rather than dropping it without explanation.
    drying_screen_only: bool = False
    # Active chamber heater (responds to M141). True only for H2C/H2D/H2DPro/H2S/X2D.
    supports_chamber_heater: bool = False
    # Linked archive for the active print (resolved via subtask_id). Frontend uses
    # this to fetch plate metadata and show the plate name when the source 3MF is
    # multi-plate (#881 follow-up).
    current_archive_id: int | None = None
    # 1-indexed plate number parsed from gcode_file (e.g. /Metadata/plate_2.gcode).
    # Set for every active print regardless of plate count; the frontend decides
    # whether to render it based on current_archive_id's is_multi_plate flag.
    current_plate_id: int | None = None


class DiagnosticCheck(BaseModel):
    """One connection-diagnostic check result.

    ``id`` is a stable key (port_mqtt, port_ftps, port_rtsps,
    macos_local_network, network_mode, subnet, external_storage, mqtt_auth,
    developer_mode, printer_publishing); the frontend renders the localized
    title and fix text from id + status. ``params`` carries interpolation
    values (e.g. network mode, IP addresses) for that text.

    Not every check is emitted on every run: ``macos_local_network`` appears
    only on macOS, where it is the only platform it can say anything about.
    """

    id: str
    status: str  # "pass" | "fail" | "warn" | "skip"
    params: dict = Field(default_factory=dict)


class PrinterDiagnosticResult(BaseModel):
    """Result of a printer connection diagnostic run."""

    printer_id: int | None = None
    ip_address: str
    overall: str  # "ok" | "warnings" | "problems"
    checks: list[DiagnosticCheck]


class DiagnosticRequest(BaseModel):
    """Pre-save (Add Printer) connection diagnostic request.

    serial_number + access_code are optional: when both are present the
    diagnostic also probes MQTT credentials, otherwise only the
    network-level checks run.
    """

    ip_address: str
    serial_number: str | None = None
    access_code: str | None = None
    bambu_monitor_only: bool = False  # #88: the probe client must not write


class PrinterFilesDownloadRequest(BaseModel):
    """Printer paths selected for a bulk download."""

    paths: list[str] = Field(..., max_length=1000)
    sizes: dict[str, int] = Field(default_factory=dict, max_length=1000)

    @model_validator(mode="after")
    def _validate_sizes(self):
        """Validate optional FTP-reported sizes used for early rejection."""

        if self.sizes and set(self.sizes) != set(self.paths):
            raise ValueError("A size is required for every selected printer path")
        if any(size < 0 for size in self.sizes.values()):
            raise ValueError("Printer file sizes must not be negative")
        return self


class PrinterFilesJobRequest(PrinterFilesDownloadRequest):
    """Browser preparation request, including native download presentation."""

    filename: str = Field(default="printer-files.zip", min_length=1, max_length=255)
    as_zip: bool = True
