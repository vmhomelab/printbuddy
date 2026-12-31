"""Upload local backups to the user's own Google Drive.

The user brings their own OAuth client (Google Cloud project) and a refresh
token for the ``drive.file`` scope. That scope lets Printbuddy see only files it
created itself, so the backup folder is found or created by name, never chosen
by ID, and retention can never touch anything else in the drive.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

logger = logging.getLogger(__name__)

TOKEN_URL = "https://oauth2.googleapis.com/token"
FILES_URL = "https://www.googleapis.com/drive/v3/files"
UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER_NAME = "Printbuddy Backups"
FOLDER_MIME = "application/vnd.google-apps.folder"
_CHUNK = 1024 * 1024
_TIMEOUT = httpx.Timeout(30.0, read=600.0, write=600.0)


class GoogleDriveError(Exception):
    """A Drive call failed; the message is safe to show to the user."""


@dataclass(frozen=True)
class DriveCredentials:
    client_id: str
    client_secret: str
    refresh_token: str

    @property
    def complete(self) -> bool:
        return bool(self.client_id.strip() and self.client_secret.strip() and self.refresh_token.strip())


def _google_error(response: httpx.Response) -> str:
    """Google's own error text, which names the cause; never the request."""
    try:
        body = response.json()
    except ValueError:
        return response.text[:200]
    error = body.get("error")
    if isinstance(error, dict):
        return str(error.get("message", ""))[:200]
    detail = body.get("error_description") or error or ""
    return str(detail)[:200]


def _check(response: httpx.Response, action: str) -> None:
    if response.is_success:
        return
    raise GoogleDriveError(f"{action} failed (HTTP {response.status_code}): {_google_error(response)}")


async def _access_token(client: httpx.AsyncClient, creds: DriveCredentials) -> str:
    response = await client.post(
        TOKEN_URL,
        data={
            "client_id": creds.client_id.strip(),
            "client_secret": creds.client_secret.strip(),
            "refresh_token": creds.refresh_token.strip(),
            "grant_type": "refresh_token",
        },
    )
    if response.status_code == 400 and "invalid_grant" in response.text:
        # Refresh tokens of an OAuth app left in "Testing" expire after 7 days.
        raise GoogleDriveError(
            "Google rejected the refresh token (invalid_grant). It was revoked or has expired — "
            "an OAuth app in 'Testing' status expires tokens after 7 days. Publish the app and create a new token."
        )
    _check(response, "Google sign-in")
    return response.json()["access_token"]


async def _backup_folder_id(client: httpx.AsyncClient, headers: dict[str, str]) -> str:
    response = await client.get(
        FILES_URL,
        headers=headers,
        params={
            "q": f"name = '{FOLDER_NAME}' and mimeType = '{FOLDER_MIME}' and trashed = false",
            "fields": "files(id)",
            "pageSize": 1,
        },
    )
    _check(response, "Finding the backup folder")
    files = response.json().get("files", [])
    if files:
        return files[0]["id"]
    response = await client.post(FILES_URL, headers=headers, json={"name": FOLDER_NAME, "mimeType": FOLDER_MIME})
    _check(response, "Creating the backup folder")
    return response.json()["id"]


async def _file_chunks(path: Path) -> AsyncIterator[bytes]:
    with path.open("rb") as handle:
        while chunk := await asyncio.to_thread(handle.read, _CHUNK):
            yield chunk


async def _upload(client: httpx.AsyncClient, headers: dict[str, str], folder_id: str, zip_path: Path) -> None:
    size = zip_path.stat().st_size
    start = await client.post(
        UPLOAD_URL,
        params={"uploadType": "resumable"},
        headers={**headers, "X-Upload-Content-Type": "application/zip", "X-Upload-Content-Length": str(size)},
        json={"name": zip_path.name, "parents": [folder_id]},
    )
    _check(start, "Starting the upload")
    session_url = start.headers.get("Location")
    if not session_url:
        raise GoogleDriveError("Starting the upload failed: Google returned no upload location")
    # Streamed so a multi-hundred-MB ZIP is never held in memory; Google needs the length up front.
    done = await client.put(
        session_url,
        headers={"Content-Type": "application/zip", "Content-Length": str(size)},
        content=_file_chunks(zip_path),
    )
    _check(done, "Uploading the backup")


async def _prune(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    folder_id: str,
    retention: int,
    is_backup_name: Callable[[str], bool],
) -> None:
    response = await client.get(
        FILES_URL,
        headers=headers,
        params={
            "q": f"'{folder_id}' in parents and trashed = false",
            "orderBy": "createdTime desc",
            "fields": "files(id,name)",
            "pageSize": 1000,
        },
    )
    _check(response, "Listing Drive backups")
    backups = [f for f in response.json().get("files", []) if is_backup_name(f["name"])]
    for old in backups[retention:]:
        deleted = await client.delete(f"{FILES_URL}/{old['id']}", headers=headers)
        if deleted.is_success:
            logger.info("Pruned old Google Drive backup: %s", old["name"])
        else:
            logger.warning("Could not delete Drive backup %s: HTTP %s", old["name"], deleted.status_code)


async def upload_backup(
    zip_path: Path, creds: DriveCredentials, retention: int, is_backup_name: Callable[[str], bool]
) -> None:
    """Upload ``zip_path`` to the backup folder, then keep the newest ``retention`` backups."""
    if not creds.complete:
        raise GoogleDriveError("Google Drive credentials are incomplete")
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            token = await _access_token(client, creds)
            headers = {"Authorization": f"Bearer {token}"}
            folder_id = await _backup_folder_id(client, headers)
            await _upload(client, headers, folder_id, zip_path)
            await _prune(client, headers, folder_id, retention, is_backup_name)
    except httpx.HTTPError as e:
        raise GoogleDriveError(f"Could not reach Google: {type(e).__name__}") from e


async def check_connection(creds: DriveCredentials) -> str:
    """Prove the credentials work and the folder is reachable; returns a user message."""
    if not creds.complete:
        raise GoogleDriveError("Enter client ID, client secret and refresh token first")
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            token = await _access_token(client, creds)
            await _backup_folder_id(client, {"Authorization": f"Bearer {token}"})
    except httpx.HTTPError as e:
        raise GoogleDriveError(f"Could not reach Google: {type(e).__name__}") from e
    return f"Connected. Backups go to the '{FOLDER_NAME}' folder in your Drive."
