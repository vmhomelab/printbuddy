"""Integration tests for printer-bound Home Assistant select entity routes."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select as sa_select

from backend.app.models.printer import Printer
from backend.app.models.printer_ha_select import PrinterHASelect
from backend.app.services.ha_select_manager import SelectReading, ha_select_manager
from backend.app.services.homeassistant import homeassistant_service

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

LENS = {
    "name": "Live View Camera",
    "entity_id": "select.office_h3c_live_view_camera",
    "show_on_printer_card": True,
    "show_in_camera_view": True,
}
MODE = {
    "name": "Exhaust Mode",
    "entity_id": "input_select.exhaust_mode",
    "show_on_printer_card": True,
    "show_in_camera_view": False,
}


@pytest.fixture(autouse=True)
def _no_live_ha():
    with patch.object(ha_select_manager, "refresh_one", AsyncMock(return_value=SelectReading(state=None))):
        yield


@pytest.fixture(autouse=True)
def _clean_cache():
    yield
    ha_select_manager._readings.clear()
    ha_select_manager._versions.clear()


class TestCrudAndValidation:
    async def test_create_list_patch_delete_and_null_handling(self, async_client: AsyncClient, printer_factory):
        printer = await printer_factory()

        created = await async_client.post("/api/v1/ha-selects/", json={**LENS, "printer_id": printer.id})
        assert created.status_code == 200, created.text
        body = created.json()
        assert body["entity_id"] == LENS["entity_id"]
        assert body["show_on_printer_card"] is True
        assert body["show_in_camera_view"] is True
        select_id = body["id"]

        listed = await async_client.get("/api/v1/ha-selects/", params={"printer_id": printer.id})
        assert listed.status_code == 200
        assert [row["id"] for row in listed.json()] == [select_id]

        # Explicit nulls for required columns are ignored (IgnoresNullForRequiredColumns).
        with patch.object(ha_select_manager, "refresh_one", AsyncMock()) as refresh_mock:
            patched = await async_client.patch(
                f"/api/v1/ha-selects/{select_id}",
                json={"name": "  Camera Lens  ", "show_in_camera_view": None, "show_on_printer_card": False},
            )
            assert patched.status_code == 200, patched.text
            assert patched.json()["name"] == "Camera Lens"
            assert patched.json()["show_in_camera_view"] is True
            assert patched.json()["show_on_printer_card"] is False
            # Entity did not change, so no extra HA refresh is triggered.
            refresh_mock.assert_not_awaited()

        # Repointing entity_id clears old cached/persisted state and refreshes.
        ha_select_manager._readings[select_id] = SelectReading(state="main", options=["main"], reachable=True)
        with patch.object(ha_select_manager, "refresh_one", AsyncMock()) as refresh_mock:
            repointed = await async_client.patch(
                f"/api/v1/ha-selects/{select_id}",
                json={"entity_id": "input_select.alt_lens"},
            )
            assert repointed.status_code == 200, repointed.text
            assert repointed.json()["last_state"] is None
            assert repointed.json()["last_options"] is None
            assert ha_select_manager.get_reading(select_id) is None
            refresh_mock.assert_awaited_once()

        deleted = await async_client.delete(f"/api/v1/ha-selects/{select_id}")
        assert deleted.status_code == 200
        assert (await async_client.get(f"/api/v1/ha-selects/{select_id}")).status_code == 404

    @pytest.mark.parametrize(
        "bad_payload",
        [
            {"name": "Plug", "entity_id": "switch.power"},
            {"name": "Sensor", "entity_id": "sensor.temp"},
            {"name": "Upper", "entity_id": "select.BadCase"},
            {"name": "TooLong", "entity_id": "select." + "a" * 250},
            {"name": "   ", "entity_id": "select.ok"},
        ],
    )
    async def test_rejects_invalid_payloads(self, async_client: AsyncClient, printer_factory, bad_payload):
        printer = await printer_factory()
        resp = await async_client.post("/api/v1/ha-selects/", json={**bad_payload, "printer_id": printer.id})
        assert resp.status_code == 422

    async def test_duplicate_rejected_per_printer_allowed_across_printers(
        self, async_client: AsyncClient, printer_factory
    ):
        p1, p2 = await printer_factory(name="P1"), await printer_factory(name="P2")

        first = await async_client.post("/api/v1/ha-selects/", json={**LENS, "printer_id": p1.id})
        assert first.status_code == 200
        dup = await async_client.post("/api/v1/ha-selects/", json={**LENS, "printer_id": p1.id})
        assert dup.status_code == 400
        other = await async_client.post("/api/v1/ha-selects/", json={**LENS, "printer_id": p2.id})
        assert other.status_code == 200

        # Repointing a second binding on p1 onto an existing entity is also rejected.
        second = await async_client.post("/api/v1/ha-selects/", json={**MODE, "printer_id": p1.id})
        assert second.status_code == 200
        clash = await async_client.patch(
            f"/api/v1/ha-selects/{second.json()['id']}",
            json={"entity_id": LENS["entity_id"]},
        )
        assert clash.status_code == 400

    async def test_missing_printer_returns_404(self, async_client: AsyncClient):
        resp = await async_client.post("/api/v1/ha-selects/", json={**LENS, "printer_id": 999999})
        assert resp.status_code == 404


class TestEntityPicker:
    async def test_entities_requires_ha_configuration(self, async_client: AsyncClient):
        with patch(
            "backend.app.api.routes.settings.get_homeassistant_settings",
            AsyncMock(return_value={"ha_url": "", "ha_token": ""}),
        ):
            resp = await async_client.get("/api/v1/ha-selects/entities")
        assert resp.status_code == 400
        assert "Home Assistant not configured" in resp.json()["detail"]

    async def test_entities_returns_selects_when_configured(self, async_client: AsyncClient):
        sample = [
            {
                "entity_id": "select.office_h3c_live_view_camera",
                "friendly_name": "H3C Live View",
                "state": "main",
                "domain": "select",
                "options": ["main", "birdseye"],
            }
        ]
        with (
            patch(
                "backend.app.api.routes.settings.get_homeassistant_settings",
                AsyncMock(return_value={"ha_url": "http://ha.local:8123", "ha_token": "tok"}),
            ),
            patch.object(homeassistant_service, "list_select_entities", AsyncMock(return_value=sample)),
        ):
            resp = await async_client.get("/api/v1/ha-selects/entities", params={"search": "h3c"})
        assert resp.status_code == 200
        assert resp.json() == sample


class TestStatesBulkAndChoose:
    async def test_surface_filtering_cold_fallback_and_bulk_parity(
        self, async_client: AsyncClient, printer_factory, db_session
    ):
        printer = await printer_factory()
        r1 = await async_client.post("/api/v1/ha-selects/", json={**LENS, "printer_id": printer.id})
        r2 = await async_client.post("/api/v1/ha-selects/", json={**MODE, "printer_id": printer.id})
        id1, id2 = r1.json()["id"], r2.json()["id"]

        # Seed persisted fallback for cold-cache item id1.
        row1 = await db_session.get(PrinterHASelect, id1)
        row1.last_state = "main"
        row1.last_options = ["main", "birdseye"]
        await db_session.commit()

        # Warm cache for id2.
        ha_select_manager._readings[id2] = SelectReading(state="Auto", options=["Off", "Auto"], reachable=True)

        card = (await async_client.get(f"/api/v1/ha-selects/by-printer/{printer.id}/states?surface=card")).json()
        assert [c["id"] for c in card] == [id1, id2]
        assert (
            card[0]["reachable"] is False and card[0]["state"] == "main" and card[0]["options"] == ["main", "birdseye"]
        )
        assert card[1]["reachable"] is True and card[1]["state"] == "Auto"

        camera = (await async_client.get(f"/api/v1/ha-selects/by-printer/{printer.id}/states?surface=camera")).json()
        assert [c["id"] for c in camera] == [id1]

        bulk_card = (await async_client.get(f"/api/v1/bulk/ha-select-states?ids={printer.id}&surface=card")).json()
        assert bulk_card == {str(printer.id): card}

        bulk_cam = (await async_client.get(f"/api/v1/bulk/ha-select-states?ids={printer.id}&surface=camera")).json()
        assert bulk_cam == {str(printer.id): camera}

    async def test_choose_option_lifecycle_and_validation(self, async_client: AsyncClient, printer_factory, db_session):
        printer = await printer_factory()
        select_id = (await async_client.post("/api/v1/ha-selects/", json={**LENS, "printer_id": printer.id})).json()[
            "id"
        ]

        # 400 when HA unconfigured.
        with patch.object(ha_select_manager, "configure", AsyncMock(return_value=False)):
            resp = await async_client.post(f"/api/v1/ha-selects/{select_id}/select", json={"option": "birdseye"})
            assert resp.status_code == 400

        # Warm cache with options; valid option updates cache & DB immediately.
        ha_select_manager._readings[select_id] = SelectReading(
            state="main", options=["main", "Birdseye"], reachable=True
        )
        with (
            patch.object(ha_select_manager, "configure", AsyncMock(return_value=True)),
            patch.object(homeassistant_service, "select_option", AsyncMock(return_value=True)) as svc_mock,
        ):
            ok = await async_client.post(f"/api/v1/ha-selects/{select_id}/select", json={"option": "Birdseye"})
            assert ok.status_code == 200, ok.text
            assert ok.json()["state"] == "Birdseye"
            assert ok.json()["reachable"] is True
            svc_mock.assert_awaited_once_with(LENS["entity_id"], "Birdseye")

        assert ha_select_manager.get_reading(select_id) == SelectReading(
            state="Birdseye", options=["main", "Birdseye"], reachable=True
        )
        db_session.expire_all()
        row = await db_session.get(PrinterHASelect, select_id)
        assert row.last_state == "Birdseye"
        assert row.last_options == ["main", "Birdseye"]

        # Wrong casing triggers one refresh, still absent -> 422.
        refreshed = SelectReading(state="Birdseye", options=["main", "Birdseye"], reachable=True)
        with (
            patch.object(ha_select_manager, "configure", AsyncMock(return_value=True)),
            patch.object(ha_select_manager, "refresh_one", AsyncMock(return_value=refreshed)) as refresh_mock,
            patch.object(homeassistant_service, "select_option", AsyncMock(return_value=True)) as svc_mock,
        ):
            bad_case = await async_client.post(f"/api/v1/ha-selects/{select_id}/select", json={"option": "birdseye"})
            assert bad_case.status_code == 422
            refresh_mock.assert_awaited_once()
            svc_mock.assert_not_awaited()

        # Dynamic new option appears on refresh -> 200.
        dynamic = SelectReading(state="Birdseye", options=["main", "Birdseye", "macro"], reachable=True)
        with (
            patch.object(ha_select_manager, "configure", AsyncMock(return_value=True)),
            patch.object(ha_select_manager, "refresh_one", AsyncMock(return_value=dynamic)),
            patch.object(homeassistant_service, "select_option", AsyncMock(return_value=True)),
        ):
            dyn_ok = await async_client.post(f"/api/v1/ha-selects/{select_id}/select", json={"option": "macro"})
            assert dyn_ok.status_code == 200
            assert dyn_ok.json()["state"] == "macro"

        # Unreachable on refresh -> 503.
        with (
            patch.object(ha_select_manager, "configure", AsyncMock(return_value=True)),
            patch.object(
                ha_select_manager, "refresh_one", AsyncMock(return_value=SelectReading(state=None, reachable=False))
            ),
        ):
            down = await async_client.post(f"/api/v1/ha-selects/{select_id}/select", json={"option": "new_opt"})
            assert down.status_code == 503

        # select_option failure -> 503 and cache stays at previous value.
        with (
            patch.object(ha_select_manager, "configure", AsyncMock(return_value=True)),
            patch.object(homeassistant_service, "select_option", AsyncMock(return_value=False)),
        ):
            failed = await async_client.post(f"/api/v1/ha-selects/{select_id}/select", json={"option": "main"})
            assert failed.status_code == 503
        assert ha_select_manager.get_reading(select_id).state == "macro"

    async def test_deleting_printer_cascades_selects(self, async_client: AsyncClient, printer_factory, db_session):
        printer = await printer_factory()
        await async_client.post("/api/v1/ha-selects/", json={**LENS, "printer_id": printer.id})

        db_printer = await db_session.get(Printer, printer.id)
        await db_session.delete(db_printer)
        await db_session.commit()

        remaining = (await db_session.execute(sa_select(PrinterHASelect))).scalars().all()
        assert remaining == []

    async def test_create_and_patch_survive_refresh_persistence_failure(
        self, async_client: AsyncClient, printer_factory
    ):
        printer = await printer_factory()

        async def broken_refresh(db, item):
            item.last_state = "uncommitted"
            await db.rollback()
            db.expire(item)
            raise RuntimeError("transient db error")

        with patch.object(ha_select_manager, "refresh_one", side_effect=broken_refresh):
            created = await async_client.post("/api/v1/ha-selects/", json={**LENS, "printer_id": printer.id})
            assert created.status_code == 200
            body = created.json()
            assert body["entity_id"] == LENS["entity_id"]
            assert body["last_state"] is None

            patched = await async_client.patch(
                f"/api/v1/ha-selects/{body['id']}",
                json={"entity_id": "input_select.exhaust_mode"},
            )
            assert patched.status_code == 200
            assert patched.json()["entity_id"] == "input_select.exhaust_mode"
            assert patched.json()["last_state"] is None

    async def test_choose_option_rejects_stale_rebind_and_delete(self, async_client: AsyncClient, printer_factory):
        printer = await printer_factory()
        created = (await async_client.post("/api/v1/ha-selects/", json={**LENS, "printer_id": printer.id})).json()
        select_id = created["id"]
        ha_select_manager._readings[select_id] = SelectReading(
            state="main", options=["main", "birdseye"], reachable=True
        )

        async def rebind_mid_select(_entity_id: str, _option: str) -> bool:
            with patch.object(ha_select_manager, "refresh_one", AsyncMock(return_value=SelectReading(state=None))):
                resp = await async_client.patch(
                    f"/api/v1/ha-selects/{select_id}",
                    json={"entity_id": "select.other_entity"},
                )
                assert resp.status_code == 200
            return True

        with (
            patch.object(ha_select_manager, "configure", AsyncMock(return_value=True)),
            patch.object(homeassistant_service, "select_option", side_effect=rebind_mid_select),
        ):
            rebound = await async_client.post(f"/api/v1/ha-selects/{select_id}/select", json={"option": "birdseye"})
            assert rebound.status_code == 409
        fetched = (await async_client.get(f"/api/v1/ha-selects/{select_id}")).json()
        assert fetched["entity_id"] == "select.other_entity"
        assert fetched["last_state"] is None
        assert ha_select_manager.get_reading(select_id) is None

        ha_select_manager._readings[select_id] = SelectReading(state="off", options=["off", "on"], reachable=True)

        async def delete_mid_select(_entity_id: str, _option: str) -> bool:
            resp = await async_client.delete(f"/api/v1/ha-selects/{select_id}")
            assert resp.status_code == 200
            return True

        with (
            patch.object(ha_select_manager, "configure", AsyncMock(return_value=True)),
            patch.object(homeassistant_service, "select_option", side_effect=delete_mid_select),
        ):
            deleted = await async_client.post(f"/api/v1/ha-selects/{select_id}/select", json={"option": "on"})
            assert deleted.status_code == 404
        assert ha_select_manager.get_reading(select_id) is None
