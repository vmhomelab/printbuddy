"""An H3C / P3C is sliced for its hotend rack (#99).

The H3C is one extruder with nine hotends, and TPU 2.85 mm prints only on its
TPU285 hotend. Sliced without the rack, the CLI cut the file for one Standard
hotend, put the TPU on it, and the printer refused it (HMS 0500-80D0). The
rack is read from the printer and sent to the Bambu Studio sidecar, which then
puts each filament on a hotend of the type it needs.
"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from backend.app.api.routes.library import _run_slicer_with_fallback
from backend.app.models.printer import Printer
from backend.app.schemas.slicer import PresetRef, SliceRequest
from backend.app.services import hotend_rack as hr
from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.app.services.hotend_rack import HotendRack, auto_hotend_rack, hotend_rack, rack_model
from backend.app.services.slicer_api import SlicerApiService, SliceResult

pytestmark = pytest.mark.unit


def _hotend(nozzle_id: int, code: str = "HS01", diameter: str = "0.4", addr_id: int | None = None) -> dict:
    """One ``nozzle_rack`` entry as bambu_mqtt stores it."""
    return {"id": nozzle_id, "type": code, "diameter": diameter, "addr_id": addr_id}


def _rack() -> list[dict]:
    """Standard 0.4 at 0-6, the TPU285 hotend on the toolhead (id 0, home 7), a 0.2 at 8."""
    rack = [_hotend(16 + p, addr_id=p) for p in range(7)]
    rack.append(_hotend(0, "HT01", "0.4", addr_id=7))
    rack.append(_hotend(24, "HS01", "0.2", addr_id=8))
    return rack


TYPES = ("Standard",) * 7 + ("TPU285", "Standard")
DIAMETERS = ("0.4",) * 8 + ("0.2",)
H3C_PROFILE = json.dumps({"name": "Bambu Lab H3C 0.4 nozzle", "extruder_max_nozzle_count": ["9"]})
H3C_STUB = json.dumps({"inherits": "Bambu Lab H3C 0.4 nozzle"})


class TestRackModel:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("H3C", "H3C"),
            ("N10", "H3C"),
            ("Bambu Lab H3C", "H3C"),
            (" h3c ", "H3C"),
            ("P3C", "P3C"),
            ("N11", "P3C"),
            ("Bambu Lab P3C", "P3C"),
            ("H2C", None),
            ("H2D", None),
            ("X1C", None),
            ("", None),
            (None, None),
        ],
    )
    def test_every_spelling_resolves_or_is_no_rack_printer(self, raw, expected):
        assert rack_model(raw) == expected


class TestHotendRack:
    def test_the_rack_in_rack_order(self):
        assert hotend_rack(SimpleNamespace(nozzle_rack=_rack()), 9) == HotendRack(TYPES, DIAMETERS)

    def test_without_a_size_every_position_the_printer_lists(self):
        assert hotend_rack(SimpleNamespace(nozzle_rack=_rack())) == HotendRack(TYPES, DIAMETERS)

    @pytest.mark.parametrize(
        ("code", "volume_type"),
        [
            ("HS01", "Standard"),
            ("HH01", "High Flow"),
            ("HE01", "High Flow"),
            ("HU01", "TPU High Flow"),
            ("HT01", "TPU285"),
            ("HB01", "E3D High Flow"),
        ],
    )
    def test_the_type_is_the_codes_second_letter(self, code, volume_type):
        rack = [_hotend(16, code), _hotend(17)]
        assert hotend_rack(SimpleNamespace(nozzle_rack=rack), 2).volume_types[0] == volume_type

    def test_a_missing_position_describes_nothing(self):
        rack = [e for e in _rack() if e.get("addr_id") != 4]
        assert hotend_rack(SimpleNamespace(nozzle_rack=rack), 9) is None

    @pytest.mark.parametrize(
        "bad", [{"type": "HX01"}, {"type": ""}, {"diameter": ""}, {"diameter": "0"}, {"diameter": "x"}]
    )
    def test_a_hotend_that_cannot_be_read_describes_nothing(self, bad):
        rack = _rack()
        rack[3] = {**rack[3], **bad}
        assert hotend_rack(SimpleNamespace(nozzle_rack=rack), 9) is None

    def test_a_mounted_hotend_without_a_home_position_is_not_guessed(self):
        rack = [e for e in _rack() if e["id"] != 0] + [_hotend(0, "HT01", addr_id=None)]
        assert hotend_rack(SimpleNamespace(nozzle_rack=rack), 9) is None

    def test_a_boolean_addr_id_is_not_a_position(self):
        rack = [_hotend(16), _hotend(0, "HT01", addr_id=True)]
        assert hotend_rack(SimpleNamespace(nozzle_rack=rack), 2) is None

    def test_one_hotend_is_no_rack(self):
        assert hotend_rack(SimpleNamespace(nozzle_rack=[_hotend(16)])) is None
        assert hotend_rack(SimpleNamespace(nozzle_rack=[])) is None
        assert hotend_rack(SimpleNamespace()) is None


class TestAutoHotendRack:
    @pytest.fixture
    def printers(self, monkeypatch):
        rows: list[Printer] = []
        statuses: dict[int, object] = {}
        monkeypatch.setattr(hr.printer_manager, "get_status", lambda pid: statuses.get(pid))
        db = MagicMock()

        async def execute(query):
            assert "ORDER BY printers.name" in str(query)
            return MagicMock(scalars=lambda: MagicMock(all=lambda: sorted(rows, key=lambda p: p.name)))

        db.execute = execute

        def add(pid, name, rack, *, connected=True, model="H3C"):
            rows.append(Printer(id=pid, name=name, model=model, nozzle_count=1, is_active=True))
            statuses[pid] = SimpleNamespace(connected=connected, nozzle_rack=rack)

        return SimpleNamespace(db=db, add=add)

    async def test_the_first_printer_by_name_that_reports_its_rack(self, printers):
        printers.add(1, "Workshop", _rack())
        printers.add(2, "Attic", _rack()[:4])  # incomplete -> skipped
        printers.add(3, "Basement", [_hotend(16 + p, "HH01") for p in range(9)], connected=False)
        rack = await auto_hotend_rack(printers.db, target_model="H3C", printer_json=H3C_PROFILE, allows=lambda _p: True)
        assert rack == HotendRack(TYPES, DIAMETERS)

    async def test_only_printers_the_caller_may_use(self, printers):
        printers.add(1, "Workshop", _rack())
        assert (
            await auto_hotend_rack(printers.db, target_model="H3C", printer_json=H3C_PROFILE, allows=lambda p: p == 2)
            is None
        )

    @pytest.mark.parametrize("model", ["H3C", "N10", "Bambu Lab H3C"])
    async def test_a_stock_stub_takes_the_size_from_the_printer(self, printers, model):
        printers.add(1, "Workshop", _rack())
        rack = await auto_hotend_rack(printers.db, target_model=model, printer_json=H3C_STUB, allows=lambda _p: True)
        assert rack == HotendRack(TYPES, DIAMETERS)

    async def test_the_p3c_is_read_the_same_way(self, printers):
        printers.add(1, "Shop", [_hotend(16 + p, addr_id=p) for p in range(7)], model="P3C")
        rack = await auto_hotend_rack(printers.db, target_model="P3C", printer_json="{}", allows=lambda _p: True)
        assert rack is not None and len(rack.volume_types) == 7

    @pytest.mark.parametrize("model", ["H2C", "H2D", "X1C", None])
    async def test_printers_without_a_hotend_rack_are_left_alone(self, printers, model):
        printers.add(1, "Workshop", _rack(), model=model or "X1C")
        assert (
            await auto_hotend_rack(printers.db, target_model=model, printer_json=H3C_PROFILE, allows=lambda _p: True)
            is None
        )

    async def test_a_failing_lookup_slices_as_before(self):
        db = MagicMock(execute=AsyncMock(side_effect=RuntimeError("db gone")))
        assert await auto_hotend_rack(db, target_model="H3C", printer_json=H3C_PROFILE, allows=lambda _p: True) is None


class TestAddrIdFromMqtt:
    def test_the_home_position_is_kept_on_the_rack_entries(self):
        client = BambuMQTTClient(
            ip_address="192.168.1.100", serial_number="TEST-H3C", access_code="12345678", model="H3C"
        )
        info = [
            {"id": 0, "type": "HT01", "diameter": "0.4", "addr_id": 1},
            {"id": 16, "type": "HS01", "diameter": "0.4", "addr_id": 0},
        ]
        client._update_state({"device": {"nozzle": {"info": info}}})
        assert [(e["id"], e["addr_id"]) for e in client.state.nozzle_rack] == [(0, 1), (16, 0)]
        # ...and that is enough to read the mounted hotend back into its slot.
        assert hotend_rack(client.state, 2) == HotendRack(("Standard", "TPU285"), ("0.4", "0.4"))


class TestSidecarPayload:
    async def _body(self, **kwargs) -> bytes:
        captured: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["body"] = request.content
            return httpx.Response(
                status_code=200,
                content=b"3MF",
                headers={"x-print-time-seconds": "0", "x-filament-used-g": "0", "x-filament-used-mm": "0"},
            )

        client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=10.0)
        service = SlicerApiService("http://sidecar:3000", client=client)
        await service.slice_with_profiles(
            model_bytes=b"x",
            model_filename="Cube.stl",
            printer_profile_json="{}",
            process_profile_json="{}",
            filament_profile_jsons=["{}"],
            **kwargs,
        )
        return captured["body"]

    async def test_the_rack_is_sent_as_the_sidecars_fields(self):
        body = await self._body(hotend_rack=HotendRack(TYPES, DIAMETERS))
        assert b'name="extruderNozzleCount"\r\n\r\n9\r\n' in body
        assert (
            b'name="extruderNozzleVolumeType"\r\n\r\n'
            b"Standard,Standard,Standard,Standard,Standard,Standard,Standard,TPU285,Standard\r\n"
        ) in body
        assert b'name="extruderNozzleDiameter"\r\n\r\n0.4,0.4,0.4,0.4,0.4,0.4,0.4,0.4,0.2\r\n' in body

    async def test_no_rack_sends_no_field(self):
        assert b"extruderNozzle" not in await self._body()


class TestSliceRouteWiring:
    RACK = HotendRack(TYPES, DIAMETERS)

    def _request(self) -> SliceRequest:
        return SliceRequest(
            printer_preset=PresetRef(source="local", id="printer"),
            process_preset=PresetRef(source="local", id="process"),
            filament_presets=[PresetRef(source="local", id="tpu")],
            export_3mf=True,
        )

    async def _run(self, *, rack=RACK, slicer="bambu_studio", target_model="H3C", filename="cube.stl"):
        auto_rack = AsyncMock(return_value=rack)
        service = MagicMock()
        service.close = AsyncMock()
        service.slice_with_profiles = AsyncMock(
            return_value=SliceResult(content=b"3MF", print_time_seconds=1, filament_used_g=1.0, filament_used_mm=1.0)
        )
        service.slice_without_profiles = AsyncMock()

        async def _setting(_db, key):
            return {
                "preferred_slicer": slicer,
                "bambu_studio_api_url": "http://sidecar:3001",
                "orcaslicer_api_url": "http://sidecar:3000",
            }.get(key)

        from backend.app.services import slicer_api as slicer_api_module

        printer_json = json.dumps(
            {"name": "x", "from": "system", "type": "machine", "extruder_max_nozzle_count": ["9"]}
        )
        with (
            patch("backend.app.services.hotend_rack.auto_hotend_rack", new=auto_rack),
            patch(
                "backend.app.api.routes.library._resolve_target_printer_model", new=AsyncMock(return_value=target_model)
            ),
            patch("backend.app.api.routes.settings.get_setting", new=AsyncMock(side_effect=_setting)),
            patch("backend.app.services.preset_resolver.resolve_preset_ref", new=AsyncMock(return_value=printer_json)),
            patch.object(slicer_api_module, "SlicerApiService", return_value=service),
            patch.object(slicer_api_module, "get_stall_timeout_seconds", new=AsyncMock(return_value=60.0)),
        ):
            try:
                await _run_slicer_with_fallback(
                    SimpleNamespace(get=AsyncMock(return_value=None)),
                    model_bytes=b"solid cube\nendsolid cube\n",
                    model_filename=filename,
                    request=self._request(),
                    current_user_id=None,
                )
            except Exception:
                # The output checks after the slice are not what this pins;
                # what the sidecar was asked to slice is.
                pass
        return service.slice_with_profiles, auto_rack

    async def test_the_printers_rack_is_sent_for_an_stl_too(self):
        slice_call, auto_rack = await self._run()
        assert slice_call.await_args.kwargs["hotend_rack"] == self.RACK
        assert auto_rack.await_args.kwargs["target_model"] == "H3C"

    async def test_without_a_rack_nothing_is_sent(self):
        slice_call, _ = await self._run(rack=None)
        assert slice_call.await_args.kwargs["hotend_rack"] is None

    async def test_orcaslicer_gets_no_rack(self):
        slice_call, auto_rack = await self._run(slicer="orcaslicer")
        assert "hotend_rack" not in slice_call.await_args.kwargs or slice_call.await_args.kwargs["hotend_rack"] is None
        auto_rack.assert_not_awaited()
