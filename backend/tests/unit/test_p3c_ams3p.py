"""P3C "AMS 3P" (model N11, #3737, #90): one seven-slot rack AMS, numbered as Bambu Studio does.

Bambu Studio's printers/N11.json is a copy of the H3C's N10.json with a
seven-dock rack: the P3C reports its AMS 3P as ONE unit (id 33, AMS type 7 =
Studio's ZMULTI_B) with trays 0-6 and seven external inputs, vir_slot 249-255.
Its slots get Bambu Studio's global tray ids 37-43 (utils.tray_ids), and
``mapping`` / the extruder ``snow`` encode slot k as (33 << 8) | k.

``FRAME`` is trimmed from the upstream reporter's support package (firmware
01.01.00.00, mid-print): slots 0-4 loaded, 5 and 6 empty, the one of slot 4 on
the toolhead. The capture carries no tray_now, so the tests use that slot.
Tags and serials are zeroed.

Printbuddy-specific: its H3C layer (``h3c_global_tray`` / ``h3c_slot_key`` /
``has_ams3h``) predates the P3C and is extended for unit 33 here.
"""

from __future__ import annotations

import copy
import json
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from backend.app.api.routes.spoolman_inventory import (
    _validate_spoolman_slot_for_printer,
    _validate_spoolman_slot_shape,
)
from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.app.services.printer_manager import (
    ams_units_to_dicts,
    supports_airduct,
    supports_chamber_heater,
    supports_chamber_temp,
)
from backend.app.services.spool_assignment_notifications import (
    _decode_mqtt_mapping_to_global_trays,
    _global_tray_from_assignment,
    _slot_label_from_global_tray,
)
from backend.app.services.spoolman_tracking import _global_tray_id_to_ams_slot, build_ams_tray_lookup
from backend.app.services.usage_tracker import _decode_mqtt_mapping
from backend.app.utils.printer_models import (
    get_rod_type,
    has_ams3h,
    model_rack_ams,
    normalize_printer_model,
    normalize_printer_model_id,
    usage_progress,
    uses_exhaust_fan_label,
)
from backend.app.utils.tray_ids import (
    AmsType,
    TrayLayout,
    decode_wire_slot,
    h3c_global_tray,
    h3c_slot_key,
    rack_ams_fields,
    rack_slot_count,
    unit_ams_type,
    unit_label,
)

_COLOURS = ["00AE42FF", "5E43B7FF", "F4EE2AFF", "FFFFFFFF", "BB3D43FF"]


def _tray(slot: int) -> dict:
    if slot >= len(_COLOURS):
        return {"id": str(slot), "state": 27, "tray_type": "", "remain": -1, "tag_uid": "0000000000000000"}
    return {
        "id": str(slot),
        "state": 283,
        "tray_type": "PLA",
        "tray_sub_brands": "PLA Basic",
        "tray_color": _COLOURS[slot],
        "tray_info_idx": "GFA00",
        "remain": 93,
        "tag_uid": "0000000000000000",
        "tray_uuid": "00000000000000000000000000000000",
    }


FRAME = {
    "command": "push_status",
    "ams": {
        "tray_now": "4",
        "ams": [
            {
                "id": "33",
                "info": "140001007",
                "humidity_raw": "27",
                "temp": "33.0",
                "tray": [_tray(slot) for slot in range(7)],
                "zone_info": [
                    {
                        "zone_id": 0,
                        "zone_slots": [0, 1, 2, 3, 4, 5, 6],
                        "humidity_raw": "27",
                        "temp": "33.0",
                        "info": "140001007",
                        "dry_time": 0,
                        "dry_sf_reason": [8],
                    }
                ],
            }
        ],
    },
    "vt_tray": [{"id": str(vir), "tray_type": "", "remain": -1} for vir in range(249, 256)],
    "mapping": [8452, 8450, 8449, 8452, 8451, 8448, 8450],
}


def _client(model: str = "P3C") -> BambuMQTTClient:
    return BambuMQTTClient(ip_address="10.0.0.1", serial_number="P3C", access_code="c", model=model)


def _ingested(model: str = "P3C", frame: dict | None = None) -> BambuMQTTClient:
    client = _client(model)
    client._process_message({"print": copy.deepcopy(frame if frame is not None else FRAME)})
    return client


def _unit(client: BambuMQTTClient) -> dict:
    (unit,) = client.state.raw_data["ams"]
    return unit


class _Printer:
    def __init__(self, model: str):
        self.model = model


class TestModel:
    def test_the_codes_name_the_p3c(self):
        from backend.app.api.routes.slicer_presets import list_printer_models

        assert normalize_printer_model_id("N11") == "P3C"
        assert normalize_printer_model("Bambu Lab P3C") == "P3C"
        # The known models presets are matched against, and the slice dialog's table.
        assert list_printer_models()["Bambu Lab P3C"] == "P3C"

    def test_it_has_steel_rods_and_its_progress_counts_the_start(self):
        assert get_rod_type("P3C") == get_rod_type("N11") == "steel_rod"
        # Captured at 43% on layer 73 of 240.
        assert round(usage_progress("P3C", 43, 73, 240), 1) == 30.4

    def test_hardware_flags(self):
        from backend.app.services.camera import supports_rtsp

        for model in ("P3C", "N11"):
            assert supports_rtsp(model)
            assert supports_chamber_temp(model)
            # support_chamber_temp_edit is false in N11.json: a sensor, no heater.
            assert not supports_chamber_heater(model)
            assert supports_airduct(model)
            assert uses_exhaust_fan_label(model)
            assert model_rack_ams(model) == AmsType.ZMULTI_B
            assert has_ams3h(model)
        assert model_rack_ams("H3C") == model_rack_ams("N10") == AmsType.ZMULTI_A
        assert model_rack_ams("X1C") is None
        assert not has_ams3h("X1C")

    def test_firmware_comes_from_its_own_wiki_page(self):
        from backend.app.services.firmware_check import API_KEY_TO_DEV_MODEL, API_KEY_TO_WIKI_PATH, MODEL_TO_API_KEY

        assert MODEL_TO_API_KEY["P3C"] == MODEL_TO_API_KEY["N11"] == "p3c"
        assert API_KEY_TO_DEV_MODEL["p3c"] == "N11"
        assert API_KEY_TO_WIKI_PATH["p3c"] == "/en/p3c/manual/firmware-release-history"

    def test_maintenance_offers_the_steel_rod_tasks(self):
        from backend.app.api.routes.maintenance import _should_apply_to_printer

        assert _should_apply_to_printer("Lubricate Steel Rods", "P3C")
        assert not _should_apply_to_printer("Lubricate Linear Rails", "P3C")
        assert not _should_apply_to_printer("Clean Carbon Rods", "N11")


class TestLayout:
    def test_unit_33_is_the_ams3p_with_trays_37_to_43(self):
        layout = _ingested().tray_layout
        assert layout.rack_units == ((33, AmsType.ZMULTI_B),)
        assert rack_slot_count(AmsType.ZMULTI_B) == 7
        assert [layout.global_tray_id(33, k) for k in range(7)] == list(range(37, 44))
        assert layout.slot_key(43) == (33, 6)
        assert layout.rack_slot(44) is None
        assert unit_label(33, AmsType.ZMULTI_B) == "AMS 3P"

    def test_its_seven_external_inputs_are_249_to_255(self):
        layout = _ingested().tray_layout
        assert layout.rack
        for vir in range(249, 256):
            assert layout.is_external(vir)
        assert layout.slot_key(249) == (255, 4)
        assert layout.tray_from_slot_key(255, 4) == 249

    def test_tray_now_is_the_global_tray_37_plus_slot(self):
        assert _ingested().state.tray_now == 41
        frame = copy.deepcopy(FRAME)
        frame["ams"]["tray_now"] = "6"
        assert _ingested(frame=frame).state.tray_now == 43

    def test_only_its_own_seven_slots_are_rack_slots(self):
        layout = _ingested().tray_layout
        assert layout.raw_slot_to_global(6) == 43
        assert layout.raw_slot_to_global(7) is None
        assert decode_wire_slot((33 << 8) | 6, layout) == 43
        assert decode_wire_slot((33 << 8) | 7, layout) is None

    def test_the_printers_mapping_decodes_to_its_slots(self):
        layout = _ingested().tray_layout
        assert [decode_wire_slot(v, layout) for v in FRAME["mapping"]] == [41, 39, 38, 41, 40, 37, 39]

    def test_without_ams_data_the_model_gives_its_layout(self):
        assert TrayLayout.from_state(None, AmsType.ZMULTI_B) == TrayLayout.rack_printer(AmsType.ZMULTI_B)
        assert TrayLayout.rack_printer(AmsType.ZMULTI_B).slot_key(40) == (33, 3)
        assert _client().tray_layout.rack_units == ((33, AmsType.ZMULTI_B),)

    def test_the_h3c_layout_is_unchanged(self):
        layout = _client("H3C").tray_layout
        assert layout.rack_units == ((32, AmsType.ZMULTI_A),)
        assert layout.slot_key(36) == (32, 8)
        assert rack_slot_count(AmsType.ZMULTI_A) == 9

    def test_a_stored_ams3p_slot_keeps_its_key_without_live_data(self):
        assert TrayLayout().slot_key(37) == (33, 0)
        assert TrayLayout().slot_key(43) == (33, 6)
        assert unit_ams_type(33) == AmsType.ZMULTI_B


class TestStatusAndVersion:
    def test_status_unit_carries_its_ams_type(self):
        (unit,) = ams_units_to_dicts(_ingested().state.raw_data["ams"], lambda *a: None)
        assert (unit["id"], unit["ams_type"], len(unit["tray"])) == (33, 7, 7)
        assert unit["is_ams_ht"] is False
        # The AMS 3P has no drying zone to expose.
        assert unit["dry_zone_slots"] == []

    def test_rack_ams_fields_by_unit(self):
        assert rack_ams_fields({"id": "33", "info": "140001007"}) == {"ams_type": 7, "dry_zone_slots": []}
        assert rack_ams_fields({"id": 32, "dry_zone_slots": [0, 1]})["ams_type"] == 6
        assert rack_ams_fields({"id": 0}) == {}

    def test_version_module_n11a_reaches_the_unit(self):
        client = _ingested()
        client._process_message(
            {"info": {"command": "get_version", "module": [{"name": "n11a", "sw_ver": "00.00.05.10", "sn": "SN3P"}]}}
        )
        unit = _unit(client)
        assert (unit["sw_ver"], unit["module_type"], unit["sn"]) == ("00.00.05.10", "n11a", "SN3P")

    def test_filament_setting_targets_unit_33(self):
        client = _ingested()
        client._client = MagicMock()
        client.state.connected = True
        assert client.ams_set_filament_setting(
            ams_id=33,
            tray_id=6,
            tray_info_idx="GFA00",
            tray_type="PLA",
            tray_sub_brands="PLA Basic",
            tray_color="FFFFFFFF",
            nozzle_temp_min=190,
            nozzle_temp_max=230,
        )
        sent = json.loads(client._client.publish.call_args[0][1])["print"]
        assert (sent["ams_id"], sent["tray_id"], sent["slot_id"]) == (33, 6, 6)


class TestPrintbuddyRackHelpers:
    """Printbuddy's own h3c_* conversions, extended to unit 33."""

    def test_assignment_key_to_global_tray(self):
        assert [h3c_global_tray(33, k) for k in range(7)] == list(range(37, 44))
        # The AMS 3P has seven slots, the AMS 3H nine.
        assert h3c_global_tray(33, 7) is None
        assert h3c_global_tray(32, 8) == 36
        assert h3c_global_tray(255, 4) == 249

    def test_global_tray_to_assignment_key(self):
        assert h3c_slot_key(37) == (33, 0)
        assert h3c_slot_key(43) == (33, 6)
        assert h3c_slot_key(44) is None
        assert h3c_slot_key(36) == (32, 8)
        assert h3c_slot_key(249) == (255, 4)

    def test_mqtt_mapping_decodes_ams3p(self):
        mapping = [(33 << 8) | 6, (33 << 8) | 7, (251 << 8), 65535]
        # Slot 7 does not exist on the AMS 3P and reads as unmapped, never as None.
        assert _decode_mqtt_mapping(mapping) == [43, -1, 251, -1]
        assert _decode_mqtt_mapping_to_global_trays(mapping) == [43, 251]

    def test_the_h3c_mapping_is_unchanged(self):
        assert _decode_mqtt_mapping([(32 << 8) | 2, (248 << 8), 65535]) == [30, 248, -1]

    def test_spoolman_tray_lookup_and_slot_keys(self):
        lookup = build_ams_tray_lookup({"ams": [_unit(_ingested())]})
        assert set(lookup) == set(range(37, 44))
        assert _global_tray_id_to_ams_slot(41, ams3h=True) == (33, 4)
        assert _global_tray_id_to_ams_slot(251, ams3h=True) == (255, 4 + 2)
        # Unchanged without the flag: 41 is AMS unit 10, slot 1 on other printers.
        assert _global_tray_id_to_ams_slot(41) == (10, 1)

    def test_assignment_keys_and_labels(self):
        assert _global_tray_from_assignment(33, 3) == 40
        assert _global_tray_from_assignment(32, 3) == 31
        assert _global_tray_from_assignment(255, 2) == 247
        assert _global_tray_from_assignment(1, 2) == 6
        assert _slot_label_from_global_tray(40, ams3h=True) == "3P-4"
        assert _slot_label_from_global_tray(31, ams3h=True) == "3H-4"


class TestSpoolmanSlotValidation:
    def test_ams3p_slots_zero_to_six_only(self):
        for tray in range(7):
            _validate_spoolman_slot_shape(33, tray)
        for tray in (7, 8):
            with pytest.raises(HTTPException) as exc:
                _validate_spoolman_slot_shape(33, tray)
            assert exc.value.status_code == 422

    def test_ams3h_keeps_its_nine_slots(self):
        _validate_spoolman_slot_shape(32, 8)

    def test_a_rack_unit_belongs_to_its_own_model(self):
        _validate_spoolman_slot_for_printer(_Printer("P3C"), 33, 6)
        _validate_spoolman_slot_for_printer(_Printer("H3C"), 32, 8)
        for printer, ams_id in (
            (_Printer("H3C"), 33),
            (_Printer("P3C"), 32),
            (_Printer("X1C"), 33),
            (_Printer("X1C"), 32),
        ):
            with pytest.raises(HTTPException) as exc:
                _validate_spoolman_slot_for_printer(printer, ams_id, 0)
            assert exc.value.status_code == 422

    def test_per_hotend_external_inputs_need_a_rack_printer(self):
        _validate_spoolman_slot_for_printer(_Printer("P3C"), 255, 4)
        with pytest.raises(HTTPException):
            _validate_spoolman_slot_for_printer(_Printer("X1C"), 255, 4)
        _validate_spoolman_slot_for_printer(_Printer("X1C"), 255, 1)

    def test_request_schema_admits_unit_33(self):
        from backend.app.schemas.spoolman import _a_slot_ams_id

        assert _a_slot_ams_id(33) == 33
        with pytest.raises(ValueError):
            _a_slot_ams_id(34)


@pytest.mark.asyncio
async def test_spoolman_slot_check_widening_admits_the_ams3p():
    """The H3C-era table (ams_id 32 only) is rebuilt with unit 33, keeps its rows and is stable on a second start."""
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.ext.asyncio import create_async_engine

    from backend.app.core import database

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE TABLE printers (id INTEGER PRIMARY KEY)"))
            await conn.execute(text("INSERT INTO printers (id) VALUES (1)"))
            # The table as the previous release created it: AMS 3H (32) but no AMS 3P.
            await conn.execute(
                text(
                    "CREATE TABLE spoolman_slot_assignments ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "printer_id INTEGER NOT NULL REFERENCES printers(id) ON DELETE CASCADE, "
                    "ams_id INTEGER NOT NULL, "
                    "tray_id INTEGER NOT NULL, "
                    "spoolman_spool_id INTEGER NOT NULL, "
                    "assigned_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
                    "CONSTRAINT uq_slot_assignment UNIQUE(printer_id, ams_id, tray_id), "
                    "CONSTRAINT ck_ams_id_range CHECK ((ams_id >= 0 AND ams_id <= 7) OR ams_id = 32 "
                    "OR (ams_id >= 128 AND ams_id <= 191) OR ams_id = 255), "
                    "CONSTRAINT ck_tray_id_range CHECK (tray_id >= 0 AND (tray_id <= 3 "
                    "OR (ams_id IN (32, 255) AND tray_id <= 8))))"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO spoolman_slot_assignments (printer_id, ams_id, tray_id, spoolman_spool_id) "
                    "VALUES (1, 32, 8, 5), (1, 0, 2, 7)"
                )
            )
            # Before the migration the AMS 3P is refused.
            with pytest.raises(IntegrityError):
                async with conn.begin_nested():
                    await conn.execute(
                        text(
                            "INSERT INTO spoolman_slot_assignments (printer_id, ams_id, tray_id, spoolman_spool_id) "
                            "VALUES (1, 33, 6, 6)"
                        )
                    )

        async with engine.begin() as conn:
            original_is_sqlite = database.is_sqlite
            database.is_sqlite = lambda: True
            try:
                await database._migrate_widen_spoolman_slot_ams_id_range(conn)
                after_first = (
                    await conn.execute(text("SELECT sql FROM sqlite_master WHERE name='spoolman_slot_assignments'"))
                ).scalar_one()
                # A second start recognises the final form and changes nothing.
                await database._migrate_widen_spoolman_slot_ams_id_range(conn)
                after_second = (
                    await conn.execute(text("SELECT sql FROM sqlite_master WHERE name='spoolman_slot_assignments'"))
                ).scalar_one()
            finally:
                database.is_sqlite = original_is_sqlite
        assert after_first == after_second
        assert "ams_id IN (32, 33)" in after_first

        async with engine.begin() as conn:
            rows = (
                await conn.execute(
                    text("SELECT ams_id, tray_id, spoolman_spool_id FROM spoolman_slot_assignments ORDER BY id")
                )
            ).all()
            assert [tuple(r) for r in rows] == [(32, 8, 5), (0, 2, 7)]
            # The AMS 3P's last slot and a P3C's per-hotend external input are admitted now.
            await conn.execute(
                text(
                    "INSERT INTO spoolman_slot_assignments (printer_id, ams_id, tray_id, spoolman_spool_id) "
                    "VALUES (1, 33, 6, 8), (1, 255, 6, 9)"
                )
            )

        # Slot 4+ on a regular AMS and an unknown rack unit are still refused.
        for ams_id, tray_id in ((1, 4), (34, 0)):
            with pytest.raises(IntegrityError):
                async with engine.begin() as conn:
                    await conn.execute(
                        text(
                            "INSERT INTO spoolman_slot_assignments (printer_id, ams_id, tray_id, spoolman_spool_id) "
                            f"VALUES (1, {ams_id}, {tray_id}, 10)"
                        )
                    )
    finally:
        await engine.dispose()
