import httpx
import pytest

from backend.app.services.printer_providers.moonraker import MoonrakerPrinterClient, _generic_moonraker_tool_slots


def test_generic_moonraker_tool_slots_exposes_verified_multitool_sensor_state():
    status = {
        "toolhead": {"extruder": "extruder1"},
        "extruder": {"nozzle_diameter": 0.4},
        "extruder1": {"nozzle_diameter": 0.4},
        "extruder2": {"nozzle_diameter": 0.6},
        "filament_switch_sensor filament0": {"filament_detected": True},
        "filament_switch_sensor filament1": {"filament_detected": True},
        "filament_switch_sensor docked1": {"filament_detected": False},
        "filament_switch_sensor path_1": {"filament_detected": True},
    }

    assert _generic_moonraker_tool_slots(status) == [
        {
            "id": 0,
            "extruder": "extruder",
            "nozzle_diameter": "0.4",
            "active": False,
            "filament_present": True,
            "docked": None,
            "path_present": None,
        },
        {
            "id": 1,
            "extruder": "extruder1",
            "nozzle_diameter": "0.4",
            "active": True,
            "filament_present": True,
            "docked": False,
            "path_present": True,
        },
        {
            "id": 2,
            "extruder": "extruder2",
            "nozzle_diameter": "0.6",
            "active": False,
            "filament_present": None,
            "docked": None,
            "path_present": None,
        },
    ]


def test_generic_moonraker_tool_slots_ignores_single_tool_and_real_feeder_status():
    assert _generic_moonraker_tool_slots({"extruder": {}}) == []
    assert _generic_moonraker_tool_slots({"extruder": {}, "extruder1": {}, "filament_feed left": {}}) == []


def _moonraker_status_with_cfs(active_filament="A"):
    return {
        "print_stats": {
            "state": "printing",
            "filename": "Cube_PLA_19m27s.gcode",
            "print_duration": 120.0,
        },
        "virtual_sdcard": {"progress": 0.25},
        "display_status": {"progress": 0.25},
        "extruder": {"temperature": 215.0, "target": 220.0},
        "heater_bed": {"temperature": 59.0, "target": 60.0},
        "box": {
            "filament": 1,
            "state": "connect",
            "auto_refill": 1,
            "enable": 1,
            "same_material": [
                ["101001", "00A2989", ["T1A"], "PLA"],
                ["001001", "0fff014", ["T1B"], "PLA"],
                ["001001", "0ffffff", ["T1C"], "PLA"],
                ["001001", "09ea7ae", ["T1D"], "PLA"],
            ],
            "T1": {
                "state": "connect",
                "filament": active_filament,
                "temperature": "25",
                "dry_and_humidity": "48",
                "version": "1.4.2",
                "sn": "10000949645L325LWVB",
                "mode": "2",
                "remain_len": ["41", "100", "100", "100"],
                "color_value": ["00A2989", "0fff014", "0ffffff", "09ea7ae"],
                "material_type": ["101001", "001001", "001001", "001001"],
                "vender": [
                    "7C2250276A210100100A29890165000001000000",
                    "unknown",
                    "unknown",
                    "unknown",
                ],
                "change_color_num": ["0", -1, -1, -1],
            },
            "T2": {"state": "None"},
            "T3": {"state": "None"},
            "T4": {"state": "None"},
        },
        "filament_rack": {
            "remain_material_color": "0ffffff",
            "remain_material_type": "001001",
            "remain_material_velocity": 575.0,
        },
        "filament_switch_sensor filament_sensor": {"filament_detected": True},
    }


def _moonraker_status_with_snapmaker_u1():
    return {
        "print_stats": {
            "state": "printing",
            "filename": "U1_four_nozzle_test.gcode",
            "print_duration": 300.0,
            "estimated_time": 900.0,
            "info": {"current_layer": 8, "total_layer": 25},
        },
        "virtual_sdcard": {"progress": 0.2656660911143578, "file_position": 30003, "file_size": 112935},
        "display_status": {"progress": 0.41},
        "heater_bed": {"temperature": 60.0, "target": 65.0},
        "toolhead": {"extruder": "extruder2"},
        "temperature_sensor cavity": {"temperature": 34.5},
        "extruder": {"temperature": 205.0, "target": 210.0, "nozzle_diameter": 0.4},
        "extruder1": {"temperature": 35.0, "target": 0.0, "nozzle_diameter": 0.4},
        "extruder2": {"temperature": 215.0, "target": 220.0, "nozzle_diameter": 0.6},
        "extruder3": {"temperature": 31.0, "target": 0.0, "nozzle_diameter": 0.8},
        "filament_feed left": {
            "extruder1": {
                "module_exist": True,
                "filament_detected": True,
                "channel_state": "preload_finish",
                "channel_error": "ok",
            },
            "extruder0": {
                "module_exist": True,
                "filament_detected": True,
                "channel_state": "preload_finish",
                "channel_error": "ok",
                "filament_info": {
                    "MAIN_TYPE": "PLA",
                    "SUB_TYPE": "Matte",
                    "VENDOR": "Snapmaker",
                    "RGB_1": 0x3366CC,
                    "WEIGHT": 1000,
                    "remaining_weight": 640,
                    "CARD_UID": "ABC123",
                },
            },
        },
        "filament_feed right": {
            "extruder2": {
                "module_exist": True,
                "filament_detected": True,
                "channel_state": "load_finish",
                "channel_action_state": "load_finish",
                "channel_error": "ok",
                "tray_type": "PETG",
                "tray_color": "#ff8800",
                "remain": 42,
            },
            "extruder3": {
                "module_exist": True,
                "filament_detected": False,
                "channel_state": "wait_insert",
                "channel_error": "ok",
            },
        },
        "print_task_config": {
            "filament_vendor": ["Snapmaker", "Snapmaker", "Polymaker", "NONE"],
            "filament_type": ["PLA", "PLA", "PLA", "NONE"],
            "filament_sub_type": ["SnapSpeed", "SnapSpeed", "PolyLite", "NONE"],
            "filament_color_rgba": ["E72F1DFF", "080A0DFF", "1E88E5FF", "FFFFFFFF"],
            "filament_official": [True, True, False, False],
            "filament_sku": [900002, 900001, 0, 0],
            "filament_edit": [False, False, True, True],
            "filament_exist": [True, True, True, False],
        },
    }


def test_moonraker_normalizes_creality_k2_cfs_box_to_ams_shape(monkeypatch):
    client = MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")
    status = _moonraker_status_with_cfs("A")
    base_status = {
        key: status[key] for key in ("print_stats", "virtual_sdcard", "display_status", "extruder", "heater_bed")
    }
    cfs_status = {key: status[key] for key in ("box", "filament_rack", "filament_switch_sensor filament_sensor")}
    monkeypatch.setattr(client, "_query_objects", lambda object_names: base_status)
    monkeypatch.setattr(client, "_query_cfs_status", lambda *args, **kwargs: cfs_status)
    monkeypatch.setattr(client, "_query_fan_status", lambda *args, **kwargs: {})

    assert client.request_status_update() is True

    assert client.state.state == "RUNNING"
    assert client.state.progress == 25.0
    assert client.state.raw_data["box"]["state"] == "connect"
    assert client.state.raw_data["filament_rack"]["remain_material_type"] == "001001"
    assert client.state.raw_data["cfs"]["active_slots"] == ["T1A"]
    assert client.state.tray_now == 0
    assert client.state.raw_data["cfs"]["filament_detected"] is True

    ams = client.state.raw_data["ams"]
    assert len(ams) == 1
    assert ams[0]["id"] == 0
    assert ams[0]["humidity"] == 48
    assert ams[0]["temp"] == 25
    assert ams[0]["name"] == "CFS T1"
    assert ams[0]["tray"] == [
        {
            "id": 0,
            "slot": "T1A",
            "tray_type": "PLA",
            "material_code": "101001",
            "tray_color": "#0A2989",
            "remain": 41,
            "active": True,
            "state": 11,
            "tray_uuid": "T1A",
            "tag_uid": "",
            "vendor": "7C2250276A210100100A29890165000001000000",
        },
        {
            "id": 1,
            "slot": "T1B",
            "tray_type": "PLA",
            "material_code": "001001",
            "tray_color": "#fff014",
            "remain": 100,
            "active": False,
            "state": 11,
            "tray_uuid": "T1B",
            "tag_uid": "",
            "vendor": "unknown",
        },
        {
            "id": 2,
            "slot": "T1C",
            "tray_type": "PLA",
            "material_code": "001001",
            "tray_color": "#ffffff",
            "remain": 100,
            "active": False,
            "state": 11,
            "tray_uuid": "T1C",
            "tag_uid": "",
            "vendor": "unknown",
        },
        {
            "id": 3,
            "slot": "T1D",
            "tray_type": "PLA",
            "material_code": "001001",
            "tray_color": "#9ea7ae",
            "remain": 100,
            "active": False,
            "state": 11,
            "tray_uuid": "T1D",
            "tag_uid": "",
            "vendor": "unknown",
        },
    ]


def test_moonraker_keeps_cfs_trays_when_active_filament_is_none(monkeypatch):
    client = MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")
    status = _moonraker_status_with_cfs("None")
    base_status = {
        key: status[key] for key in ("print_stats", "virtual_sdcard", "display_status", "extruder", "heater_bed")
    }
    cfs_status = {key: status[key] for key in ("box", "filament_rack", "filament_switch_sensor filament_sensor")}
    monkeypatch.setattr(client, "_query_objects", lambda object_names: base_status)
    monkeypatch.setattr(client, "_query_cfs_status", lambda *args, **kwargs: cfs_status)
    monkeypatch.setattr(client, "_query_fan_status", lambda *args, **kwargs: {})

    assert client.request_status_update() is True

    assert client.state.raw_data["cfs"]["active_slots"] == []
    assert client.state.tray_now == 255
    trays = client.state.raw_data["ams"][0]["tray"]
    assert [tray["slot"] for tray in trays] == ["T1A", "T1B", "T1C", "T1D"]
    assert all(tray["active"] is False for tray in trays)
    assert all(tray["state"] == 11 for tray in trays)


def test_moonraker_normalizes_snapmaker_u1_nozzles_chamber_and_feed_slots(monkeypatch):
    client = MoonrakerPrinterClient("http://snapmaker-u1.local:7125", printer_model="Snapmaker U1")
    status = _moonraker_status_with_snapmaker_u1()
    base_status = {
        key: status[key] for key in ("print_stats", "virtual_sdcard", "display_status", "heater_bed", "toolhead")
    }
    u1_status = {
        key: value
        for key, value in status.items()
        if key
        in {
            "temperature_sensor cavity",
            "extruder",
            "extruder1",
            "extruder2",
            "extruder3",
            "filament_feed left",
            "filament_feed right",
            "print_task_config",
        }
    }
    monkeypatch.setattr(client, "_query_objects", lambda object_names: base_status)
    monkeypatch.setattr(client, "_query_cfs_status", lambda *args, **kwargs: {})
    monkeypatch.setattr(client, "_query_snapmaker_u1_status", lambda *args, **kwargs: u1_status)
    monkeypatch.setattr(client, "_query_fan_status", lambda *args, **kwargs: {})

    assert client.request_status_update() is True

    assert client.state.state == "RUNNING"
    assert client.state.progress == 41.0
    assert client.state.remaining_time == 10
    assert client.state.layer_num == 8
    assert client.state.total_layers == 25
    assert client.state.active_extruder == 2
    assert client.state.temperatures["chamber"] == 34.5
    assert client.state.temperatures["nozzle"] == 205.0
    assert client.state.temperatures["nozzle_3"] == 215.0
    assert [nozzle.nozzle_diameter for nozzle in client.state.nozzles] == ["0.4", "0.4", "0.6", "0.8"]

    ams = client.state.raw_data["ams"]
    snapmaker = client.state.raw_data["snapmaker_u1"]
    assert ams[0]["name"] == "Snapmaker U1 Feeders"
    assert ams[0]["module_type"] == "snapmaker_u1"
    assert [tray["slot"] for tray in ams[0]["tray"]] == ["U1-E0", "U1-E1", "U1-E2", "U1-E3"]
    assert ams[0]["tray"][0]["tray_type"] == "PLA"
    assert ams[0]["tray"][0]["tray_sub_brands"] == "SnapSpeed"
    assert ams[0]["tray"][0]["tray_color"] == "#E72F1D"
    assert ams[0]["tray"][0]["remain"] == 64
    assert ams[0]["tray"][0]["remaining_weight"] == 640
    assert ams[0]["tray"][0]["filament_source"] == "rfid"
    assert ams[0]["tray"][2]["tray_type"] == "PLA"
    assert ams[0]["tray"][2]["tray_sub_brands"] == "PolyLite"
    assert ams[0]["tray"][2]["tray_color"] == "#1E88E5"
    assert ams[0]["tray"][2]["filament_source"] == "manual"
    assert ams[0]["tray"][2]["loaded_to_extruder"] is True
    assert ams[0]["tray"][2]["active"] is True
    assert ams[0]["tray"][3]["state"] == 9
    assert ams[0]["tray"][3]["tray_color"] is None
    assert snapmaker["loaded_to_extruder_slots"] == ["U1-E2"]
    assert snapmaker["loaded_to_feeder_slots"] == ["U1-E0", "U1-E1", "U1-E2"]
    # Slots without RFID remain stay unknown (-1) rather than false 0%.
    assert ams[0]["tray"][1]["remain"] == -1


def test_moonraker_snapmaker_u1_fills_remain_from_spoolman_spool_ids(monkeypatch):
    """SpoolLink exposes filament_spool_id without remain %; resolve via Moonraker proxy."""
    client = MoonrakerPrinterClient("http://snapmaker-u1.local:7125", printer_model="Snapmaker U1")
    status = _moonraker_status_with_snapmaker_u1()
    # Real U1 SpoolLink payloads have spool IDs but no remain on filament_feed.
    status["filament_feed left"]["extruder0"].pop("filament_info", None)
    status["filament_feed right"]["extruder2"].pop("remain", None)
    status["print_task_config"]["filament_spool_id"] = [25, 105, 15, 0]
    base_status = {
        key: status[key] for key in ("print_stats", "virtual_sdcard", "display_status", "heater_bed", "toolhead")
    }
    u1_status = {
        key: value
        for key, value in status.items()
        if key
        in {
            "temperature_sensor cavity",
            "extruder",
            "extruder1",
            "extruder2",
            "extruder3",
            "filament_feed left",
            "filament_feed right",
            "print_task_config",
        }
    }
    monkeypatch.setattr(client, "_query_objects", lambda object_names: base_status)
    monkeypatch.setattr(client, "_query_cfs_status", lambda *args, **kwargs: {})
    monkeypatch.setattr(client, "_query_snapmaker_u1_status", lambda *args, **kwargs: u1_status)
    monkeypatch.setattr(client, "_query_fan_status", lambda *args, **kwargs: {})
    monkeypatch.setattr(
        client,
        "_jsonrpc",
        lambda method, params=None: (
            [
                {
                    "id": 25,
                    "remaining_weight": 398.2,
                    "filament": {
                        "weight": 1000.0,
                        "name": "Charcoal",
                        "material": "PLA",
                        "vendor": {"name": "Bambu Lab"},
                    },
                },
                {
                    "id": 105,
                    "remaining_weight": 851.8,
                    "filament": {
                        "weight": 1000.0,
                        "name": "Indigo Purple",
                        "material": "PLA",
                        "vendor": {"name": "Bambu Lab"},
                    },
                },
                {
                    "id": 15,
                    "remaining_weight": 74.1,
                    "filament": {
                        "weight": 1000.0,
                        "name": "Cobalt Blue",
                        "material": "PLA",
                        "vendor": {"name": "Bambu Lab"},
                    },
                },
            ]
            if method == "server.spoolman.proxy"
            else None
        ),
    )

    assert client.request_status_update() is True

    trays = client.state.raw_data["ams"][0]["tray"]
    assert trays[0]["filament_spool_id"] == 25
    assert trays[0]["remain"] == 40
    assert trays[0]["remaining_weight"] == 398.2
    assert trays[0]["filament_spool_brand"] == "Bambu Lab"
    assert trays[0]["filament_spool_material"] == "PLA"
    assert trays[0]["filament_spool_color_name"] == "Charcoal"
    assert trays[1]["filament_spool_id"] == 105
    assert trays[1]["remain"] == 85
    assert trays[2]["filament_spool_id"] == 15
    assert trays[2]["remain"] == 7
    assert trays[2]["filament_spool_color_name"] == "Cobalt Blue"
    assert trays[3].get("filament_spool_id") in (None, 0)
    assert trays[3]["remain"] == -1


def _u1_start_print_client(monkeypatch):
    client = MoonrakerPrinterClient("http://snapmaker-u1.local:7125", printer_model="Snapmaker U1")
    client.state.raw_data["snapmaker_u1"] = {"type": "snapmaker_u1"}
    client.state.raw_data["ams"] = [{"id": 0, "module_type": "snapmaker_u1", "tray": []}]
    sent: list[str] = []
    posts: list[tuple[str, dict]] = []
    monkeypatch.setattr(client, "send_gcode", lambda script: sent.append(script) or True)
    monkeypatch.setattr(client, "_post", lambda path, payload: posts.append((path, payload)) or {})
    return client, sent, posts


def test_moonraker_start_print_sends_u1_extruder_map_before_start(monkeypatch):
    client, sent, posts = _u1_start_print_client(monkeypatch)

    assert client.start_print("models/benchy.gcode", ams_mapping=[2, 0]) is True

    assert sent == [
        "SET_PRINT_EXTRUDER_MAP CONFIG_EXTRUDER=0 MAP_EXTRUDER=2\n"
        "SET_PRINT_EXTRUDER_MAP CONFIG_EXTRUDER=1 MAP_EXTRUDER=0\n"
        "SET_PRINT_USED_EXTRUDERS EXTRUDERS=2,0"
    ]
    assert posts == [("printer/print/start", {"filename": "models/benchy.gcode"})]


def test_moonraker_start_print_skips_u1_map_when_mapping_is_empty(monkeypatch):
    client, sent, posts = _u1_start_print_client(monkeypatch)

    assert client.start_print("models/benchy.gcode") is True
    assert client.start_print("models/benchy.gcode", ams_mapping=[-1, -1]) is True
    assert client.start_print("models/benchy.gcode", ams_mapping=[5]) is True

    assert sent == []
    assert posts == [
        ("printer/print/start", {"filename": "models/benchy.gcode"}),
        ("printer/print/start", {"filename": "models/benchy.gcode"}),
        ("printer/print/start", {"filename": "models/benchy.gcode"}),
    ]


def test_moonraker_start_print_does_not_send_u1_map_on_generic_moonraker(monkeypatch):
    client = MoonrakerPrinterClient("http://klipper.local:7125", printer_model="Ender 3")
    sent: list[str] = []
    posts: list[tuple[str, dict]] = []
    monkeypatch.setattr(client, "send_gcode", lambda script: sent.append(script) or True)
    monkeypatch.setattr(client, "_post", lambda path, payload: posts.append((path, payload)) or {})

    assert client.start_print("models/cube.gcode", ams_mapping=[2, 0]) is True

    assert sent == []
    assert posts == [("printer/print/start", {"filename": "models/cube.gcode"})]


def test_moonraker_u1_extruder_map_aborts_start_when_gcode_is_refused(monkeypatch):
    client, sent, posts = _u1_start_print_client(monkeypatch)

    def refuse(script: str) -> bool:
        sent.append(script)
        return False

    monkeypatch.setattr(client, "send_gcode", refuse)

    assert client.start_print("models/benchy.gcode", ams_mapping=[1]) is False
    assert sent == ["SET_PRINT_EXTRUDER_MAP CONFIG_EXTRUDER=0 MAP_EXTRUDER=1\nSET_PRINT_USED_EXTRUDERS EXTRUDERS=1"]
    assert posts == []
    assert "U1 extruder map" in (client.last_error or "")


def test_moonraker_snapmaker_u1_clears_active_extruder_when_toolhead_reports_none(monkeypatch):
    client = MoonrakerPrinterClient("http://snapmaker-u1.local:7125", printer_model="Snapmaker U1")
    status = _moonraker_status_with_snapmaker_u1()
    status["toolhead"] = {"extruder": ""}
    base_status = {
        key: status[key] for key in ("print_stats", "virtual_sdcard", "display_status", "extruder", "heater_bed")
    }
    u1_status = {
        key: value
        for key, value in status.items()
        if key not in {"print_stats", "virtual_sdcard", "display_status", "extruder", "heater_bed"}
    }
    monkeypatch.setattr(client, "_query_objects", lambda object_names: base_status)
    monkeypatch.setattr(client, "_query_cfs_status", lambda *args, **kwargs: {})
    monkeypatch.setattr(client, "_query_fan_status", lambda *args, **kwargs: {})
    monkeypatch.setattr(client, "_query_snapmaker_u1_status", lambda *args, **kwargs: u1_status)

    assert client.request_status_update() is True

    assert client.state.active_extruder == -1
    assert client.state.tray_now == 255
    trays = client.state.raw_data["ams"][0]["tray"]
    assert [tray["slot"] for tray in trays if tray.get("active")] == []
    assert client.state.raw_data["snapmaker_u1"]["active_extruder"] is None


def test_moonraker_controls_snapmaker_u1_cavity_fan(monkeypatch):
    client = MoonrakerPrinterClient("http://snapmaker-u1.local:7125", printer_model="Snapmaker U1")
    sent: list[str] = []
    monkeypatch.setattr(client, "_available_objects", lambda: ["fan", "fan_generic cavity_fan"])
    monkeypatch.setattr(client, "send_gcode", lambda script: sent.append(script) or True)

    assert client.set_fan_speed("chamber", 50) is True
    assert sent == ["SET_FAN_SPEED FAN=cavity_fan SPEED=0.50"]


def test_moonraker_controls_part_cooling_fan_with_m106(monkeypatch):
    client = MoonrakerPrinterClient("http://moonraker.local:7125", printer_model="Generic Klipper Printer")
    sent: list[str] = []
    monkeypatch.setattr(client, "_available_objects", lambda: ["fan"])
    monkeypatch.setattr(client, "send_gcode", lambda script: sent.append(script) or True)

    assert client.set_fan_speed("part", 50) is True
    assert sent == ["M106 S128"]


def test_moonraker_complete_state_clamps_progress_and_remaining_time(monkeypatch):
    client = MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")
    status = _moonraker_status_with_cfs("None")
    status["print_stats"] = {
        "state": "complete",
        "filename": "short-test.gcode",
        "print_duration": 90.0,
        "total_duration": 95.0,
    }
    # K2 firmware can leave display/virtual_sdcard progress behind on very short
    # jobs after print_stats has already moved to complete. Terminal states must
    # win over stale fractional progress so the dashboard and archive lifecycle
    # don't keep showing an in-progress ETA.
    status["virtual_sdcard"] = {"progress": 0.18, "file_position": 1234}
    status["display_status"] = {"progress": 0.18}
    base_status = {
        key: status[key] for key in ("print_stats", "virtual_sdcard", "display_status", "extruder", "heater_bed")
    }
    cfs_status = {key: status[key] for key in ("box", "filament_rack", "filament_switch_sensor filament_sensor")}
    monkeypatch.setattr(client, "_query_objects", lambda object_names: base_status)
    monkeypatch.setattr(client, "_query_cfs_status", lambda *args, **kwargs: cfs_status)
    monkeypatch.setattr(client, "_query_fan_status", lambda *args, **kwargs: {})

    assert client.request_status_update() is True

    assert client.state.state == "FINISH"
    assert client.state.progress == 100.0
    assert client.state.remaining_time == 0


def test_moonraker_uses_file_position_progress_when_fractional_progress_is_stale(monkeypatch):
    client = MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")
    status = _moonraker_status_with_cfs("A")
    status["print_stats"] = {
        "state": "printing",
        "filename": "tiny-cube.gcode",
        "print_duration": 30.0,
        "estimated_time": 90.0,
    }
    status["virtual_sdcard"] = {"progress": 0.21, "file_position": 6000, "file_size": 10000}
    status["display_status"] = {"progress": 0.21}
    base_status = {
        key: status[key] for key in ("print_stats", "virtual_sdcard", "display_status", "extruder", "heater_bed")
    }
    cfs_status = {key: status[key] for key in ("box", "filament_rack", "filament_switch_sensor filament_sensor")}
    monkeypatch.setattr(client, "_query_objects", lambda object_names: base_status)
    monkeypatch.setattr(client, "_query_cfs_status", lambda *args, **kwargs: cfs_status)
    monkeypatch.setattr(client, "_query_fan_status", lambda *args, **kwargs: {})

    assert client.request_status_update() is True

    assert client.state.state == "RUNNING"
    assert client.state.progress == 60.0
    assert client.state.remaining_time == 1


def test_moonraker_send_gcode_treats_verified_read_timeout_as_accepted(monkeypatch):
    client = MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")
    refreshed = False

    def timeout_post(path, data):
        raise __import__("httpx").ReadTimeout("timed out")

    def refresh_status():
        nonlocal refreshed
        refreshed = True
        client.state.connected = True
        return True

    monkeypatch.setattr(client, "_post", timeout_post)
    monkeypatch.setattr(client, "request_status_update", refresh_status)

    assert client.send_gcode("G28") is True
    assert refreshed is True


def test_moonraker_discovers_and_normalizes_webcams(monkeypatch):
    client = MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")
    client.state.connected = True  # skip live connect() in discover_webcams
    monkeypatch.setattr(
        client,
        "_get",
        lambda path: {
            "webcams": [
                {
                    "name": "Nozzle Cam",
                    "stream_url": "/webcam/?action=stream",
                    "snapshot_url": "http://camera.local/snapshot.jpg",
                }
            ]
        },
    )

    assert client.discover_webcams() == [
        {
            "name": "Nozzle Cam",
            # Relative webcam paths resolve to the UI host (port 80), not Moonraker :7125
            "stream_url": "http://k2-plus.local/webcam/?action=stream",
            "snapshot_url": "http://camera.local/snapshot.jpg",
            "camera_type": "mjpeg",
            "enabled": True,
            "raw": {
                "name": "Nozzle Cam",
                "stream_url": "/webcam/?action=stream",
                "snapshot_url": "http://camera.local/snapshot.jpg",
            },
        }
    ]


def test_moonraker_webcam_discovery_returns_empty_for_k2_without_moonraker_webcams(monkeypatch):
    client = MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")
    client.state.connected = True
    monkeypatch.setattr(client, "_get", lambda path: {"webcams": []})

    assert client.discover_webcams() == []


def test_moonraker_relative_webcam_url_uses_ui_port_not_api_port():
    from backend.app.services.printer_providers.moonraker import _absolute_moonraker_camera_url

    assert (
        _absolute_moonraker_camera_url(
            "http://10.0.0.126:7125",
            "/webcam/?action=stream",
        )
        == "http://10.0.0.126/webcam/?action=stream"
    )
    assert (
        _absolute_moonraker_camera_url(
            "http://10.0.0.126",
            "/webcam/?action=stream",
        )
        == "http://10.0.0.126/webcam/?action=stream"
    )


def test_moonraker_cfs_load_uses_verified_m8200_slot_select(monkeypatch):
    client = MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")
    sent: list[str] = []

    monkeypatch.setattr(client, "send_gcode", lambda script: sent.append(script) or True)

    assert client.ams_load_filament(2) is True

    assert sent == ["M8200 P\nM8200 L I2\nM8200 O"]


def test_moonraker_cfs_unload_uses_verified_m8200_sequence(monkeypatch):
    client = MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")
    sent: list[str] = []

    monkeypatch.setattr(client, "send_gcode", lambda script: sent.append(script) or True)

    assert client.ams_unload_filament(1) is True

    assert sent == ["M8200 P\nM8200 C\nM8200 R\nM8200 O"]


def test_moonraker_cfs_load_rejects_invalid_slot():
    client = MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")

    assert client.ams_load_filament(16) is False


def test_moonraker_start_print_selects_mapped_cfs_slot_before_print(monkeypatch):
    client = MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")
    client.state.raw_data["cfs"] = {"type": "creality_cfs"}
    client.state.raw_data["ams"] = [{"id": 0, "module_type": "cfs", "tray": []}]
    client.state.tray_now = 0
    sent: list[str] = []
    posts: list[tuple[str, dict]] = []

    def send_gcode(script: str) -> bool:
        sent.append(script)
        if "M8200 L I1" in script:
            client.state.tray_now = 1
        elif "M8200 R" in script:
            client.state.tray_now = 255
        return True

    monkeypatch.setattr(client, "send_gcode", send_gcode)
    monkeypatch.setattr(client, "request_status_update", lambda: True)
    monkeypatch.setattr(client, "_post", lambda path, payload: posts.append((path, payload)) or {})

    assert client.start_print("models/cube.gcode", ams_mapping=[1]) is True

    assert sent == [
        "M8200 P\nM8200 C\nM8200 R\nM8200 O",
        "M8200 P\nM8200 L I1\nM8200 O",
    ]
    assert posts == [("printer/print/start", {"filename": "models/cube.gcode"})]


def test_moonraker_start_print_does_not_reload_already_selected_cfs_slot(monkeypatch):
    client = MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")
    client.state.raw_data["cfs"] = {"type": "creality_cfs"}
    client.state.raw_data["ams"] = [{"id": 0, "module_type": "cfs", "tray": []}]
    client.state.tray_now = 2
    sent: list[str] = []
    posts: list[tuple[str, dict]] = []

    monkeypatch.setattr(client, "send_gcode", lambda script: sent.append(script) or True)
    monkeypatch.setattr(client, "request_status_update", lambda: True)
    monkeypatch.setattr(client, "_post", lambda path, payload: posts.append((path, payload)) or {})

    assert client.start_print("models/cube.gcode", ams_mapping=[2]) is True

    assert sent == []
    assert posts == [("printer/print/start", {"filename": "models/cube.gcode"})]


def test_moonraker_start_print_aborts_when_cfs_slot_selection_cannot_be_verified(monkeypatch):
    client = MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")
    client.state.raw_data["cfs"] = {"type": "creality_cfs"}
    client.state.raw_data["ams"] = [{"id": 0, "module_type": "cfs", "tray": []}]
    client.state.tray_now = 0
    sent: list[str] = []
    posts: list[tuple[str, dict]] = []

    monkeypatch.setattr(client, "send_gcode", lambda script: sent.append(script) or True)
    monkeypatch.setattr(client, "request_status_update", lambda: True)
    monkeypatch.setattr(client, "_post", lambda path, payload: posts.append((path, payload)) or {})
    monkeypatch.setattr(client, "_toolhead_fully_homed", lambda: True)
    monkeypatch.setattr(MoonrakerPrinterClient, "_CFS_VERIFY_TIMEOUT_S", 0.0)

    assert client.start_print("models/cube.gcode", ams_mapping=[1]) is False

    assert sent == [
        "M8200 P\nM8200 C\nM8200 R\nM8200 O",
        "M8200 P\nM8200 L I1\nM8200 O",
    ]
    assert posts == []


def test_moonraker_cfs_refresh_is_disabled_after_k2_firmware_crash_report(monkeypatch):
    client = MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")
    sent: list[str] = []
    monkeypatch.setattr(client, "_get", lambda path: {"objects": ["box", "gcode_macro BOX_INFO_REFRESH"]})
    monkeypatch.setattr(client, "send_gcode", lambda script: sent.append(script) or True)

    assert client.ams_refresh_tray(0, 1) == (False, "CFS RFID refresh is disabled for Creality K2 printers")
    assert sent == []


def test_moonraker_list_files_accepts_storage_keyword_and_uses_it(monkeypatch):
    client = MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")
    requested: list[str] = []

    def fake_get(path):
        requested.append(path)
        return {"result": [{"path": "cube.gcode", "size": 42, "modified": 1700000000}]}

    monkeypatch.setattr(client, "_get", fake_get)

    files = client.list_files("/", storage="gcodes")

    assert requested == ["server/files/list?root=gcodes"]
    assert files[0]["name"] == "cube.gcode"


def test_moonraker_list_files_tries_common_k2_roots_when_default_root_is_empty(monkeypatch):
    client = MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")
    requested: list[str] = []

    def fake_get(path):
        requested.append(path)
        if path == "server/files/list?root=gcodes":
            return {"result": []}
        if path == "server/files/list?root=local":
            return {"result": [{"path": "benchy.gcode", "size": 100}]}
        return {"result": []}

    monkeypatch.setattr(client, "_get", fake_get)

    files = client.list_files("/")

    assert requested[:2] == ["server/files/list?root=gcodes", "server/files/list?root=local"]
    assert files[0]["name"] == "benchy.gcode"


def test_moonraker_list_files_returns_empty_when_valid_root_is_empty_and_fallback_roots_fail(monkeypatch):
    client = MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")

    def fake_get(path):
        if path == "server/files/list?root=gcodes":
            return {"result": []}
        raise RuntimeError("root not found")

    monkeypatch.setattr(client, "_get", fake_get)

    assert client.list_files("/") == []


def test_moonraker_list_files_filters_flat_root_listing_to_requested_folder(monkeypatch):
    client = MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")

    def fake_get(path):
        assert path == "server/files/list?root=gcodes&path=cache"
        return {
            "result": [
                {"path": "cube.gcode", "size": 42},
                {"path": "cache/cached-cube.gcode", "size": 100},
                {"path": "cache/nested/hidden.gcode", "size": 200},
                {"path": "models/model.gcode", "size": 300},
            ]
        }

    monkeypatch.setattr(client, "_get", fake_get)

    files = client.list_files("/cache", storage="gcodes")

    assert [file["name"] for file in files] == ["cached-cube.gcode", "nested"]
    assert [file["type"] for file in files] == ["file", "directory"]
    assert [file["path"] for file in files] == ["/cache/cached-cube.gcode", "/cache/nested"]


@pytest.mark.parametrize(
    ("method_name", "expected_path"),
    [
        ("pause_print", "printer/print/pause"),
        ("resume_print", "printer/print/resume"),
    ],
)
def test_moonraker_print_control_commands_use_the_expected_endpoint(monkeypatch, method_name, expected_path):
    client = MoonrakerPrinterClient("http://klipper.local:7125")
    calls = []

    def fake_post(path, payload):
        calls.append((path, payload))
        return {"result": "ok"}

    monkeypatch.setattr(client, "_post", fake_post)

    assert getattr(client, method_name)() is True
    assert calls == [(expected_path, {})]


def test_moonraker_print_control_commands_idempotent_when_state_matches():
    client = MoonrakerPrinterClient("http://klipper.local:7125")
    client._has_status_sample = True

    # When already paused, pause_print succeeds without HTTP call
    client.state.state = "PAUSE"
    assert client.pause_print() is True

    # When not running, pause_print returns False safely
    client.state.state = "IDLE"
    assert client.pause_print() is False

    # When already running, resume_print succeeds without HTTP call
    client.state.state = "RUNNING"
    assert client.resume_print() is True

    # When not paused, resume_print returns False safely
    client.state.state = "IDLE"
    assert client.resume_print() is False

    # When idle/finished, stop_print succeeds idempotently without HTTP call
    client.state.state = "IDLE"
    assert client.stop_print() is True
    client.state.state = "FINISH"
    assert client.stop_print() is True


@pytest.mark.parametrize("method_name", ["pause_print", "resume_print"])
def test_moonraker_print_control_commands_preserve_transport_errors(monkeypatch, method_name):
    client = MoonrakerPrinterClient("http://klipper.local:7125")

    def failing_post(path, payload):
        raise RuntimeError("Moonraker rejected command")

    monkeypatch.setattr(client, "_post", failing_post)

    with pytest.raises(RuntimeError, match="Moonraker rejected command"):
        getattr(client, method_name)()


def _moonraker_http_400(path: str) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", f"http://klipper.local:7125/{path}")
    response = httpx.Response(400, request=request, json={"error": {"message": "rejected"}})
    return httpx.HTTPStatusError("400 Bad Request", request=request, response=response)


@pytest.mark.parametrize(
    ("method_name", "path", "known_state", "state_after_refresh"),
    [
        ("pause_print", "printer/print/pause", "RUNNING", "PAUSE"),
        ("resume_print", "printer/print/resume", "PAUSE", "RUNNING"),
        ("stop_print", "printer/print/cancel", "RUNNING", "IDLE"),
        ("stop_print", "printer/print/cancel", "PAUSE", "CANCELLED"),
    ],
)
def test_moonraker_control_400_is_success_only_when_refresh_shows_target_state(
    monkeypatch, method_name, path, known_state, state_after_refresh
):
    client = MoonrakerPrinterClient("http://klipper.local:7125")
    client._has_status_sample = True
    client.state.state = known_state
    refreshes = []

    def fake_post(p, payload):
        raise _moonraker_http_400(p)

    def fake_refresh():
        refreshes.append(True)
        client.state.state = state_after_refresh
        return True

    monkeypatch.setattr(client, "_post", fake_post)
    monkeypatch.setattr(client, "request_status_update", fake_refresh)

    assert getattr(client, method_name)() is True
    assert refreshes == [True]


@pytest.mark.parametrize(
    ("method_name", "known_state", "state_after_refresh"),
    [
        ("pause_print", "RUNNING", "RUNNING"),
        ("resume_print", "PAUSE", "PAUSE"),
        ("stop_print", "RUNNING", "RUNNING"),
        ("stop_print", "PAUSE", "PAUSE"),
    ],
)
def test_moonraker_control_400_is_reraised_when_printer_did_not_reach_target(
    monkeypatch, method_name, known_state, state_after_refresh
):
    client = MoonrakerPrinterClient("http://klipper.local:7125")
    client._has_status_sample = True
    client.state.state = known_state

    def fake_post(p, payload):
        raise _moonraker_http_400(p)

    def fake_refresh():
        client.state.state = state_after_refresh
        return True

    monkeypatch.setattr(client, "_post", fake_post)
    monkeypatch.setattr(client, "request_status_update", fake_refresh)

    with pytest.raises(httpx.HTTPStatusError):
        getattr(client, method_name)()


def test_moonraker_control_400_reraises_original_error_when_refresh_fails(monkeypatch):
    client = MoonrakerPrinterClient("http://klipper.local:7125")
    client._has_status_sample = True
    client.state.state = "RUNNING"
    original = _moonraker_http_400("printer/print/pause")

    def fake_post(p, payload):
        raise original

    def fake_refresh():
        raise httpx.ConnectError("printer unreachable")

    monkeypatch.setattr(client, "_post", fake_post)
    monkeypatch.setattr(client, "request_status_update", fake_refresh)

    with pytest.raises(httpx.HTTPStatusError) as caught:
        client.pause_print()
    assert caught.value is original


def test_moonraker_control_non_400_errors_are_not_swallowed(monkeypatch):
    client = MoonrakerPrinterClient("http://klipper.local:7125")
    client._has_status_sample = True
    client.state.state = "RUNNING"
    request = httpx.Request("POST", "http://klipper.local:7125/printer/print/pause")
    error = httpx.HTTPStatusError("500", request=request, response=httpx.Response(500, request=request))

    def fake_post(p, payload):
        raise error

    def fake_refresh():
        raise AssertionError("status must not be refreshed for non-400 errors")

    monkeypatch.setattr(client, "_post", fake_post)
    monkeypatch.setattr(client, "request_status_update", fake_refresh)

    with pytest.raises(httpx.HTTPStatusError):
        client.pause_print()


def test_moonraker_refreshes_active_gcode_metadata(monkeypatch):
    """Archive fallbacks must use the real active G-code, never a fabricated 3MF."""
    client = MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")
    client.state.gcode_file = "models/cube.gcode"
    requested: list[str] = []

    def get(path: str):
        requested.append(path)
        return {
            "filename": "models/cube.gcode",
            "estimated_time": 1234.5,
            "layer_height": 0.2,
            "object_height": 10.0,
            "filament_total": 4567.8,
            "slicer": "OrcaSlicer",
            "thumbnails": [{"width": 320, "height": 240, "relative_path": ".thumbs/cube.png"}],
        }

    monkeypatch.setattr(client, "_get", get)

    assert client.refresh_current_file_metadata() == {
        "source": "moonraker_file_metadata",
        "raw_filename": "models/cube.gcode",
        "print_time_seconds": 1234,
        "layer_height": 0.2,
        "total_layers": 50,
        "filament_total_mm": 4567.8,
        "slicer": "OrcaSlicer",
        "thumbnails": [{"width": 320, "height": 240, "relative_path": ".thumbs/cube.png"}],
        "thumbnail_path": "models/.thumbs/cube.png",
        "raw_metadata": {
            "filename": "models/cube.gcode",
            "estimated_time": 1234.5,
            "layer_height": 0.2,
            "object_height": 10.0,
            "filament_total": 4567.8,
            "slicer": "OrcaSlicer",
            "thumbnails": [{"width": 320, "height": 240, "relative_path": ".thumbs/cube.png"}],
        },
    }
    assert requested == ["server/files/metadata?filename=models%2Fcube.gcode"]


def test_moonraker_motion_prefers_gcode_position_and_reads_z_offset():
    from backend.app.services.printer_providers.moonraker import _moonraker_motion

    position, z_offset = _moonraker_motion(
        {
            "toolhead": {"position": [1.0, 2.0, 3.0, 0.0]},
            "gcode_move": {"gcode_position": [117.5, 42.25, 0.4, 12.0], "homing_origin": [0.0, 0.0, -0.035, 0.0]},
        }
    )
    assert position == {"x": 117.5, "y": 42.25, "z": 0.4}
    assert z_offset == -0.035


def test_moonraker_motion_falls_back_to_toolhead_and_tolerates_missing_data():
    from backend.app.services.printer_providers.moonraker import _moonraker_motion

    assert _moonraker_motion({"toolhead": {"position": [10, 20, 5, 0]}}) == ({"x": 10.0, "y": 20.0, "z": 5.0}, None)
    assert _moonraker_motion({}) == (None, None)
    assert _moonraker_motion({"gcode_move": {"gcode_position": [None, 1, 2]}}) == (None, None)


def test_moonraker_status_update_exposes_position_and_z_offset(monkeypatch):
    client = MoonrakerPrinterClient("http://moonraker.local:7125", printer_model="Generic Klipper Printer")
    base_status = {
        "print_stats": {"state": "standby"},
        "virtual_sdcard": {},
        "display_status": {},
        "extruder": {"temperature": 25.0, "target": 0.0},
        "heater_bed": {"temperature": 24.0, "target": 0.0},
    }
    motion_status = {
        "toolhead": {"extruder": "extruder", "position": [0, 0, 0, 0]},
        "gcode_move": {"gcode_position": [100.0, 50.0, 10.0, 0.0], "homing_origin": [0.0, 0.0, 0.05, 0.0]},
    }

    def query(object_names):
        if "gcode_move" in object_names:
            return {name: motion_status[name] for name in object_names if name in motion_status}
        return dict(base_status)

    monkeypatch.setattr(client, "_available_objects", lambda: ["toolhead", "gcode_move", "extruder", "heater_bed"])
    monkeypatch.setattr(client, "_query_objects", query)
    monkeypatch.setattr(client, "_query_cfs_status", lambda *args, **kwargs: {})
    monkeypatch.setattr(client, "_query_fan_status", lambda *args, **kwargs: {})
    monkeypatch.setattr(client, "_query_snapmaker_u1_status", lambda *args, **kwargs: {})

    assert client.request_status_update() is True

    assert client.state.raw_data["position"] == {"x": 100.0, "y": 50.0, "z": 10.0}
    assert client.state.raw_data["z_offset"] == 0.05

    from backend.app.services.printer_manager import printer_state_to_dict

    payload = printer_state_to_dict(client.state)
    assert payload["position"] == {"x": 100.0, "y": 50.0, "z": 10.0}
    assert payload["z_offset"] == 0.05


# --- QIDI Q2 (issue #35) ---------------------------------------------------

QIDI_Q2_OBJECTS = [
    "webhooks",
    "configfile",
    "print_stats",
    "virtual_sdcard",
    "display_status",
    "extruder",
    "heater_bed",
    "heater_generic chamber",
    "temperature_sensor Chamber_Thermal_Protection_Sensor",
    "fan_generic chamber_circulation_fan",
    "controller_fan chamber_fan",
    "heater_fan hotend_fan",
    "fan_generic cooling_fan",
    "controller_fan board_fan",
    "fan_generic auxiliary_cooling_fan",
    "output_pin polar_cooler",
    "output_pin beeper",
    "output_pin caselight",
    "gcode_macro M141",
    "gcode_macro M106",
]


def _qidi_q2_status():
    return {
        "webhooks": {"state": "ready"},
        "print_stats": {"state": "standby", "filename": ""},
        "virtual_sdcard": {"progress": 0.0},
        "display_status": {"progress": 0.0},
        "extruder": {"temperature": 25.0, "target": 0.0},
        "heater_bed": {"temperature": 24.0, "target": 0.0},
        "heater_generic chamber": {"temperature": 31.4, "target": 45.0, "power": 0.6},
        "temperature_sensor Chamber_Thermal_Protection_Sensor": {"temperature": 33.0},
        "fan_generic cooling_fan": {"speed": 0.5, "rpm": 3000},
        "fan_generic auxiliary_cooling_fan": {"speed": 0.0, "rpm": 0},
        "fan_generic chamber_circulation_fan": {"speed": 1.0, "rpm": 2000},
        "heater_fan hotend_fan": {"speed": 1.0, "rpm": 5000},
        "output_pin caselight": {"value": 1.0},
        "configfile": {"settings": {"heater_generic chamber": {"max_temp": 70.0, "min_temp": -100.0}}},
    }


def _qidi_q2_client(monkeypatch, sent: list[str] | None = None):
    client = MoonrakerPrinterClient("http://qidi-q2.local:7125", printer_model="Generic Klipper Printer")
    status = _qidi_q2_status()
    monkeypatch.setattr(client, "_available_objects", lambda: list(QIDI_Q2_OBJECTS))
    monkeypatch.setattr(
        client, "_query_objects", lambda object_names: {name: status[name] for name in object_names if name in status}
    )
    if sent is not None:
        monkeypatch.setattr(client, "send_gcode", lambda script: sent.append(script) or True)
    return client, status


def test_moonraker_qidi_q2_maps_fan_generic_fans_to_roles(monkeypatch):
    client, _ = _qidi_q2_client(monkeypatch)

    assert client.request_status_update() is True

    assert client.state.cooling_fan_speed == 50
    assert client.state.big_fan1_speed == 0
    assert client.state.big_fan2_speed == 100
    assert client.state.heatbreak_fan_speed == 100


def test_moonraker_qidi_q2_reports_chamber_heater_and_light(monkeypatch):
    client, status = _qidi_q2_client(monkeypatch)

    client.request_status_update()

    temps = client.state.temperatures
    assert temps["chamber"] == 31.4
    assert temps["chamber_target"] == 45.0
    assert temps["chamber_heating"] is True
    assert client.state.chamber_temp_supported is True
    assert client.state.chamber_heater_supported is True
    assert client.state.chamber_temp_max == 70.0
    assert client.state.chamber_light_supported is True
    assert client.state.chamber_light is True

    # State changed on the printer screen / another client is picked up on the next poll.
    status["output_pin caselight"] = {"value": 0.0}
    status["heater_generic chamber"] = {"temperature": 30.0, "target": 0.0}
    client.request_status_update()
    assert client.state.chamber_light is False
    assert client.state.temperatures["chamber_target"] == 0.0
    assert client.state.temperatures["chamber_heating"] is False


def test_moonraker_qidi_q2_controls_part_and_aux_fans(monkeypatch):
    sent: list[str] = []
    client, _ = _qidi_q2_client(monkeypatch, sent)

    assert client.set_fan_speed("part", 75) is True
    assert client.set_fan_speed("aux", 40) is True
    assert client.set_fan_speed("chamber", 100) is True
    assert sent == [
        "SET_FAN_SPEED FAN=cooling_fan SPEED=0.75",
        "SET_FAN_SPEED FAN=auxiliary_cooling_fan SPEED=0.40",
        "SET_FAN_SPEED FAN=chamber_circulation_fan SPEED=1.00",
    ]


def test_moonraker_qidi_q2_sets_chamber_light_with_set_pin(monkeypatch):
    sent: list[str] = []
    client, _ = _qidi_q2_client(monkeypatch, sent)

    assert client.set_chamber_light(False) is True
    assert client.state.chamber_light is False
    assert client.set_chamber_light(True) is True
    assert sent == ["SET_PIN PIN=caselight VALUE=0", "SET_PIN PIN=caselight VALUE=1"]


def test_moonraker_qidi_q2_sets_chamber_temperature_via_m141_and_clamps(monkeypatch):
    sent: list[str] = []
    client, _ = _qidi_q2_client(monkeypatch, sent)

    assert client.set_chamber_temperature(50) is True
    assert client.set_chamber_temperature(0) is True
    assert client.set_chamber_temperature(90) is True
    assert sent == ["M141 S50", "M141 S0", "M141 S70"]


def test_moonraker_chamber_temperature_falls_back_to_set_heater_temperature(monkeypatch):
    sent: list[str] = []
    client, _ = _qidi_q2_client(monkeypatch, sent)
    monkeypatch.setattr(
        client, "_available_objects", lambda: [name for name in QIDI_Q2_OBJECTS if name != "gcode_macro M141"]
    )

    assert client.set_chamber_temperature(40) is True
    assert sent == ["SET_HEATER_TEMPERATURE HEATER=chamber TARGET=40"]


def test_moonraker_without_chamber_objects_reports_no_capabilities(monkeypatch):
    client = MoonrakerPrinterClient("http://moonraker.local:7125", printer_model="Generic Klipper Printer")
    status = {
        "print_stats": {"state": "standby"},
        "extruder": {"temperature": 25.0, "target": 0.0},
        "heater_bed": {"temperature": 24.0, "target": 0.0},
        "fan": {"speed": 0.2},
    }
    monkeypatch.setattr(client, "_available_objects", lambda: ["print_stats", "extruder", "heater_bed", "fan"])
    monkeypatch.setattr(
        client, "_query_objects", lambda object_names: {name: status[name] for name in object_names if name in status}
    )

    client.request_status_update()

    assert "chamber" not in client.state.temperatures
    assert client.state.chamber_temp_supported is False
    assert client.state.chamber_heater_supported is False
    assert client.state.chamber_light_supported is False
    assert client.state.cooling_fan_speed == 20
    assert client.set_chamber_light(True) is False


def _lifecycle_client(monkeypatch, history_jobs):
    """Moonraker client fed a scripted sequence of print_stats states."""
    client = MoonrakerPrinterClient("http://qidi-max4.local:7125", printer_model="Qidi Max 4")
    completions: list[dict] = []
    client.on_print_complete = completions.append
    samples: list[dict] = []

    def query(object_names):
        return samples[0]

    def fake_get(path, **kwargs):
        if path.startswith("server/history/list"):
            if history_jobs is None:
                raise httpx.ConnectError("history component disabled")
            return {"count": len(history_jobs), "jobs": history_jobs}
        raise AssertionError(f"unexpected GET {path}")

    monkeypatch.setattr(client, "_query_objects", query)
    monkeypatch.setattr(client, "_get", fake_get)
    monkeypatch.setattr(client, "_available_objects", lambda: [])
    monkeypatch.setattr(client, "refresh_current_file_metadata", lambda: {})

    def feed(state, progress, filename="benchy.gcode"):
        samples[:] = [
            {
                "print_stats": {"state": state, "filename": filename if state != "standby" else ""},
                "virtual_sdcard": {"progress": progress},
                "display_status": {"progress": progress},
                "extruder": {},
                "heater_bed": {},
            }
        ]
        assert client.request_status_update() is True

    return client, completions, feed


def test_moonraker_printing_to_standby_uses_history_completed_status(monkeypatch):
    # Qidi end G-code resets the SD file: printing -> standby with progress 0.
    _, completions, feed = _lifecycle_client(monkeypatch, [{"filename": "benchy.gcode", "status": "completed"}])
    feed("standby", 0.0)
    feed("printing", 0.5)
    feed("standby", 0.0)

    assert [c["status"] for c in completions] == ["completed"]


def test_moonraker_printing_to_standby_uses_history_cancelled_status(monkeypatch):
    _, completions, feed = _lifecycle_client(monkeypatch, [{"filename": "benchy.gcode", "status": "cancelled"}])
    feed("standby", 0.0)
    feed("printing", 0.999)
    feed("standby", 0.0)

    assert [c["status"] for c in completions] == ["stopped"]


@pytest.mark.parametrize(
    ("last_progress", "expected"),
    [(0.995, "completed"), (0.42, "stopped")],
)
def test_moonraker_printing_to_standby_falls_back_to_last_running_progress(monkeypatch, last_progress, expected):
    _, completions, feed = _lifecycle_client(monkeypatch, None)
    feed("standby", 0.0)
    feed("printing", 0.2)
    feed("printing", last_progress)
    feed("standby", 0.0)

    assert [c["status"] for c in completions] == [expected]


def test_moonraker_history_for_other_file_is_ignored(monkeypatch):
    _, completions, feed = _lifecycle_client(monkeypatch, [{"filename": "other.gcode", "status": "cancelled"}])
    feed("standby", 0.0)
    feed("printing", 1.0)
    feed("standby", 0.0)

    assert [c["status"] for c in completions] == ["completed"]


def test_moonraker_refresh_background_caches_caches_first_enabled_webcam(monkeypatch):
    client = MoonrakerPrinterClient("http://qidi-max4.local:7125", printer_model="Qidi Max 4")
    client.state.connected = True
    calls = []

    def fake_get(path, **kwargs):
        calls.append(path)
        return {
            "webcams": [
                {"name": "off", "enabled": False, "stream_url": "/webcam2/?action=stream"},
                {
                    "name": "chamber",
                    "enabled": True,
                    "stream_url": "/webcam/?action=stream",
                    "snapshot_url": "/webcam/?action=snapshot",
                },
            ]
        }

    monkeypatch.setattr(client, "_get", fake_get)

    client.refresh_background_caches()
    client.refresh_background_caches()  # within TTL: no second request

    assert calls == ["server/webcams/list"]
    assert client.primary_webcam["name"] == "chamber"
    assert client.primary_webcam["stream_url"] == "http://qidi-max4.local/webcam/?action=stream"
    assert client.primary_webcam["snapshot_url"] == "http://qidi-max4.local/webcam/?action=snapshot"


def test_moonraker_refresh_background_caches_skips_when_offline_and_survives_errors(monkeypatch):
    client = MoonrakerPrinterClient("http://qidi-max4.local:7125")

    def failing_get(path, **kwargs):
        raise httpx.ConnectError("no webcams component")

    monkeypatch.setattr(client, "_get", failing_get)
    client.refresh_background_caches()  # not connected yet: no request, no error
    client.state.connected = True
    client.refresh_background_caches()

    assert client.primary_webcam is None


def _k2() -> MoonrakerPrinterClient:
    return MoonrakerPrinterClient("http://k2-plus.local:7125", printer_model="Creality K2 Plus")


def test_moonraker_cfs_load_prepends_home_when_axes_not_homed(monkeypatch):
    client = _k2()
    sent: list[str] = []
    monkeypatch.setattr(client, "send_gcode", lambda script: sent.append(script) or True)
    monkeypatch.setattr(client, "_query_objects", lambda names: {"toolhead": {"homed_axes": "x"}})

    assert client.ams_load_filament(6) is True
    assert sent == ["G28\nM8200 P\nM8200 L I6\nM8200 O"]


def test_moonraker_cfs_load_skips_home_when_fully_homed(monkeypatch):
    client = _k2()
    sent: list[str] = []
    monkeypatch.setattr(client, "send_gcode", lambda script: sent.append(script) or True)
    monkeypatch.setattr(client, "_query_objects", lambda names: {"toolhead": {"homed_axes": "xyz"}})

    assert client.ams_load_filament(6) is True
    assert sent == ["M8200 P\nM8200 L I6\nM8200 O"]


def test_moonraker_cfs_load_does_not_home_when_state_unreadable(monkeypatch):
    client = _k2()
    sent: list[str] = []
    monkeypatch.setattr(client, "send_gcode", lambda script: sent.append(script) or True)

    def boom(names):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(client, "_query_objects", boom)

    assert client.ams_load_filament(6) is True
    assert sent == ["M8200 P\nM8200 L I6\nM8200 O"]


def test_moonraker_cfs_verify_polls_until_slot_becomes_active(monkeypatch):
    client = _k2()
    client.state.tray_now = 0
    polls = {"n": 0}

    def refresh() -> bool:
        polls["n"] += 1
        if polls["n"] == 3:
            client.state.tray_now = 6
        return True

    monkeypatch.setattr(client, "request_status_update", refresh)
    monkeypatch.setattr(MoonrakerPrinterClient, "_CFS_VERIFY_INTERVAL_S", 0.0)

    assert client._refresh_and_verify_cfs_slot(6) is True
    assert polls["n"] == 3


def test_moonraker_cfs_verify_gives_up_after_timeout(monkeypatch):
    client = _k2()
    client.state.tray_now = 0
    monkeypatch.setattr(client, "request_status_update", lambda: True)
    monkeypatch.setattr(MoonrakerPrinterClient, "_CFS_VERIFY_TIMEOUT_S", 0.0)

    assert client._refresh_and_verify_cfs_slot(6) is False
