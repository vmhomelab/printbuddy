"""Tests for the GyroidVault client and /gyroidvault/* routes.

GyroidVault is faked with an ``httpx.MockTransport`` whose payloads mirror the
shapes in GyroidVault's ``server/routes/*.js`` (v2.3.x), so the real client
code — status mapping, streaming download, asset allowlist — is exercised.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from backend.app.models.library import LibraryFile, LibraryFolder
from backend.app.services import gyroidvault as gv_service
from backend.app.services.gyroidvault import (
    GyroidVaultAuthError,
    GyroidVaultClient,
    GyroidVaultForbiddenError,
    GyroidVaultNotFoundError,
    GyroidVaultRateLimitError,
    GyroidVaultTooLargeError,
    GyroidVaultUnavailableError,
    is_safe_asset_path,
    is_supported_version,
)

BASE = "http://vault.lan:3457"
API_KEY = "test-jwt-token"
STL_BYTES = b"solid cube\nendsolid cube\n"
PNG_BYTES = b"\x89PNG\r\n\x1a\nfake"

MODEL_LIST = {
    "models": [
        {
            "id": 7,
            "name": "Benchy",
            "description": "Boat",
            "category_id": 2,
            "category_name": "Tests",
            "category_color": "#8b5cf6",
            "thumbnail": "/uploads/thumb-7.png",
            "stl_file": "/library-files/Benchy/benchy.stl",
            "file_count": 2,
            "file_types": ["stl", "document"],
            "print_count": 1,
            "tags": [{"id": 3, "name": "calibration"}],
            "updated_at": "2026-10-01 10:00:00",
            "library_path": "/library/Benchy",
        },
        {"id": 8, "name": "External thumb", "thumbnail": "https://evil.example/x.png"},
    ],
    "totalItems": 2,
    "totalPages": 1,
    "currentPage": 1,
    "limit": 24,
    "totalStorageBytes": 123,
}

MODEL_DETAIL = {
    "id": 7,
    "name": "Benchy",
    "description": "Boat",
    "print_tips": "0.2mm",
    "source_url": "https://www.printables.com/model/3161",
    "thumbnail_url": "/uploads/thumb-7.png",
    "files": [
        {"id": 70, "filename": "benchy.stl", "original_name": "benchy.stl", "file_type": "stl", "file_size": 25},
        {"id": 71, "filename": "readme.pdf", "original_name": "readme.pdf", "file_type": "document", "file_size": 9},
        {"id": 72, "filename": "x", "original_name": "../../etc/evil.gcode", "file_type": "gcode", "file_size": 3},
    ],
    "prints": [{"id": 1}],
    "tags": [{"id": 3, "name": "calibration"}],
}


class FakeVault:
    """Minimal GyroidVault stand-in; records requests for assertions."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.overrides: dict[str, httpx.Response] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path in self.overrides:
            return self.overrides[path]
        if path == "/healthz":
            return httpx.Response(200, json={"status": "ok", "version": "2.3.1"})
        if request.headers.get("authorization") != f"Bearer {API_KEY}":
            return httpx.Response(401, json={"error": "Unauthorized"})
        if path == "/api/auth/me":
            return httpx.Response(200, json={"id": 1, "username": "printbuddy", "role": "viewer"})
        if path == "/api/models":
            return httpx.Response(200, json=MODEL_LIST)
        if path == "/api/models/7":
            return httpx.Response(200, json=MODEL_DETAIL)
        if path.startswith("/api/models/"):
            return httpx.Response(404, json={"error": "Model not found"})
        if path == "/api/categories":
            return httpx.Response(200, json=[{"id": 2, "name": "Tests", "color": "#fff", "model_count": 1}])
        if path == "/api/tags":
            return httpx.Response(200, json=[{"id": 3, "name": "calibration", "model_count": 1}])
        if path in ("/api/files/70/download", "/api/files/72/download"):
            return httpx.Response(
                200,
                content=STL_BYTES,
                headers={"content-disposition": 'attachment; filename="benchy.stl"'},
            )
        if path == "/uploads/thumb-7.png":
            return httpx.Response(200, content=PNG_BYTES, headers={"content-type": "image/png"})
        return httpx.Response(404, json={"error": "nope"})


@pytest.fixture
def vault():
    return FakeVault()


@pytest.fixture
def patched_client(vault):
    """Route every GyroidVaultClient built by the routes through the fake vault."""
    real_cls = GyroidVaultClient

    def factory(base_url, api_key, **kwargs):
        return real_cls(base_url, api_key, transport=httpx.MockTransport(vault))

    with patch("backend.app.api.routes.gyroidvault.GyroidVaultClient", side_effect=factory):
        yield vault


@pytest.fixture
def library_tmp(tmp_path, monkeypatch):
    """Point library file/thumbnail helpers at an isolated tmp tree.

    Patching ``settings.base_dir`` / ``archive_dir`` alone is not enough in
    the Docker test image: helpers can still resolve through the image's
    ``DATA_DIR=/app/data``. Bind the directory helpers on both the library
    module and gyroidvault's imported names so every write lands under
    ``tmp_path``.
    """
    import backend.app.api.routes.gyroidvault as gyroidvault_routes
    import backend.app.api.routes.library as library_routes
    from backend.app.core.config import settings as app_settings

    archive = tmp_path / "archive"
    files_dir = archive / "library" / "files"
    thumbs_dir = archive / "library" / "thumbnails"
    files_dir.mkdir(parents=True, exist_ok=True)
    thumbs_dir.mkdir(parents=True, exist_ok=True)

    def _library_dir() -> Path:
        return archive / "library"

    def _files_dir() -> Path:
        return files_dir

    def _thumbs_dir() -> Path:
        return thumbs_dir

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(app_settings, "base_dir", tmp_path)
    monkeypatch.setattr(app_settings, "archive_dir", archive)
    monkeypatch.setattr(library_routes, "app_settings", app_settings)
    monkeypatch.setattr(library_routes, "get_library_dir", _library_dir)
    monkeypatch.setattr(library_routes, "get_library_files_dir", _files_dir)
    monkeypatch.setattr(library_routes, "get_library_thumbnails_dir", _thumbs_dir)
    # gyroidvault imports these names directly — patch the bindings too.
    monkeypatch.setattr(gyroidvault_routes, "get_library_thumbnails_dir", _thumbs_dir)
    monkeypatch.setattr(gyroidvault_routes, "new_managed_library_path", library_routes.new_managed_library_path)
    return tmp_path


async def _configure(async_client, *, enabled=True, url=BASE, api_key=API_KEY):
    resp = await async_client.put(
        "/api/v1/gyroidvault/settings", json={"enabled": enabled, "url": url, "api_key": api_key}
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


# ── pure helpers ────────────────────────────────────────────────────────────


class TestHelpers:
    @pytest.mark.parametrize(
        "path",
        ["/uploads/thumb.png", "/library-files/Benchy/cover%20image.jpg", "/api/files/12/stream"],
    )
    def test_safe_asset_paths(self, path):
        assert is_safe_asset_path(path)

    @pytest.mark.parametrize(
        "path",
        [
            "",
            "https://evil.example/x.png",
            "//evil.example/x.png",
            "/api/models",
            "/api/files/12/download",
            "/uploads/../server/index.js",
            "/uploads/%2e%2e/secret",
            "/uploads/a\\b",
            "/uploads/x.png?redirect=1",
            "/system/backup",
        ],
    )
    def test_unsafe_asset_paths(self, path):
        assert not is_safe_asset_path(path)

    def test_version_check(self):
        assert is_supported_version("2.3.1")
        assert is_supported_version("v3.0.0")
        assert not is_supported_version("2.2.9")
        assert not is_supported_version(None)
        assert not is_supported_version("garbage")


# ── client ──────────────────────────────────────────────────────────────────


class TestClient:
    def _client(self, handler, api_key=API_KEY):
        return GyroidVaultClient(BASE + "/", api_key, transport=httpx.MockTransport(handler))

    @pytest.mark.asyncio
    async def test_sends_bearer_and_strips_trailing_slash(self, vault):
        async with self._client(vault) as client:
            assert client.base_url == BASE
            me = await client.get_me()
        assert me["username"] == "printbuddy"
        assert vault.requests[-1].headers["authorization"] == f"Bearer {API_KEY}"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status", "exc"),
        [
            (401, GyroidVaultAuthError),
            (403, GyroidVaultForbiddenError),
            (404, GyroidVaultNotFoundError),
            (429, GyroidVaultRateLimitError),
            (500, GyroidVaultUnavailableError),
            (302, GyroidVaultUnavailableError),
        ],
    )
    async def test_status_mapping(self, status, exc):
        def handler(request):
            return httpx.Response(status, json={"error": "x"}, headers={"location": "http://elsewhere/"})

        async with self._client(handler) as client:
            with pytest.raises(exc):
                await client.get_model(1)

    @pytest.mark.asyncio
    async def test_connection_error_is_unavailable(self):
        def handler(request):
            raise httpx.ConnectError("refused", request=request)

        async with self._client(handler) as client:
            with pytest.raises(GyroidVaultUnavailableError):
                await client.health()

    @pytest.mark.asyncio
    async def test_list_models_passes_filters(self, vault):
        async with self._client(vault) as client:
            await client.list_models(search="tag:boat", category="2", tag="3", file_format="stl", page=2, limit=10)
        params = vault.requests[-1].url.params
        assert params["search"] == "tag:boat"
        assert params["category"] == "2"
        assert params["tag"] == "3"
        assert params["format"] == "stl"
        assert params["page"] == "2"
        assert params["limit"] == "10"

    @pytest.mark.asyncio
    async def test_download_streams_to_disk(self, vault, tmp_path):
        dest = tmp_path / "out.stl"
        async with self._client(vault) as client:
            written, name = await client.download_file(70, dest)
        assert written == len(STL_BYTES)
        assert name == "benchy.stl"
        assert dest.read_bytes() == STL_BYTES

    @pytest.mark.asyncio
    async def test_download_size_limit_removes_partial_file(self, vault, tmp_path):
        dest = tmp_path / "out.stl"
        async with self._client(vault) as client:
            with pytest.raises(GyroidVaultTooLargeError):
                await client.download_file(70, dest, max_bytes=5)
        assert not dest.exists()

    @pytest.mark.asyncio
    async def test_download_error_status(self, vault, tmp_path):
        dest = tmp_path / "out.stl"
        async with self._client(vault) as client:
            with pytest.raises(GyroidVaultNotFoundError):
                await client.download_file(999, dest)
        assert not dest.exists()

    @pytest.mark.asyncio
    async def test_fetch_asset_rejects_unsafe_path_without_request(self, vault):
        async with self._client(vault) as client:
            with pytest.raises(GyroidVaultNotFoundError):
                await client.fetch_asset("/api/models")
        assert vault.requests == []

    @pytest.mark.asyncio
    async def test_fetch_asset_rejects_non_images(self, vault):
        vault.overrides["/uploads/page.html"] = httpx.Response(
            200, content=b"<html>", headers={"content-type": "text/html"}
        )
        vault.overrides["/uploads/x.svg"] = httpx.Response(
            200, content=b"<svg/>", headers={"content-type": "image/svg+xml"}
        )
        async with self._client(vault) as client:
            data, ctype = await client.fetch_asset("/uploads/thumb-7.png")
            assert data == PNG_BYTES and ctype == "image/png"
            with pytest.raises(GyroidVaultNotFoundError):
                await client.fetch_asset("/uploads/page.html")
            with pytest.raises(GyroidVaultNotFoundError):
                await client.fetch_asset("/uploads/x.svg")


# ── routes ──────────────────────────────────────────────────────────────────


class TestSettingsRoutes:
    @pytest.mark.asyncio
    async def test_defaults(self, async_client):
        resp = await async_client.get("/api/v1/gyroidvault/settings")
        assert resp.status_code == 200
        assert resp.json() == {"enabled": False, "url": "", "has_api_key": False, "report_prints": False}

    @pytest.mark.asyncio
    async def test_api_key_is_encrypted_and_never_returned(self, async_client, db_session):
        from backend.app.api.routes.settings import get_setting

        body = await _configure(async_client, url=BASE + "/")
        assert body == {"enabled": True, "url": BASE, "has_api_key": True, "report_prints": False}
        assert API_KEY not in json.dumps(body)

        stored = await get_setting(db_session, "gyroidvault_api_key")
        assert stored and stored != API_KEY and stored.startswith("fernet:")

    @pytest.mark.asyncio
    async def test_omitting_api_key_keeps_it_and_empty_clears_it(self, async_client):
        await _configure(async_client)
        resp = await async_client.put("/api/v1/gyroidvault/settings", json={"enabled": True})
        assert resp.json()["has_api_key"] is True
        resp = await async_client.put("/api/v1/gyroidvault/settings", json={"api_key": ""})
        assert resp.json()["has_api_key"] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "url",
        ["file:///etc/passwd", "http://169.254.169.254", "http://2130706433", "http://vault.lan/?x=1"],
    )
    async def test_rejects_unsafe_urls(self, async_client, url):
        resp = await async_client.put("/api/v1/gyroidvault/settings", json={"url": url})
        assert resp.status_code == 400, resp.text

    @pytest.mark.asyncio
    async def test_private_lan_url_allowed(self, async_client):
        resp = await async_client.put("/api/v1/gyroidvault/settings", json={"url": "http://192.168.1.20:3457"})
        assert resp.status_code == 200
        assert resp.json()["url"] == "http://192.168.1.20:3457"

    @pytest.mark.asyncio
    async def test_connection_test_ok(self, async_client, patched_client):
        await _configure(async_client)
        resp = await async_client.post("/api/v1/gyroidvault/test")
        body = resp.json()
        assert body["ok"] is True
        assert body["version"] == "2.3.1"
        assert body["role"] == "viewer"
        assert body["warning"] is None

    @pytest.mark.asyncio
    async def test_connection_test_warns_for_write_role(self, async_client, patched_client):
        patched_client.overrides["/api/auth/me"] = httpx.Response(200, json={"username": "admin", "role": "admin"})
        await _configure(async_client)
        body = (await async_client.post("/api/v1/gyroidvault/test")).json()
        assert body["ok"] is True
        assert "viewer" in body["warning"]

    @pytest.mark.asyncio
    async def test_connection_test_with_bad_key_override(self, async_client, patched_client):
        await _configure(async_client)
        body = (await async_client.post("/api/v1/gyroidvault/test", json={"api_key": "wrong"})).json()
        assert body["ok"] is False
        assert "API key rejected" in body["error"]


class TestBrowseRoutes:
    @pytest.mark.asyncio
    async def test_disabled_integration_returns_409(self, async_client):
        resp = await async_client.get("/api/v1/gyroidvault/models")
        assert resp.status_code == 409

    @pytest.mark.asyncio
    async def test_status(self, async_client, patched_client):
        await _configure(async_client)
        body = (await async_client.get("/api/v1/gyroidvault/status")).json()
        assert body == {
            "enabled": True,
            "configured": True,
            "connected": True,
            "version": "2.3.1",
            "supported_version": True,
            "error": None,
        }

    @pytest.mark.asyncio
    async def test_status_reports_upstream_auth_failure(self, async_client, patched_client):
        await _configure(async_client, api_key="wrong")
        body = (await async_client.get("/api/v1/gyroidvault/status")).json()
        assert body["connected"] is False
        assert body["error"]

    @pytest.mark.asyncio
    async def test_list_models_shapes_and_filters_thumbnails(self, async_client, patched_client):
        await _configure(async_client)
        resp = await async_client.get("/api/v1/gyroidvault/models", params={"search": "benchy"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["total_items"] == 2
        first, second = body["models"]
        assert first["thumbnail_path"] == "/uploads/thumb-7.png"
        assert first["tags"] == [{"id": 3, "name": "calibration"}]
        assert "library_path" not in first  # internal server paths are not passed through
        assert second["thumbnail_path"] is None  # absolute external URL is never proxied

    @pytest.mark.asyncio
    async def test_list_models_validates_query(self, async_client, patched_client):
        await _configure(async_client)
        resp = await async_client.get("/api/v1/gyroidvault/models", params={"sort": "m.id; DROP"})
        assert resp.status_code == 422
        resp = await async_client.get("/api/v1/gyroidvault/models", params={"limit": 1000})
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_upstream_auth_error_is_not_a_401(self, async_client, patched_client):
        await _configure(async_client, api_key="wrong")
        resp = await async_client.get("/api/v1/gyroidvault/models")
        assert resp.status_code == 502

    @pytest.mark.asyncio
    async def test_model_detail(self, async_client, patched_client):
        await _configure(async_client)
        resp = await async_client.get("/api/v1/gyroidvault/models/7")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["web_url"] == f"{BASE}/#/models/7"
        assert body["thumbnail_path"] == "/uploads/thumb-7.png"
        assert body["print_count"] == 1
        files = {f["id"]: f for f in body["files"]}
        assert files[70]["importable"] is True
        assert files[71]["importable"] is False
        assert files[72]["filename"] == "evil.gcode"  # basename only

    @pytest.mark.asyncio
    async def test_model_not_found(self, async_client, patched_client):
        await _configure(async_client)
        resp = await async_client.get("/api/v1/gyroidvault/models/999")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_categories_and_tags(self, async_client, patched_client):
        await _configure(async_client)
        cats = (await async_client.get("/api/v1/gyroidvault/categories")).json()
        tags = (await async_client.get("/api/v1/gyroidvault/tags")).json()
        assert cats == [{"id": 2, "name": "Tests", "color": "#fff", "model_count": 1}]
        assert tags == [{"id": 3, "name": "calibration"}]

    @pytest.mark.asyncio
    async def test_asset_proxy(self, async_client, patched_client):
        await _configure(async_client)
        resp = await async_client.get("/api/v1/gyroidvault/asset", params={"path": "/uploads/thumb-7.png"})
        assert resp.status_code == 200
        assert resp.content == PNG_BYTES
        assert resp.headers["content-type"] == "image/png"

    @pytest.mark.asyncio
    async def test_asset_proxy_rejects_api_paths(self, async_client, patched_client):
        await _configure(async_client)
        resp = await async_client.get("/api/v1/gyroidvault/asset", params={"path": "/api/system/backup"})
        assert resp.status_code == 400
        assert patched_client.requests == []


class TestAssetProxyWithAuthEnabled:
    """#94: ``<img>`` thumbnails carry only ``?token=``, so the auth middleware
    must step aside for the asset route and leave the check to the route."""

    ASSET = "/api/v1/gyroidvault/asset"
    PARAMS = {"path": "/uploads/thumb-7.png"}

    async def _enable_auth(self, async_client) -> str:
        setup = await async_client.post(
            "/api/v1/auth/setup",
            json={"auth_enabled": True, "admin_username": "gvadmin", "admin_password": "AdminPass1!"},
        )
        assert setup.status_code in (200, 201), setup.text
        login = await async_client.post("/api/v1/auth/login", json={"username": "gvadmin", "password": "AdminPass1!"})
        assert login.status_code == 200, login.text
        return login.json()["access_token"]

    async def _media_token(self, async_client, jwt: str) -> str:
        resp = await async_client.post("/api/v1/auth/media-token", headers={"Authorization": f"Bearer {jwt}"})
        assert resp.status_code == 200, resp.text
        return resp.json()["token"]

    def test_route_is_exempt_from_the_jwt_middleware_exactly(self):
        from backend.app.main import PUBLIC_API_ROUTES

        assert self.ASSET in PUBLIC_API_ROUTES
        # The exemption must not widen to the other (header-authenticated) routes.
        assert "/api/v1/gyroidvault/models" not in PUBLIC_API_ROUTES
        assert "/api/v1/gyroidvault/settings" not in PUBLIC_API_ROUTES

    @pytest.mark.asyncio
    async def test_valid_media_token_loads_the_thumbnail(self, async_client, patched_client):
        await _configure(async_client)
        token = await self._media_token(async_client, await self._enable_auth(async_client))

        # No Authorization header -- exactly what an <img> tag sends.
        resp = await async_client.get(self.ASSET, params={**self.PARAMS, "token": token})
        assert resp.status_code == 200, resp.text
        assert resp.content == PNG_BYTES
        assert resp.headers["content-type"] == "image/png"

    @pytest.mark.asyncio
    async def test_no_token_is_still_refused(self, async_client, patched_client):
        await _configure(async_client)
        await self._enable_auth(async_client)

        resp = await async_client.get(self.ASSET, params=self.PARAMS)
        assert resp.status_code == 401
        assert patched_client.requests == []

    @pytest.mark.asyncio
    async def test_garbage_token_is_refused(self, async_client, patched_client):
        await _configure(async_client)
        await self._enable_auth(async_client)

        resp = await async_client.get(self.ASSET, params={**self.PARAMS, "token": "not-a-real-token"})
        assert resp.status_code == 401
        assert patched_client.requests == []

    @pytest.mark.asyncio
    async def test_other_gyroidvault_routes_still_need_a_jwt(self, async_client, patched_client):
        await _configure(async_client)
        await self._enable_auth(async_client)

        resp = await async_client.get("/api/v1/gyroidvault/models")
        assert resp.status_code == 401


class TestImportRoute:
    @pytest.mark.asyncio
    async def test_import_creates_default_folder_and_dedupes(
        self, async_client, db_session, patched_client, library_tmp
    ):
        await _configure(async_client)
        resp = await async_client.post("/api/v1/gyroidvault/import", json={"model_id": 7, "file_ids": [70]})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        result = body["files"][0]
        assert result["error"] is None
        assert result["was_existing"] is False
        assert result["filename"] == "benchy.stl"

        row = await db_session.get(LibraryFile, result["library_file_id"])
        assert row.source_type == "gyroidvault"
        assert row.source_url == f"{BASE}/#/models/7?file=70"
        assert row.file_type == "stl"
        assert row.file_size == len(STL_BYTES)
        folder = await db_session.get(LibraryFolder, body["folder_id"])
        assert folder.name == "GyroidVault"
        stored = Path(library_tmp) / row.file_path
        assert stored.read_bytes() == STL_BYTES

        downloads_before = sum(1 for r in patched_client.requests if r.url.path.endswith("/download"))
        again = (await async_client.post("/api/v1/gyroidvault/import", json={"model_id": 7, "file_ids": [70]})).json()
        assert again["files"][0]["was_existing"] is True
        assert again["files"][0]["library_file_id"] == row.id
        assert again["folder_id"] == body["folder_id"]
        downloads_after = sum(1 for r in patched_client.requests if r.url.path.endswith("/download"))
        assert downloads_after == downloads_before

        detail = (await async_client.get("/api/v1/gyroidvault/models/7")).json()
        assert {f["id"]: f["imported_library_file_id"] for f in detail["files"]}[70] == row.id

        recent = (await async_client.get("/api/v1/gyroidvault/recent-imports")).json()
        assert [r["library_file_id"] for r in recent] == [row.id]

    @pytest.mark.asyncio
    async def test_import_reports_per_file_errors(self, async_client, patched_client, library_tmp):
        await _configure(async_client)
        resp = await async_client.post("/api/v1/gyroidvault/import", json={"model_id": 7, "file_ids": [71, 72, 70]})
        assert resp.status_code == 200, resp.text
        files = {f["gyroidvault_file_id"]: f for f in resp.json()["files"]}
        assert files[71]["error"] == "File type cannot be imported"
        assert files[72]["error"] is None and files[72]["filename"] == "evil.gcode"
        assert files[70]["error"] is None

    @pytest.mark.asyncio
    async def test_import_rejects_files_of_other_models(self, async_client, patched_client, library_tmp):
        await _configure(async_client)
        resp = await async_client.post("/api/v1/gyroidvault/import", json={"model_id": 7, "file_ids": [999]})
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_import_stops_after_rate_limit(self, async_client, patched_client, library_tmp):
        patched_client.overrides["/api/files/70/download"] = httpx.Response(429, json={"error": "Too many"})
        await _configure(async_client)
        resp = await async_client.post("/api/v1/gyroidvault/import", json={"model_id": 7, "file_ids": [70, 72]})
        files = resp.json()["files"]
        assert all(f["error"] for f in files)
        assert not any(r.url.path == "/api/files/72/download" for r in patched_client.requests)

    @pytest.mark.asyncio
    async def test_import_into_missing_folder(self, async_client, patched_client, library_tmp):
        await _configure(async_client)
        resp = await async_client.post(
            "/api/v1/gyroidvault/import", json={"model_id": 7, "file_ids": [70], "folder_id": 4242}
        )
        assert resp.status_code == 404


class TestImportThumbnails:
    """Imported files must end up with a preview even when the file has none."""

    @pytest.mark.asyncio
    async def test_falls_back_to_model_cover_when_file_has_no_preview(
        self, async_client, db_session, patched_client, library_tmp
    ):
        # STL_BYTES is an empty mesh: nothing to render locally.
        await _configure(async_client)
        resp = await async_client.post("/api/v1/gyroidvault/import", json={"model_id": 7, "file_ids": [70]})
        row = await db_session.get(LibraryFile, resp.json()["files"][0]["library_file_id"])
        assert row.thumbnail_path
        assert (Path(library_tmp) / row.thumbnail_path).read_bytes() == PNG_BYTES
        thumb = await async_client.get(f"/api/v1/library/files/{row.id}/thumbnail")
        assert thumb.status_code == 200
        assert thumb.content == PNG_BYTES

    @pytest.mark.asyncio
    async def test_prefers_file_thumbnail_and_skips_missing_ones(
        self, async_client, db_session, patched_client, library_tmp
    ):
        detail = json.loads(json.dumps(MODEL_DETAIL))
        detail["files"][0]["thumbnail"] = "thumb_3mf_file.png"
        patched_client.overrides["/api/models/7"] = httpx.Response(200, json=detail)
        patched_client.overrides["/uploads/thumb_3mf_file.png"] = httpx.Response(
            200, content=b"\x89PNG\r\n\x1a\nfile", headers={"content-type": "image/png"}
        )
        await _configure(async_client)
        resp = await async_client.post("/api/v1/gyroidvault/import", json={"model_id": 7, "file_ids": [70]})
        row = await db_session.get(LibraryFile, resp.json()["files"][0]["library_file_id"])
        assert (Path(library_tmp) / row.thumbnail_path).read_bytes() == b"\x89PNG\r\n\x1a\nfile"

        # A file thumbnail GyroidVault cannot serve falls through to the cover.
        del patched_client.overrides["/uploads/thumb_3mf_file.png"]
        detail["files"][2]["thumbnail"] = "gone.png"
        patched_client.overrides["/api/models/7"] = httpx.Response(200, json=detail)
        resp = await async_client.post("/api/v1/gyroidvault/import", json={"model_id": 7, "file_ids": [72]})
        result = resp.json()["files"][0]
        assert result["error"] is None
        row = await db_session.get(LibraryFile, result["library_file_id"])
        assert (Path(library_tmp) / row.thumbnail_path).read_bytes() == PNG_BYTES

    @pytest.mark.asyncio
    async def test_unavailable_cover_does_not_fail_import(self, async_client, db_session, patched_client, library_tmp):
        patched_client.overrides["/uploads/thumb-7.png"] = httpx.Response(500, json={"error": "boom"})
        await _configure(async_client)
        resp = await async_client.post("/api/v1/gyroidvault/import", json={"model_id": 7, "file_ids": [70]})
        result = resp.json()["files"][0]
        assert result["error"] is None
        row = await db_session.get(LibraryFile, result["library_file_id"])
        assert row.thumbnail_path is None

    @pytest.mark.asyncio
    async def test_plain_3mf_gets_rendered_thumbnail(self, async_client, db_session, patched_client, library_tmp):
        trimesh = pytest.importorskip("trimesh")
        pytest.importorskip("matplotlib")
        pytest.importorskip("networkx")  # required by trimesh's 3MF exporter
        pytest.importorskip("lxml")
        three_mf = Path(library_tmp) / "src.3mf"
        trimesh.creation.box((40, 30, 20)).export(three_mf)  # no Metadata/*.png inside

        detail = json.loads(json.dumps(MODEL_DETAIL))
        detail["files"].append(
            {"id": 73, "filename": "case.3mf", "original_name": "case.3mf", "file_type": "3mf", "file_size": 1}
        )
        detail.pop("thumbnail_url")  # no GyroidVault cover either
        patched_client.overrides["/api/models/7"] = httpx.Response(200, json=detail)
        patched_client.overrides["/api/files/73/download"] = httpx.Response(200, content=three_mf.read_bytes())

        await _configure(async_client)
        resp = await async_client.post("/api/v1/gyroidvault/import", json={"model_id": 7, "file_ids": [73]})
        row = await db_session.get(LibraryFile, resp.json()["files"][0]["library_file_id"])
        assert row.file_type == "3mf"
        assert row.thumbnail_path
        assert (Path(library_tmp) / row.thumbnail_path).read_bytes().startswith(b"\x89PNG")
        assert not any(r.url.path.startswith("/uploads/") for r in patched_client.requests)


def test_module_exports_limits():
    assert gv_service.MAX_DOWNLOAD_BYTES > gv_service.MAX_ASSET_BYTES


class TestAppSettingsFlag:
    @pytest.mark.asyncio
    async def test_enabled_flag_is_exposed_read_only(self, async_client):
        resp = await async_client.get("/api/v1/settings/")
        assert resp.json()["gyroidvault_enabled"] is False

        await _configure(async_client)
        body = (await async_client.get("/api/v1/settings/")).json()
        assert body["gyroidvault_enabled"] is True
        assert "gyroidvault_api_key" not in body

        # The generic settings PUT must not be able to flip it.
        await async_client.put("/api/v1/settings/", json={"gyroidvault_enabled": False})
        assert (await async_client.get("/api/v1/settings/")).json()["gyroidvault_enabled"] is True


# ── phase 4: reporting finished prints ──────────────────────────────────────


@pytest.fixture
def reporter_env(test_engine, vault):
    """Point the reporter at the test DB and the fake vault."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    maker = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)
    real_cls = GyroidVaultClient

    def factory(base_url, api_key, **kwargs):
        return real_cls(base_url, api_key, transport=httpx.MockTransport(vault))

    with (
        patch("backend.app.services.gyroidvault_reporter.async_session", maker),
        patch("backend.app.services.gyroidvault_reporter.GyroidVaultClient", side_effect=factory),
    ):
        yield vault


async def _lib_file(db_session, **kwargs) -> LibraryFile:
    defaults = {
        "filename": "benchy.stl",
        "file_path": "library/files/x.stl",
        "file_type": "stl",
        "file_size": 10,
        "file_hash": "a" * 64,
    }
    defaults.update(kwargs)
    row = LibraryFile(**defaults)
    db_session.add(row)
    await db_session.commit()
    await db_session.refresh(row)
    return row


def _print_requests(vault):
    return [r for r in vault.requests if r.method == "POST" and r.url.path.endswith("/prints")]


class TestPrintReporting:
    @pytest.fixture(autouse=True)
    def _prints_endpoint(self, vault):
        vault.overrides["/api/models/7/prints"] = httpx.Response(201, json={"id": 1})

    async def _enable(self, async_client, report=True):
        await _configure(async_client)
        resp = await async_client.put("/api/v1/gyroidvault/settings", json={"report_prints": report})
        assert resp.json()["report_prints"] is report

    @pytest.mark.asyncio
    async def test_source_url_roundtrip(self):
        url = gv_service.build_source_url(BASE + "/", 7, 70)
        assert gv_service.parse_source_url(url) == (BASE, 7, 70)
        assert gv_service.parse_source_url("https://makerworld.com/models/1") is None

    @pytest.mark.asyncio
    async def test_queue_print_of_sliced_import_is_reported(
        self, async_client, db_session, reporter_env, printer_factory
    ):
        from backend.app.models.print_queue import PrintQueueItem
        from backend.app.services.gyroidvault_reporter import report_print_completion

        await self._enable(async_client)
        source = await _lib_file(
            db_session, source_type="gyroidvault", source_url=gv_service.build_source_url(BASE, 7, 70)
        )
        sliced = await _lib_file(
            db_session,
            filename="benchy.gcode.3mf",
            file_type="gcode",
            file_hash="b" * 64,
            source_type="sliced",
            file_metadata={"sliced_from_library_file_id": source.id},
        )
        printer = await printer_factory()
        item = PrintQueueItem(printer_id=printer.id, library_file_id=sliced.id, status="completed")
        db_session.add(item)
        await db_session.commit()

        model_id = await report_print_completion(
            printer_id=printer.id, status="completed", archive_id=None, queue_item_id=item.id, printer_name="X1C"
        )
        assert model_id == 7
        (req,) = _print_requests(reporter_env)
        body = json.loads(req.content)
        assert body["successful"] is True
        assert "X1C" in body["notes"]
        assert req.headers["authorization"] == f"Bearer {API_KEY}"

    @pytest.mark.asyncio
    async def test_direct_print_matched_by_hash_and_reported_once(
        self, async_client, db_session, reporter_env, printer_factory, archive_factory
    ):
        from backend.app.models.archive import PrintArchive
        from backend.app.services.gyroidvault_reporter import REPORTED_FLAG, report_print_completion

        await self._enable(async_client)
        await _lib_file(
            db_session,
            file_hash="c" * 64,
            source_type="gyroidvault",
            source_url=gv_service.build_source_url(BASE, 7, 70),
        )
        printer = await printer_factory()
        archive = await archive_factory(printer.id, content_hash="c" * 64, with_run=False)

        assert (
            await report_print_completion(
                printer_id=printer.id, status="failed", archive_id=archive.id, queue_item_id=None
            )
            == 7
        )
        assert json.loads(_print_requests(reporter_env)[0].content)["successful"] is False

        await db_session.refresh(archive)
        assert archive.extra_data[REPORTED_FLAG] == 7
        # A duplicate completion event must not add a second history entry.
        assert (
            await report_print_completion(
                printer_id=printer.id, status="completed", archive_id=archive.id, queue_item_id=None
            )
            is None
        )
        assert len(_print_requests(reporter_env)) == 1
        assert isinstance(await db_session.get(PrintArchive, archive.id), PrintArchive)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("status", ["cancelled", "aborted", None])
    async def test_cancelled_prints_are_not_reported(
        self, async_client, db_session, reporter_env, printer_factory, archive_factory, status
    ):
        from backend.app.services.gyroidvault_reporter import report_print_completion

        await self._enable(async_client)
        await _lib_file(db_session, source_type="gyroidvault", source_url=gv_service.build_source_url(BASE, 7, 70))
        printer = await printer_factory()
        archive = await archive_factory(printer.id, content_hash="a" * 64, with_run=False)
        assert (
            await report_print_completion(
                printer_id=printer.id, status=status, archive_id=archive.id, queue_item_id=None
            )
            is None
        )
        assert _print_requests(reporter_env) == []

    @pytest.mark.asyncio
    async def test_disabled_reporting_sends_nothing(
        self, async_client, db_session, reporter_env, printer_factory, archive_factory
    ):
        from backend.app.services.gyroidvault_reporter import report_print_completion

        await self._enable(async_client, report=False)
        await _lib_file(db_session, source_type="gyroidvault", source_url=gv_service.build_source_url(BASE, 7, 70))
        printer = await printer_factory()
        archive = await archive_factory(printer.id, content_hash="a" * 64, with_run=False)
        assert (
            await report_print_completion(
                printer_id=printer.id, status="completed", archive_id=archive.id, queue_item_id=None
            )
            is None
        )
        assert _print_requests(reporter_env) == []

    @pytest.mark.asyncio
    async def test_import_from_other_instance_is_ignored(
        self, async_client, db_session, reporter_env, printer_factory, archive_factory
    ):
        from backend.app.services.gyroidvault_reporter import report_print_completion

        await self._enable(async_client)
        await _lib_file(
            db_session,
            source_type="gyroidvault",
            source_url=gv_service.build_source_url("http://old-vault.lan", 7, 70),
        )
        printer = await printer_factory()
        archive = await archive_factory(printer.id, content_hash="a" * 64, with_run=False)
        assert (
            await report_print_completion(
                printer_id=printer.id, status="completed", archive_id=archive.id, queue_item_id=None
            )
            is None
        )
        assert _print_requests(reporter_env) == []

    @pytest.mark.asyncio
    async def test_upstream_error_is_swallowed(
        self, async_client, db_session, reporter_env, printer_factory, archive_factory
    ):
        from backend.app.services.gyroidvault_reporter import REPORTED_FLAG, report_print_completion

        reporter_env.overrides["/api/models/7/prints"] = httpx.Response(403, json={"error": "Viewer"})
        await self._enable(async_client)
        await _lib_file(db_session, source_type="gyroidvault", source_url=gv_service.build_source_url(BASE, 7, 70))
        printer = await printer_factory()
        archive = await archive_factory(printer.id, content_hash="a" * 64, with_run=False)
        assert (
            await report_print_completion(
                printer_id=printer.id, status="completed", archive_id=archive.id, queue_item_id=None
            )
            is None
        )
        await db_session.refresh(archive)
        assert REPORTED_FLAG not in (archive.extra_data or {})

    @pytest.mark.asyncio
    async def test_connection_test_warns_viewer_when_reporting(self, async_client, patched_client):
        await self._enable(async_client)
        body = (await async_client.post("/api/v1/gyroidvault/test")).json()
        assert body["ok"] is True
        assert "uploader" in body["warning"]

    @pytest.mark.asyncio
    async def test_add_print_client_call(self, vault):
        async with GyroidVaultClient(BASE, API_KEY, transport=httpx.MockTransport(vault)) as client:
            await client.add_print(7, successful=True, notes="n" * 2000, printed_at="2026-11-09T10:00:00+00:00")
        body = json.loads(_print_requests(vault)[0].content)
        assert body == {"successful": True, "notes": "n" * 1000, "printed_at": "2026-11-09T10:00:00+00:00"}
