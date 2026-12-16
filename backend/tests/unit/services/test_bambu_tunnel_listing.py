"""Unit tests for TCP 6000 internal-storage listing, capability probing, and media routing."""

from __future__ import annotations

import asyncio
import threading
import zipfile
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.services import bambu_tunnel as tunnel_mod, printer_media
from backend.app.services.bambu_tunnel import (
    CMD_FILE_DOWNLOAD,
    CMD_LIST_INFO,
    RESULT_CONTINUE,
    RESULT_OK,
    BambuTunnelClient,
    TunnelCancelled,
    TunnelCapability,
    TunnelDownloadLimitExceededError,
    TunnelInsufficientSpaceError,
    TunnelRemoteFile,
    TunnelTransientError,
    clear_tunnel_capability_cache,
    download_internal_3mf_async,
    get_cached_tunnel_capability,
    is_internal_storage_path,
    list_internal_models_async,
    probe_tunnel_capability_async,
    sanitize_internal_path,
)
from backend.app.services.printer_media import (
    PRINTER_ZIP_FREE_SPACE_RESERVE,
    PrinterFileDownloadError,
    PrinterFilesZipInsufficientSpaceError,
    PrinterFilesZipTooLargeError,
    _FileCancelSignal,
    build_printer_file,
    build_printer_files_zip,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _reset_tunnel_cache():
    clear_tunnel_capability_cache()
    yield
    clear_tunnel_capability_cache()


def test_internal_storage_path_helpers():
    assert is_internal_storage_path("/userdata") is True
    assert is_internal_storage_path("/userdata/model/history/a.gcode.3mf") is True
    assert is_internal_storage_path("/userdata/../cache/a.gcode.3mf") is True
    assert is_internal_storage_path("/userdata2/a.3mf") is False
    assert is_internal_storage_path("/model/a.3mf") is False
    assert is_internal_storage_path(None) is False

    assert sanitize_internal_path("/userdata/model/history/a.gcode.3mf") == "/userdata/model/history/a.gcode.3mf"
    assert sanitize_internal_path("/userdata/../cache/a.gcode.3mf") is None
    assert sanitize_internal_path("/userdata/model/history/note.txt") is None


def test_list_internal_models_parses_valid_mtime_and_ignores_invalid():
    client = BambuTunnelClient("192.0.2.10", "12345678")
    reply = {
        "cmdtype": CMD_LIST_INFO,
        "sequence": 1,
        "result": RESULT_OK,
        "reply": {
            "file_lists": [
                {
                    "name": "valid.gcode.3mf",
                    "path": "/userdata/model/history/valid.gcode.3mf",
                    "size": 1234,
                    "time": 1700000000,
                },
                {
                    "name": "string_ts.gcode.3mf",
                    "path": "/userdata/model/bbl/string_ts.gcode.3mf",
                    "size": 567,
                    "time": "1700000123",
                },
                {
                    "name": "zero_ts.gcode.3mf",
                    "path": "/userdata/model/bbl/zero_ts.gcode.3mf",
                    "size": 100,
                    "time": 0,
                },
                {
                    "name": "bool_ts.gcode.3mf",
                    "path": "/userdata/model/bbl/bool_ts.gcode.3mf",
                    "size": 100,
                    "time": True,
                },
                {
                    "name": "bad_ts.gcode.3mf",
                    "path": "/userdata/model/bbl/bad_ts.gcode.3mf",
                    "size": 100,
                    "time": "not-a-timestamp",
                },
            ]
        },
    }

    with (
        patch.object(client, "_send_ctrl_request", return_value=1),
        patch.object(client, "_read_matching_reply", return_value=(reply, b"")),
    ):
        files = client.list_internal_models(storages=("emmc",))

    assert [(f.name, f.mtime) for f in files] == [
        ("valid.gcode.3mf", 1700000000),
        ("string_ts.gcode.3mf", 1700000123),
        ("zero_ts.gcode.3mf", None),
        ("bool_ts.gcode.3mf", None),
        ("bad_ts.gcode.3mf", None),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["P1S", "P1P", "A1", "A1MINI", "X1C", "X1E", None, ""])
async def test_probe_tunnel_capability_skips_non_tunnel_models(model):
    with patch.object(tunnel_mod, "BambuTunnelClient") as client_cls:
        result = await probe_tunnel_capability_async("192.0.2.11", "12345678", printer_model=model)

    assert result is None
    client_cls.assert_not_called()


@pytest.mark.asyncio
async def test_probe_tunnel_capability_caches_result():
    cap = TunnelCapability(supported=True, storages=("emmc", "udisk"), allow_internal_model_download=True)
    mock_client = MagicMock()
    mock_client.query_media_ability.return_value = cap

    with patch.object(tunnel_mod, "BambuTunnelClient", return_value=mock_client) as client_cls:
        first = await probe_tunnel_capability_async("192.0.2.12", "12345678", printer_model="H3C")
        second = await probe_tunnel_capability_async("192.0.2.12", "12345678", printer_model="H3C")

    assert first == cap
    assert second == cap
    assert client_cls.call_count == 1
    mock_client.close.assert_called_once()


@pytest.mark.asyncio
async def test_probe_tunnel_capability_caches_refusal_and_backs_off_on_timeout():
    refused_client = MagicMock()
    refused_client.connect.side_effect = ConnectionRefusedError("refused")
    with patch.object(tunnel_mod, "BambuTunnelClient", return_value=refused_client):
        assert await probe_tunnel_capability_async("192.0.2.13", "12345678", printer_model="H3C") is None

    cached = get_cached_tunnel_capability("192.0.2.13")
    assert cached is not None
    assert cached.supported is False

    timeout_client = MagicMock()
    timeout_client.connect.side_effect = TimeoutError("timed out")
    with patch.object(tunnel_mod, "BambuTunnelClient", return_value=timeout_client) as client_cls:
        assert await probe_tunnel_capability_async("192.0.2.14", "12345678", printer_model="H3C") is None
        # Second call during backoff does not open another socket.
        assert await probe_tunnel_capability_async("192.0.2.14", "12345678", printer_model="H3C") is None

    assert client_cls.call_count == 1


@pytest.mark.asyncio
async def test_list_internal_models_async_reuses_cached_capability():
    cap = TunnelCapability(supported=True, storages=("emmc",), allow_internal_model_download=True)
    tunnel_mod.set_cached_tunnel_capability("192.0.2.15", cap)
    expected = [
        TunnelRemoteFile(name="part.gcode.3mf", path="/userdata/model/history/part.gcode.3mf", size=42, mtime=10)
    ]
    mock_client = MagicMock()
    mock_client.list_internal_models.return_value = expected

    with patch.object(tunnel_mod, "BambuTunnelClient", return_value=mock_client):
        result = await list_internal_models_async("192.0.2.15", "12345678", printer_model="H3C")

    assert result.available is True
    assert result.timed_out is False
    assert result.files == expected
    mock_client.query_media_ability.assert_not_called()
    mock_client.list_internal_models.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("allow_flag", [False, None])
async def test_list_internal_models_async_requires_explicit_download_flag(allow_flag):
    cap = TunnelCapability(supported=True, storages=("emmc",), allow_internal_model_download=allow_flag)
    mock_client = MagicMock()
    mock_client.query_media_ability.return_value = cap

    with patch.object(tunnel_mod, "BambuTunnelClient", return_value=mock_client):
        result = await list_internal_models_async("192.0.2.16", "12345678", printer_model="H3C")

    assert result.available is False
    assert result.files == []
    mock_client.list_internal_models.assert_not_called()


@pytest.mark.asyncio
async def test_list_internal_models_async_marks_timeout():
    mock_client = MagicMock()
    mock_client.connect.side_effect = TimeoutError("connect timed out")

    with patch.object(tunnel_mod, "BambuTunnelClient", return_value=mock_client):
        result = await list_internal_models_async("192.0.2.17", "12345678", printer_model="H3C")

    assert result.available is False
    assert result.timed_out is True


@pytest.mark.asyncio
async def test_printer_media_routes_internal_paths_via_tunnel(tmp_path, monkeypatch):
    monkeypatch.setattr(printer_media, "_printer_zip_root", lambda: tmp_path / "zips")
    printer = SimpleNamespace(id=2, ip_address="192.0.2.20", access_code="12345678", model="H3C")

    async def fake_tunnel_download(_ip, _code, _names, local_path: Path, **_kwargs):
        with zipfile.ZipFile(local_path, "w") as zf:
            zf.writestr("Metadata/plate_1.gcode", "G28\n")
        return "/userdata/model/history/part.gcode.3mf"

    ftp_mock = AsyncMock(side_effect=AssertionError("FTPS must not be called for /userdata paths"))
    with (
        patch.object(printer_media, "download_internal_3mf_async", side_effect=fake_tunnel_download) as tunnel_mock,
        patch.object(printer_media, "download_file_async", ftp_mock),
    ):
        single = await build_printer_file(
            printer,
            "/userdata/model/history/part.gcode.3mf",
            None,
            bundle_key="single-test",
        )
        assert single.path.is_file()
        assert single.total_bytes > 0

        bundled = await build_printer_files_zip(
            printer,
            ["/userdata/model/history/part.gcode.3mf"],
            {"/userdata/model/history/part.gcode.3mf": single.total_bytes},
        )
        assert bundled.successful == 1
        assert bundled.failed_paths == ()

    assert tunnel_mock.call_count == 2
    ftp_mock.assert_not_called()


@pytest.mark.asyncio
async def test_printer_media_internal_error_mapping(tmp_path, monkeypatch):
    monkeypatch.setattr(printer_media, "_printer_zip_root", lambda: tmp_path / "zips")
    h3c = SimpleNamespace(id=2, ip_address="192.0.2.21", access_code="12345678", model="H3C")
    x1c = SimpleNamespace(id=3, ip_address="192.0.2.22", access_code="12345678", model="X1C")

    with pytest.raises(FileNotFoundError):
        await build_printer_file(x1c, "/userdata/model/history/part.gcode.3mf", None, bundle_key="bad-model")

    with pytest.raises(FileNotFoundError):
        await build_printer_file(h3c, "/userdata/../cache/part.gcode.3mf", None, bundle_key="bad-traversal")

    with (
        patch.object(printer_media, "download_internal_3mf_async", AsyncMock(return_value=None)),
        pytest.raises(FileNotFoundError),
    ):
        await build_printer_file(h3c, "/userdata/model/history/missing.gcode.3mf", None, bundle_key="missing")

    with (
        patch.object(
            printer_media,
            "download_internal_3mf_async",
            AsyncMock(side_effect=TunnelTransientError("TCP 6000 download timed out")),
        ),
        pytest.raises(TimeoutError),
    ):
        await build_printer_file(h3c, "/userdata/model/history/slow.gcode.3mf", None, bundle_key="timeout")

    with (
        patch.object(
            printer_media,
            "download_internal_3mf_async",
            AsyncMock(side_effect=TunnelTransientError("connection reset")),
        ),
        pytest.raises(PrinterFileDownloadError),
    ):
        await build_printer_file(h3c, "/userdata/model/history/err.gcode.3mf", None, bundle_key="transient")


_DiskUsage = namedtuple("_DiskUsage", ["total", "used", "free"])


def test_download_to_staging_enforces_max_bytes_and_cleans_up(tmp_path):
    client = BambuTunnelClient("192.0.2.30", "12345678")
    # Case 1: reported total exceeds max_bytes
    with (
        patch.object(client, "_send_ctrl_request", return_value=1),
        patch.object(
            client,
            "_read_matching_reply",
            return_value=(
                {"cmdtype": CMD_FILE_DOWNLOAD, "sequence": 1, "result": RESULT_OK, "reply": {"total": 100}},
                b"x" * 10,
            ),
        ),
        pytest.raises(TunnelDownloadLimitExceededError),
    ):
        client.download_to_staging("/userdata/model/history/big.gcode.3mf", tmp_path, max_bytes=50)
    assert list(tmp_path.iterdir()) == []

    # Case 2: streaming chunks exceed max_bytes when total is omitted
    replies = iter(
        [
            ({"cmdtype": CMD_FILE_DOWNLOAD, "sequence": 1, "result": RESULT_CONTINUE, "reply": {}}, b"a" * 30),
            ({"cmdtype": CMD_FILE_DOWNLOAD, "sequence": 1, "result": RESULT_OK, "reply": {}}, b"b" * 30),
        ]
    )
    with (
        patch.object(client, "_send_ctrl_request", return_value=1),
        patch.object(client, "_read_matching_reply", side_effect=lambda *a, **kw: next(replies)),
        pytest.raises(TunnelDownloadLimitExceededError),
    ):
        client.download_to_staging("/userdata/model/history/stream.gcode.3mf", tmp_path, max_bytes=50)
    assert list(tmp_path.iterdir()) == []


def test_download_to_staging_enforces_min_free_bytes_and_cleans_up(tmp_path):
    client = BambuTunnelClient("192.0.2.31", "12345678")
    with (
        patch.object(tunnel_mod.shutil, "disk_usage", return_value=_DiskUsage(1000, 950, 50)),
        pytest.raises(TunnelInsufficientSpaceError),
    ):
        client.download_to_staging("/userdata/model/history/part.gcode.3mf", tmp_path, min_free_bytes=100)
    assert list(tmp_path.iterdir()) == []

    with (
        patch.object(tunnel_mod.shutil, "disk_usage", return_value=_DiskUsage(1000, 850, 150)),
        patch.object(client, "_send_ctrl_request", return_value=1),
        patch.object(
            client,
            "_read_matching_reply",
            return_value=(
                {"cmdtype": CMD_FILE_DOWNLOAD, "sequence": 1, "result": RESULT_OK, "reply": {"total": 100}},
                b"x" * 10,
            ),
        ),
        pytest.raises(TunnelInsufficientSpaceError),
    ):
        client.download_to_staging("/userdata/model/history/part.gcode.3mf", tmp_path, min_free_bytes=100)
    assert list(tmp_path.iterdir()) == []


def test_download_to_staging_honors_mid_transfer_cancel(tmp_path):
    client = BambuTunnelClient("192.0.2.32", "12345678")
    cancel = threading.Event()
    calls = 0

    def fake_reply(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return ({"cmdtype": CMD_FILE_DOWNLOAD, "sequence": 1, "result": RESULT_CONTINUE, "reply": {}}, b"chunk1")
        cancel.set()
        return ({"cmdtype": CMD_FILE_DOWNLOAD, "sequence": 1, "result": RESULT_OK, "reply": {}}, b"chunk2")

    with (
        patch.object(client, "_send_ctrl_request", return_value=1),
        patch.object(client, "_read_matching_reply", side_effect=fake_reply),
        pytest.raises(TunnelCancelled),
    ):
        client.download_to_staging("/userdata/model/history/part.gcode.3mf", tmp_path, cancel_event=cancel)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_download_internal_3mf_async_propagates_limits_and_cancel(tmp_path):
    cap = TunnelCapability(supported=True, storages=("emmc",), allow_internal_model_download=True)
    target = tmp_path / "out.3mf"

    # Pre-set cancel raises before opening a socket.
    preset_cancel = threading.Event()
    preset_cancel.set()
    with patch.object(tunnel_mod, "BambuTunnelClient") as client_cls, pytest.raises(TunnelCancelled):
        await download_internal_3mf_async(
            "192.0.2.33",
            "12345678",
            ["part.gcode.3mf"],
            target,
            remote_paths=["/userdata/model/history/part.gcode.3mf"],
            printer_model="H3C",
            cancel_event=preset_cancel,
        )
    client_cls.assert_not_called()

    # Over-limit & insufficient space propagate cleanly.
    for exc_cls in (TunnelDownloadLimitExceededError, TunnelInsufficientSpaceError):
        mock_client = MagicMock()
        mock_client.query_media_ability.return_value = cap
        mock_client.download_to_staging.side_effect = exc_cls("boom")
        with patch.object(tunnel_mod, "BambuTunnelClient", return_value=mock_client), pytest.raises(exc_cls):
            await download_internal_3mf_async(
                "192.0.2.34",
                "12345678",
                ["part.gcode.3mf"],
                target,
                remote_paths=["/userdata/model/history/part.gcode.3mf"],
                printer_model="H3C",
                max_bytes=1024,
                min_free_bytes=2048,
            )

    # Mid-transfer cancel propagates cleanly via combined cancel predicate.
    mid_cancel = threading.Event()
    mock_client = MagicMock()
    mock_client.query_media_ability.return_value = cap

    def cancel_mid(*_args, cancel_event=None, **_kwargs):
        assert cancel_event is not None
        mid_cancel.set()
        assert cancel_event.is_set() is True
        raise TunnelCancelled("cancelled mid-download")

    mock_client.download_to_staging.side_effect = cancel_mid
    with patch.object(tunnel_mod, "BambuTunnelClient", return_value=mock_client), pytest.raises(TunnelCancelled):
        await download_internal_3mf_async(
            "192.0.2.35",
            "12345678",
            ["part.gcode.3mf"],
            target,
            remote_paths=["/userdata/model/history/part.gcode.3mf"],
            printer_model="H3C",
            cancel_event=mid_cancel,
        )


@pytest.mark.asyncio
async def test_printer_media_forwards_guards_and_maps_tunnel_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(printer_media, "_printer_zip_root", lambda: tmp_path / "zips")
    h3c = SimpleNamespace(id=2, ip_address="192.0.2.36", access_code="12345678", model="H3C")
    cancel_file = tmp_path / "job.cancel"
    signal = _FileCancelSignal(cancel_file)
    assert isinstance(signal, threading.Event)

    seen_kwargs: dict = {}

    async def fake_ok(_ip, _code, _names, local_path: Path, **kwargs):
        seen_kwargs.update(kwargs)
        local_path.write_bytes(b"ok")
        return "/userdata/model/history/part.gcode.3mf"

    with patch.object(printer_media, "download_internal_3mf_async", side_effect=fake_ok):
        await build_printer_file(
            h3c, "/userdata/model/history/part.gcode.3mf", None, bundle_key="fwd", cancel_signal=signal
        )
    assert seen_kwargs["cancel_event"] is signal
    assert seen_kwargs["max_bytes"] == printer_media.MAX_PRINTER_ZIP_BYTES
    assert seen_kwargs["min_free_bytes"] == PRINTER_ZIP_FREE_SPACE_RESERVE

    # Post-stat oversize deletes partial file and raises PrinterFilesZipTooLargeError.
    monkeypatch.setattr(printer_media, "MAX_PRINTER_ZIP_BYTES", 4)

    async def fake_oversize(_ip, _code, _names, local_path: Path, **_kwargs):
        local_path.write_bytes(b"0123456789")
        return "/userdata/model/history/big.gcode.3mf"

    with (
        patch.object(printer_media, "download_internal_3mf_async", side_effect=fake_oversize),
        pytest.raises(PrinterFilesZipTooLargeError),
    ):
        await build_printer_file(h3c, "/userdata/model/history/big.gcode.3mf", None, bundle_key="oversize")
    assert not (tmp_path / "zips" / "oversize").exists()

    monkeypatch.setattr(printer_media, "MAX_PRINTER_ZIP_BYTES", 1024)
    for raised, expected in (
        (TunnelDownloadLimitExceededError("too big"), PrinterFilesZipTooLargeError),
        (TunnelInsufficientSpaceError("no space"), PrinterFilesZipInsufficientSpaceError),
        (TunnelCancelled("cancelled"), asyncio.CancelledError),
    ):
        with (
            patch.object(printer_media, "download_internal_3mf_async", AsyncMock(side_effect=raised)),
            pytest.raises(expected),
        ):
            await build_printer_file(h3c, "/userdata/model/history/x.gcode.3mf", None, bundle_key=expected.__name__)
