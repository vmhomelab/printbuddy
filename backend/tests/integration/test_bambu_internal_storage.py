"""Integration tests for Bambu internal (eMMC) vs. external (USB/SD) storage routes."""

from __future__ import annotations

import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient

from backend.app.services import printer_media
from backend.app.services.bambu_ftp import FileListResult
from backend.app.services.bambu_tunnel import (
    TunnelCapability,
    TunnelModelListResult,
    TunnelRemoteFile,
    TunnelTransientError,
)
from backend.app.services.printer_file_cache import printer_file_cache

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]


@pytest.fixture(autouse=True)
def _clear_preview_cache():
    printer_file_cache._entries.clear()
    yield
    printer_file_cache._entries.clear()


async def test_storage_lists_internal_and_external_for_capable_h3c(async_client: AsyncClient, printer_factory):
    printer = await printer_factory(model="H3C")
    cap = TunnelCapability(supported=True, storages=("emmc", "udisk"), allow_internal_model_download=True)

    with (
        patch(
            "backend.app.api.routes.printers.get_storage_info_async",
            AsyncMock(return_value={"used_bytes": 100, "free_bytes": 900}),
        ),
        patch(
            "backend.app.api.routes.printers.probe_tunnel_capability_async",
            AsyncMock(return_value=cap),
        ),
    ):
        resp = await async_client.get(f"/api/v1/printers/{printer.id}/storage")

    assert resp.status_code == 200
    body = resp.json()
    assert body["used_bytes"] == 100
    assert body["free_bytes"] == 900
    assert [s["id"] for s in body["storages"]] == ["external", "internal"]
    assert body["storages"][0]["read_only"] is False
    assert body["storages"][0]["used_bytes"] == 100
    assert body["storages"][1]["read_only"] is True
    assert body["storages"][1]["used_bytes"] is None


@pytest.mark.parametrize("model", ["X1C", "P1S", "A1"])
async def test_storage_omits_storages_and_skips_probe_for_non_tunnel_models(
    async_client: AsyncClient, printer_factory, model
):
    printer = await printer_factory(model=model)
    probe_mock = AsyncMock(side_effect=AssertionError("probe must not run on non-tunnel models"))

    with (
        patch(
            "backend.app.api.routes.printers.get_storage_info_async",
            AsyncMock(return_value={"used_bytes": 0, "free_bytes": 500}),
        ),
        patch("backend.app.api.routes.printers.probe_tunnel_capability_async", probe_mock),
    ):
        resp = await async_client.get(f"/api/v1/printers/{printer.id}/storage")

    assert resp.status_code == 200
    assert "storages" not in resp.json()
    probe_mock.assert_not_called()


@pytest.mark.parametrize(
    "cap",
    [
        None,
        TunnelCapability(supported=False),
        TunnelCapability(supported=True, storages=("udisk",), allow_internal_model_download=True),
        TunnelCapability(supported=True, storages=("emmc",), allow_internal_model_download=False),
        TunnelCapability(supported=True, storages=("emmc",), allow_internal_model_download=None),
    ],
)
async def test_storage_omits_storages_when_internal_download_unavailable(
    async_client: AsyncClient, printer_factory, cap
):
    printer = await printer_factory(model="H3C")

    with (
        patch("backend.app.api.routes.printers.get_storage_info_async", AsyncMock(return_value=None)),
        patch("backend.app.api.routes.printers.probe_tunnel_capability_async", AsyncMock(return_value=cap)),
    ):
        resp = await async_client.get(f"/api/v1/printers/{printer.id}/storage")

    assert resp.status_code == 200
    assert resp.json() == {"used_bytes": None, "free_bytes": None}


async def test_storage_skips_tunnel_probe_for_non_bambu_provider(async_client: AsyncClient, printer_factory):
    printer = await printer_factory(model="H3C")
    probe_mock = AsyncMock(side_effect=AssertionError("probe must not run for external provider"))
    fake_provider = MagicMock(spec=[])  # No list_storages attribute

    with (
        patch("backend.app.api.routes.printers._provider_for_printer", return_value=fake_provider),
        patch("backend.app.api.routes.printers.get_storage_info_async", AsyncMock(return_value=None)),
        patch("backend.app.api.routes.printers.probe_tunnel_capability_async", probe_mock),
    ):
        resp = await async_client.get(f"/api/v1/printers/{printer.id}/storage")

    assert resp.status_code == 200
    assert "storages" not in resp.json()
    probe_mock.assert_not_called()


async def test_list_internal_files_filters_by_prefix_and_preserves_paths(async_client: AsyncClient, printer_factory):
    printer = await printer_factory(model="H3C")
    listing = TunnelModelListResult(
        available=True,
        files=[
            TunnelRemoteFile(
                name="recent.gcode.3mf",
                path="/userdata/model/history/recent.gcode.3mf",
                size=1024,
                mtime=1700000000,
            ),
            TunnelRemoteFile(
                name="benchy.gcode.3mf",
                path="/userdata/model/bbl/benchy.gcode.3mf",
                size=2048,
                mtime=None,
            ),
            TunnelRemoteFile(
                name="overflow.gcode.3mf",
                path="/userdata/model/bbl/overflow.gcode.3mf",
                size=512,
                mtime=10**20,
            ),
        ],
    )
    ftp_mock = AsyncMock(side_effect=AssertionError("FTPS must not be called for storage=internal"))

    with (
        patch("backend.app.api.routes.printers.list_internal_models_async", AsyncMock(return_value=listing)),
        patch("backend.app.api.routes.printers.list_files_result_async", ftp_mock),
    ):
        all_resp = await async_client.get(f"/api/v1/printers/{printer.id}/files", params={"storage": "internal"})
        history_resp = await async_client.get(
            f"/api/v1/printers/{printer.id}/files", params={"storage": "internal", "path": "/history"}
        )
        bbl_resp = await async_client.get(
            f"/api/v1/printers/{printer.id}/files", params={"storage": "internal", "path": "/bbl"}
        )

    assert all_resp.status_code == 200
    assert len(all_resp.json()["files"]) == 3
    assert all_resp.json()["warnings"] == []

    history_files = history_resp.json()["files"]
    assert history_files == [
        {
            "name": "recent.gcode.3mf",
            "is_directory": False,
            "size": 1024,
            "path": "/userdata/model/history/recent.gcode.3mf",
            "mtime": "2023-11-14T22:13:20+00:00",
        }
    ]

    bbl_files = bbl_resp.json()["files"]
    assert [f["path"] for f in bbl_files] == [
        "/userdata/model/bbl/benchy.gcode.3mf",
        "/userdata/model/bbl/overflow.gcode.3mf",
    ]
    assert "mtime" not in bbl_files[0]
    assert "mtime" not in bbl_files[1]
    ftp_mock.assert_not_called()


@pytest.mark.parametrize(
    ("result", "expected_warnings"),
    [
        (TunnelModelListResult(files=[], available=False, timed_out=True), ["listing_timed_out"]),
        (TunnelModelListResult(files=[], available=False, timed_out=False), ["printer_unavailable"]),
    ],
)
async def test_list_internal_files_reports_warnings(
    async_client: AsyncClient, printer_factory, result, expected_warnings
):
    printer = await printer_factory(model="H3C")

    with patch("backend.app.api.routes.printers.list_internal_models_async", AsyncMock(return_value=result)):
        resp = await async_client.get(f"/api/v1/printers/{printer.id}/files", params={"storage": "internal"})

    assert resp.status_code == 200
    assert resp.json()["warnings"] == expected_warnings


async def test_list_files_validates_storage_and_keeps_external_on_ftps(async_client: AsyncClient, printer_factory):
    h3c = await printer_factory(model="H3C")
    x1c = await printer_factory(model="X1C")

    resp_x1c = await async_client.get(f"/api/v1/printers/{x1c.id}/files", params={"storage": "internal"})
    assert resp_x1c.status_code == 400

    resp_bad_path = await async_client.get(
        f"/api/v1/printers/{h3c.id}/files", params={"storage": "internal", "path": "/model"}
    )
    assert resp_bad_path.status_code == 400

    resp_bad_storage = await async_client.get(f"/api/v1/printers/{h3c.id}/files", params={"storage": "invalid"})
    assert resp_bad_storage.status_code == 400

    ftp_mock = AsyncMock(return_value=FileListResult(files=[], available=True))
    with patch("backend.app.api.routes.printers.list_files_result_async", ftp_mock):
        resp_ext = await async_client.get(f"/api/v1/printers/{h3c.id}/files", params={"storage": "external"})

    assert resp_ext.status_code == 200
    ftp_mock.assert_awaited_once()


async def test_internal_storage_blocks_upload_delete_and_start(async_client: AsyncClient, printer_factory):
    printer = await printer_factory(model="H3C")
    upload_mock = AsyncMock(side_effect=AssertionError("FTPS upload must not run"))
    delete_mock = AsyncMock(side_effect=AssertionError("FTPS delete must not run"))
    start_mock = MagicMock(side_effect=AssertionError("MQTT start_print must not run"))

    with (
        patch("backend.app.api.routes.printers.upload_file_async", upload_mock),
        patch("backend.app.api.routes.printers.delete_file_async", delete_mock),
        patch("backend.app.api.routes.printers.printer_manager.start_print", start_mock),
    ):
        for params in [{"storage": "internal", "path": "/"}, {"path": "/userdata/model/history"}]:
            resp = await async_client.post(
                f"/api/v1/printers/{printer.id}/files/upload",
                params=params,
                files={"file": ("test.gcode", b"G28\n", "text/plain")},
            )
            assert resp.status_code == 400

        for params in [
            {"storage": "internal", "path": "/test.gcode.3mf"},
            {"path": "/userdata/model/history/test.gcode.3mf"},
        ]:
            resp_del = await async_client.delete(f"/api/v1/printers/{printer.id}/files", params=params)
            assert resp_del.status_code == 400

            resp_start = await async_client.post(f"/api/v1/printers/{printer.id}/files/start", params=params)
            assert resp_start.status_code == 400

    upload_mock.assert_not_called()
    delete_mock.assert_not_called()
    start_mock.assert_not_called()


async def test_internal_download_and_preview_route_through_tunnel(
    async_client: AsyncClient, printer_factory, tmp_path, monkeypatch
):
    monkeypatch.setattr(printer_media, "_printer_zip_root", lambda: tmp_path / "zips")
    printer = await printer_factory(model="H3C")
    internal_path = "/userdata/model/history/part.gcode.3mf"

    async def fake_tunnel(_ip, _code, _names, local_path: Path, **_kwargs):
        with zipfile.ZipFile(local_path, "w") as zf:
            zf.writestr("Metadata/plate_1.gcode", "; test gcode\nG28\n")
        return internal_path

    ftp_bytes_mock = AsyncMock(side_effect=AssertionError("FTPS bytes download must not run"))
    ftp_file_mock = AsyncMock(side_effect=AssertionError("FTPS file download must not run"))

    with (
        patch("backend.app.api.routes.printers.download_internal_3mf_async", side_effect=fake_tunnel) as route_tunnel,
        patch.object(printer_media, "download_internal_3mf_async", side_effect=fake_tunnel) as media_tunnel,
        patch("backend.app.api.routes.printers.download_file_bytes_async", ftp_bytes_mock),
        patch.object(printer_media, "download_file_async", ftp_file_mock),
    ):
        dl_resp = await async_client.get(
            f"/api/v1/printers/{printer.id}/files/download", params={"path": internal_path}
        )
        gcode_resp = await async_client.get(
            f"/api/v1/printers/{printer.id}/files/gcode", params={"path": internal_path}
        )
        plates_resp = await async_client.get(
            f"/api/v1/printers/{printer.id}/files/plates", params={"path": internal_path}
        )

    assert dl_resp.status_code == 200
    assert gcode_resp.status_code == 200
    assert "G28" in gcode_resp.text
    assert plates_resp.status_code == 200
    assert plates_resp.json()["filename"] == "part.gcode.3mf"
    assert media_tunnel.call_count == 1
    assert route_tunnel.call_count == 1  # /plates reused printer_file_cache from /gcode
    ftp_bytes_mock.assert_not_called()
    ftp_file_mock.assert_not_called()


@pytest.mark.parametrize(
    ("outcome", "expected_status"),
    [
        (None, 404),
        (TunnelTransientError("connection dropped"), 502),
        (TunnelTransientError("TCP 6000 download timed out"), 504),
    ],
)
async def test_internal_preview_error_statuses(async_client: AsyncClient, printer_factory, outcome, expected_status):
    printer = await printer_factory(model="H3C")
    mock = AsyncMock(side_effect=outcome) if isinstance(outcome, Exception) else AsyncMock(return_value=outcome)

    with patch("backend.app.api.routes.printers.download_internal_3mf_async", mock):
        resp = await async_client.get(
            f"/api/v1/printers/{printer.id}/files/gcode",
            params={"path": "/userdata/model/history/part.gcode.3mf"},
        )

    assert resp.status_code == expected_status
