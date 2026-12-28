"""PRINTBUDDY_EXTERNAL_URL takes precedence over the stored External URL (#92).

The OIDC redirect_uri, login links, QR deep links and notification photo links
are all built from the External URL. A deployment that is managed through env
vars must be able to pin it: a hostname change otherwise keeps sending the old
address stored in the database, and SSO fails with "redirect_uri is not
registered for this client".
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from backend.app.api.routes.mfa import _get_base_external_url
from backend.app.api.routes.settings import (
    get_configured_external_url,
    get_external_base_url,
    set_setting,
)

ENV = "PRINTBUDDY_EXTERNAL_URL"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.delenv("APP_URL", raising=False)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_env_beats_database(db_session, monkeypatch):
    await set_setting(db_session, "external_url", "https://old.example.com")
    await db_session.commit()
    monkeypatch.setenv(ENV, "https://print.example.com/")

    assert await get_configured_external_url(db_session) == "https://print.example.com"
    assert await get_external_base_url(db_session) == "https://print.example.com"
    assert await _get_base_external_url(db_session) == "https://print.example.com"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_database_used_without_env(db_session):
    await set_setting(db_session, "external_url", " https://old.example.com/ ")
    await db_session.commit()

    assert await get_configured_external_url(db_session) == "https://old.example.com"
    assert await get_external_base_url(db_session) == "https://old.example.com"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_fallbacks_unchanged_when_nothing_configured(db_session, monkeypatch):
    assert await get_configured_external_url(db_session) == ""
    assert await get_external_base_url(db_session) == "http://localhost:5173"
    monkeypatch.setenv("APP_URL", "https://app.example.com/")
    assert await get_external_base_url(db_session) == "https://app.example.com"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_blank_env_is_ignored(db_session, monkeypatch):
    await set_setting(db_session, "external_url", "https://old.example.com")
    await db_session.commit()
    monkeypatch.setenv(ENV, "   ")

    assert await get_configured_external_url(db_session) == "https://old.example.com"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_settings_api_reports_env_value_and_flag(async_client: AsyncClient, db_session, monkeypatch):
    await set_setting(db_session, "external_url", "https://old.example.com")
    await db_session.commit()

    plain = (await async_client.get("/api/v1/settings/")).json()
    assert plain["external_url"] == "https://old.example.com"
    assert plain["external_url_from_env"] is False

    monkeypatch.setenv(ENV, "https://print.example.com")
    managed = (await async_client.get("/api/v1/settings/")).json()
    assert managed["external_url"] == "https://print.example.com"
    assert managed["external_url_from_env"] is True


@pytest.mark.asyncio
@pytest.mark.integration
async def test_settings_save_does_not_overwrite_stored_value_while_env_set(
    async_client: AsyncClient, db_session, monkeypatch
):
    await set_setting(db_session, "external_url", "https://stored.example.com")
    await db_session.commit()
    monkeypatch.setenv(ENV, "https://print.example.com")

    resp = await async_client.put("/api/v1/settings/", json={"external_url": "https://typed.example.com"})
    assert resp.status_code == 200
    assert resp.json()["external_url"] == "https://print.example.com"

    monkeypatch.delenv(ENV)
    assert (await async_client.get("/api/v1/settings/")).json()["external_url"] == "https://stored.example.com"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_labels_deeplink_base_follows_env(db_session, monkeypatch):
    from types import SimpleNamespace

    from backend.app.api.routes.labels import _resolve_deeplink_base

    request = SimpleNamespace(url=SimpleNamespace(scheme="http", netloc="10.0.0.5:8000"))
    await set_setting(db_session, "external_url", "https://old.example.com")
    await db_session.commit()
    monkeypatch.setenv(ENV, "https://print.example.com")

    assert await _resolve_deeplink_base(request, db_session) == "https://print.example.com"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_notification_photo_urls_follow_env(db_session, monkeypatch):
    from backend.app.services.notification_service import NotificationService

    await set_setting(db_session, "external_url", "https://old.example.com")
    await db_session.commit()
    monkeypatch.setenv(ENV, "https://print.example.com")

    url = await NotificationService()._app_photo_url(db_session, "abc.jpg")
    assert url == "https://print.example.com/api/v1/notifications/photos/abc.jpg"


def test_env_var_is_a_recognised_operational_var():
    from backend.app.core import config

    assert ENV in config._INTENTIONAL_UNSETTINGS
