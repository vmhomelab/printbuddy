"""Bambu monitor-only mode (#88) through the API: the per-printer setting and
the developer-mode banner."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


async def test_monitor_only_is_off_by_default(async_client: AsyncClient, printer_factory):
    printer = await printer_factory()
    assert (await async_client.get(f"/api/v1/printers/{printer.id}")).json()["bambu_monitor_only"] is False


async def test_turning_it_on_reconnects_the_printer(async_client: AsyncClient, printer_factory):
    """The client is built with the flag, so a change needs a fresh one."""
    printer = await printer_factory()
    with patch("backend.app.api.routes.printers.printer_manager") as pm:
        pm.connect_printer = AsyncMock()
        response = await async_client.patch(f"/api/v1/printers/{printer.id}", json={"bambu_monitor_only": True})
    assert response.status_code == 200, response.text
    assert response.json()["bambu_monitor_only"] is True
    pm.disconnect_printer.assert_called_once_with(printer.id)
    pm.connect_printer.assert_awaited_once()


async def test_the_banner_skips_monitor_only_printers_only(async_client: AsyncClient, printer_factory):
    """Checked per printer: a LAN printer next to a cloud one still warns."""
    cloud = await printer_factory(name="Cloud A1", bambu_monitor_only=True)
    lan = await printer_factory(name="LAN X1C")
    no_dev_mode = SimpleNamespace(connected=True, developer_mode=False)
    with patch("backend.app.api.routes.printers.printer_manager") as pm:
        pm.get_all_statuses.return_value = {cloud.id: no_dev_mode, lan.id: no_dev_mode}
        response = await async_client.get("/api/v1/printers/developer-mode-warnings")
    assert response.status_code == 200
    assert [w["printer_id"] for w in response.json()] == [lan.id]
