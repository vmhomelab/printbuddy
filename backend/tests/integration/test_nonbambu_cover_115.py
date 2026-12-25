"""The printer card of a non-Bambu printer shows the archived slicer thumbnail (#115).

G-code providers have no 3MF to fetch over FTP, so the cover used to 404 for
all of them. The archive of the running print already holds the slicer's
thumbnail: the cover serves that, never asks the printer, and keeps the 404
when there is none, for the Bambu-only views, and for a print that is over.
"""

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from backend.app.core.config import settings as app_settings
from backend.app.main import _active_prints

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

PNG = b"\x89PNG-thumbnail"


@pytest.fixture(autouse=True)
def _bindings():
    _active_prints.clear()
    yield
    _active_prints.clear()


def _thumb(tmp_path, name="a.png", data=PNG):
    path = tmp_path / "archives" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return f"archives/{name}"


async def _cover(async_client, printer_id, query="", state=None):
    with (
        patch.object(app_settings, "base_dir", app_settings.base_dir),
        patch("backend.app.api.routes.printers.printer_manager") as manager,
    ):
        manager.get_status = MagicMock(return_value=state)
        return await async_client.get(f"/api/v1/printers/{printer_id}/cover{query}")


@pytest.mark.parametrize("provider", ["moonraker", "prusalink"])
async def test_serves_the_running_prints_thumbnail(async_client, printer_factory, archive_factory, tmp_path, provider):
    printer = await printer_factory(provider=provider)
    await archive_factory(
        printer.id,
        status="printing",
        subtask_id=None,
        thumbnail_path=_thumb(tmp_path),
        started_at=datetime.now(timezone.utc),
    )
    with patch.object(app_settings, "base_dir", tmp_path):
        response = await _cover(async_client, printer.id)

    assert response.status_code == 200, response.text
    assert response.content == PNG
    assert response.headers["cache-control"] == "no-cache"


async def test_the_bound_archive_wins_over_a_newer_leftover(async_client, printer_factory, archive_factory, tmp_path):
    from backend.app.services.bambu_mqtt import PrinterState

    printer = await printer_factory(provider="moonraker")
    bound = await archive_factory(
        printer.id,
        status="printing",
        subtask_id=None,
        filename="Benchy.gcode",
        thumbnail_path=_thumb(tmp_path, "bound.png", b"BOUND"),
        started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    await archive_factory(
        printer.id,
        status="printing",
        subtask_id=None,
        filename="Leftover.gcode",
        thumbnail_path=_thumb(tmp_path, "left.png", b"LEFTOVER"),
        started_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
    )
    state = PrinterState()
    state.connected = True
    state.state = "RUNNING"
    state.subtask_id = "0"
    state.subtask_name = "Benchy.gcode"
    _active_prints[(printer.id, "Benchy.gcode")] = bound.id

    with patch.object(app_settings, "base_dir", tmp_path):
        response = await _cover(async_client, printer.id, state=state)

    assert response.status_code == 200, response.text
    assert response.content == b"BOUND"


async def test_without_a_binding_the_newest_printing_archive_stands_in(
    async_client, printer_factory, archive_factory, tmp_path
):
    printer = await printer_factory(provider="moonraker")
    await archive_factory(
        printer.id,
        status="printing",
        thumbnail_path=_thumb(tmp_path, "old.png", b"OLD"),
        started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    await archive_factory(
        printer.id,
        status="printing",
        thumbnail_path=_thumb(tmp_path, "new.png", b"NEW"),
        started_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
    )
    with patch.object(app_settings, "base_dir", tmp_path):
        response = await _cover(async_client, printer.id)

    assert response.content == b"NEW"


async def test_404_when_there_is_no_thumbnail(async_client, printer_factory, archive_factory, tmp_path):
    printer = await printer_factory(provider="moonraker")
    await archive_factory(printer.id, status="printing", thumbnail_path=None)
    with patch.object(app_settings, "base_dir", tmp_path):
        assert (await _cover(async_client, printer.id)).status_code == 404


async def test_404_when_the_file_is_gone(async_client, printer_factory, archive_factory, tmp_path):
    printer = await printer_factory(provider="moonraker")
    await archive_factory(printer.id, status="printing", thumbnail_path="archives/missing.png")
    with patch.object(app_settings, "base_dir", tmp_path):
        assert (await _cover(async_client, printer.id)).status_code == 404


async def test_404_when_the_print_is_over_or_deleted(async_client, printer_factory, archive_factory, tmp_path):
    printer = await printer_factory(provider="moonraker")
    await archive_factory(printer.id, status="completed", thumbnail_path=_thumb(tmp_path))
    await archive_factory(
        printer.id, status="printing", thumbnail_path=_thumb(tmp_path, "d.png"), deleted_at=datetime.now(timezone.utc)
    )
    with patch.object(app_settings, "base_dir", tmp_path):
        assert (await _cover(async_client, printer.id)).status_code == 404


async def test_never_serves_another_printers_print(async_client, printer_factory, archive_factory, tmp_path):
    printer = await printer_factory(provider="moonraker")
    other = await printer_factory(provider="moonraker")
    await archive_factory(other.id, status="printing", thumbnail_path=_thumb(tmp_path))
    with patch.object(app_settings, "base_dir", tmp_path):
        assert (await _cover(async_client, printer.id)).status_code == 404


@pytest.mark.parametrize("view", ["top", "pick"])
async def test_bambu_only_views_stay_404(async_client, printer_factory, archive_factory, tmp_path, view):
    printer = await printer_factory(provider="moonraker")
    await archive_factory(printer.id, status="printing", thumbnail_path=_thumb(tmp_path))
    with patch.object(app_settings, "base_dir", tmp_path):
        assert (await _cover(async_client, printer.id, f"?view={view}")).status_code == 404


async def test_a_thumbnail_path_outside_the_data_dir_is_not_served(
    async_client, printer_factory, archive_factory, tmp_path
):
    outside = tmp_path / "secret.png"
    outside.write_bytes(b"SECRET")
    base = tmp_path / "data"
    base.mkdir()
    printer = await printer_factory(provider="moonraker")
    await archive_factory(printer.id, status="printing", thumbnail_path="../secret.png")
    with patch.object(app_settings, "base_dir", base):
        assert (await _cover(async_client, printer.id)).status_code == 404
