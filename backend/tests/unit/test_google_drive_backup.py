"""Google Drive upload of local backups: protocol, retention, failure reporting."""

import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from backend.app.services import google_drive_backup as gd
from backend.app.services.local_backup import LocalBackupService, _is_backup_filename

CREDS = gd.DriveCredentials("cid", "csecret", "rtoken")


class FakeDrive:
    """Minimal Drive: records calls, answers like Google's v3 API."""

    def __init__(self, folder_exists=True, existing=(), token_status=200):
        self.folder_exists = folder_exists
        self.existing = list(existing)
        self.token_status = token_status
        self.calls: list[tuple[str, str]] = []
        self.uploaded: bytes | None = None
        self.upload_meta: dict | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        key = (request.method, request.url.path)
        self.calls.append(key)
        if request.url.host == "oauth2.googleapis.com":
            if self.token_status != 200:
                return httpx.Response(400, json={"error": "invalid_grant"})
            assert b"refresh_token=rtoken" in request.content
            return httpx.Response(200, json={"access_token": "tok"})
        if request.url.host == "www.googleapis.com":
            assert request.headers["authorization"] == "Bearer tok"
        if key == ("GET", "/drive/v3/files"):
            q = request.url.params["q"]
            if "mimeType" in q:
                return httpx.Response(200, json={"files": [{"id": "folder1"}] if self.folder_exists else []})
            assert "'folder1' in parents" in q
            return httpx.Response(200, json={"files": self.existing})
        if key == ("POST", "/drive/v3/files"):
            return httpx.Response(200, json={"id": "folder1"})
        if key == ("POST", "/upload/drive/v3/files"):
            self.upload_meta = json.loads(request.content)
            return httpx.Response(200, headers={"Location": "https://upload.example/session"})
        if request.url.host == "upload.example":
            self.uploaded = request.content
            assert request.headers["content-length"] == str(len(request.content))
            return httpx.Response(200, json={"id": "new"})
        if request.method == "DELETE":
            return httpx.Response(204)
        raise AssertionError(f"unexpected request {key}")


def _patched(drive: FakeDrive):
    real = httpx.AsyncClient
    return patch.object(gd.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(drive), **kw))


@pytest.fixture
def zip_file(tmp_path):
    path = tmp_path / "printbuddy-backup-20260101-030000.zip"
    path.write_bytes(b"PK-data" * 1000)
    return path


async def test_upload_streams_file_into_backup_folder_and_prunes_oldest(zip_file):
    existing = [  # newest first, as orderBy=createdTime desc returns them
        {"id": "n", "name": zip_file.name},
        {"id": "a", "name": "printbuddy-backup-2.zip"},
        {"id": "b", "name": "printbuddy-backup-1.zip"},
        {"id": "x", "name": "unrelated.txt"},
    ]
    drive = FakeDrive(existing=existing)
    with _patched(drive):
        await gd.upload_backup(zip_file, CREDS, retention=2, is_backup_name=_is_backup_filename)

    assert drive.uploaded == zip_file.read_bytes()
    assert drive.upload_meta == {"name": zip_file.name, "parents": ["folder1"]}
    deletes = [c for c in drive.calls if c[0] == "DELETE"]
    assert deletes == [("DELETE", "/drive/v3/files/b")]  # only the 3rd backup; never unrelated.txt


async def test_folder_is_created_when_missing(zip_file):
    drive = FakeDrive(folder_exists=False)
    with _patched(drive):
        await gd.upload_backup(zip_file, CREDS, retention=5, is_backup_name=_is_backup_filename)
    assert ("POST", "/drive/v3/files") in drive.calls
    assert drive.upload_meta == {"name": zip_file.name, "parents": ["folder1"]}


async def test_revoked_token_gives_actionable_message(zip_file):
    drive = FakeDrive(token_status=400)
    with _patched(drive), pytest.raises(gd.GoogleDriveError, match="7 days"):
        await gd.upload_backup(zip_file, CREDS, retention=5, is_backup_name=_is_backup_filename)
    assert drive.uploaded is None


async def test_incomplete_credentials_rejected_before_any_request(zip_file):
    with pytest.raises(gd.GoogleDriveError, match="incomplete"):
        await gd.upload_backup(zip_file, gd.DriveCredentials("a", "", "c"), 5, _is_backup_filename)


async def test_run_backup_keeps_local_zip_and_reports_failed_upload(tmp_path):
    service = LocalBackupService()
    zip_path = tmp_path / "printbuddy-backup-20260101-030000.zip"
    zip_path.write_bytes(b"zip")
    settings = {
        "path": str(tmp_path),
        "retention": 5,
        "gdrive_enabled": True,
        "gdrive_credentials": CREDS,
    }
    with (
        patch(
            "backend.app.api.routes.settings.create_backup_zip",
            AsyncMock(return_value=(zip_path, zip_path.name)),
        ),
        patch(
            "backend.app.services.local_backup.upload_backup",
            AsyncMock(side_effect=gd.GoogleDriveError("quota")),
        ),
    ):
        result = await service.run_backup(settings)

    assert result["success"] is False
    assert "Google Drive upload failed: quota" in result["message"]
    assert zip_path.exists()
    assert service.get_status()["last_status"] == "failed"


async def test_run_backup_without_drive_does_not_upload(tmp_path):
    service = LocalBackupService()
    zip_path = tmp_path / "printbuddy-backup-20260101-030000.zip"
    zip_path.write_bytes(b"zip")
    settings = {"path": str(tmp_path), "retention": 5, "gdrive_enabled": False}
    upload = AsyncMock()
    with (
        patch(
            "backend.app.api.routes.settings.create_backup_zip",
            AsyncMock(return_value=(zip_path, zip_path.name)),
        ),
        patch("backend.app.services.local_backup.upload_backup", upload),
    ):
        result = await service.run_backup(settings)
    assert result["success"] is True
    upload.assert_not_called()
