"""Load / unload routes on a P3C's AMS 3P (tray ids 37-43, #90) and the AMS 3H they must not disturb."""

from unittest.mock import MagicMock, patch

import pytest
from httpx import AsyncClient


def _client(*, has_filament: bool = True) -> MagicMock:
    client = MagicMock()
    client.rack_tray_has_filament.return_value = has_filament
    client.ams_load_filament.return_value = True
    client.ams_unload_filament.return_value = True
    return client


class TestAms3pLoadUnloadAPI:
    @pytest.mark.asyncio
    @pytest.mark.integration
    @pytest.mark.parametrize("tray_id", [37, 41, 43])
    async def test_load_an_ams3p_slot(self, async_client: AsyncClient, printer_factory, tray_id):
        printer = await printer_factory(name="P3C", model="P3C")
        client = _client()

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = client
            response = await async_client.post(f"/api/v1/printers/{printer.id}/ams/load?tray_id={tray_id}")

        assert response.status_code == 200, response.text
        client.ams_load_filament.assert_called_once_with(tray_id, extruder_id=None)
        assert response.json()["message"] == f"Loading filament from AMS 3P slot {tray_id - 36}"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_unload_an_ams3p_slot_says_it_cannot_rewind(self, async_client: AsyncClient, printer_factory):
        printer = await printer_factory(name="P3C", model="P3C")
        client = _client()

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = client
            response = await async_client.post(f"/api/v1/printers/{printer.id}/ams/unload?tray_id=41")

        assert response.status_code == 200, response.text
        client.ams_unload_filament.assert_called_once_with(41)
        assert "AMS 3P can't rewind" in response.json()["message"]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_an_ams3p_slot_without_filament_says_so(self, async_client: AsyncClient, printer_factory):
        printer = await printer_factory(name="P3C", model="P3C")
        client = _client(has_filament=False)

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = client
            response = await async_client.post(f"/api/v1/printers/{printer.id}/ams/load?tray_id=43")

        assert response.status_code == 409
        assert response.json()["detail"].startswith("AMS 3P slot 7 has no filament. Put a spool in the slot")
        client.ams_load_filament.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.integration
    @pytest.mark.parametrize("action", ["load", "unload"])
    async def test_an_ams3p_slot_names_nothing_on_an_h3c(self, async_client: AsyncClient, printer_factory, action):
        printer = await printer_factory(name="H3C", model="H3C")
        client = _client()

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = client
            response = await async_client.post(f"/api/v1/printers/{printer.id}/ams/{action}?tray_id=41")

        assert response.status_code == 400
        assert "AMS 3P" in response.json()["detail"] and "P3C" in response.json()["detail"]
        client.ams_load_filament.assert_not_called()
        client.ams_unload_filament.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.integration
    @pytest.mark.parametrize("action", ["load", "unload"])
    async def test_an_ams3h_slot_names_nothing_on_a_p3c(self, async_client: AsyncClient, printer_factory, action):
        printer = await printer_factory(name="P3C", model="P3C")
        client = _client()

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = client
            response = await async_client.post(f"/api/v1/printers/{printer.id}/ams/{action}?tray_id=30")

        assert response.status_code == 400
        assert "AMS 3H" in response.json()["detail"] and "H3C" in response.json()["detail"]
        client.ams_load_filament.assert_not_called()
        client.ams_unload_filament.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.integration
    @pytest.mark.parametrize("action", ["load", "unload"])
    async def test_a_rack_slot_names_nothing_on_an_ordinary_printer(
        self, async_client: AsyncClient, printer_factory, action
    ):
        printer = await printer_factory(name="X1C", model="X1C")
        client = _client()

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = client
            for tray_id in (30, 41):
                response = await async_client.post(f"/api/v1/printers/{printer.id}/ams/{action}?tray_id={tray_id}")
                assert response.status_code == 400

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_the_ams3h_load_is_unchanged(self, async_client: AsyncClient, printer_factory):
        printer = await printer_factory(name="H3C", model="H3C")
        client = _client()

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = client
            response = await async_client.post(f"/api/v1/printers/{printer.id}/ams/load?tray_id=30")

        assert response.status_code == 200, response.text
        client.ams_load_filament.assert_called_once_with(30, extruder_id=None)
        assert response.json()["message"] == "Loading filament from AMS 3H slot 3"

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_the_ams3h_load_without_filament_keeps_its_hint(self, async_client: AsyncClient, printer_factory):
        printer = await printer_factory(name="H3C", model="H3C")
        client = _client(has_filament=False)

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = client
            response = await async_client.post(f"/api/v1/printers/{printer.id}/ams/load?tray_id=28")

        assert response.status_code == 409
        assert "Push the filament into the slot's inlet" in response.json()["detail"]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_the_ams3h_unload_keeps_its_hand_pull_message(self, async_client: AsyncClient, printer_factory):
        printer = await printer_factory(name="H3C", model="H3C")
        client = _client()

        with patch("backend.app.api.routes.printers.printer_manager") as mock_pm:
            mock_pm.get_client.return_value = client
            response = await async_client.post(f"/api/v1/printers/{printer.id}/ams/unload?tray_id=30")

        assert response.status_code == 200, response.text
        assert "AMS 3H can't rewind" in response.json()["message"]

    @pytest.mark.asyncio
    @pytest.mark.integration
    async def test_44_is_still_no_valid_tray(self, async_client: AsyncClient, printer_factory):
        printer = await printer_factory(name="P3C", model="P3C")
        response = await async_client.post(f"/api/v1/printers/{printer.id}/ams/load?tray_id=44")
        assert response.status_code == 400
