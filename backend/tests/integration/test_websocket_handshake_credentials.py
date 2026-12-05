"""The WebSocket handshake may carry the credential itself (Printbuddy).

Besides a ``?token=`` from ``POST /api/v1/auth/ws-token``, native clients such
as the Printbuddy app authenticate with ``Authorization: Bearer`` or
``X-API-Key`` headers, and a browser may offer the subprotocol
``bearer.<token>`` next to ``printbuddy.v1``. Such a credential goes through
the same permission and printer-scope checks as a ws-token, and the server
only ever echoes ``printbuddy.v1``, never the token.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import WebSocketDisconnect
from httpx import AsyncClient

from backend.app.core import database
from backend.app.core.auth import WS_SUBPROTOCOL, websocket_credential

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture
async def admin_token(async_client: AsyncClient) -> str:
    await async_client.post(
        "/api/v1/auth/setup",
        json={"auth_enabled": True, "admin_username": "wsheader", "admin_password": "AdminPass1!"},
    )
    login = await async_client.post("/api/v1/auth/login", json={"username": "wsheader", "password": "AdminPass1!"})
    return login.json()["access_token"]


async def _connect(headers: dict[str, str] | None = None, subprotocols: list[str] | None = None):
    from backend.app.api.routes import websocket as ws_route

    socket = MagicMock()
    socket.state = SimpleNamespace()
    socket.headers = {k.lower(): v for k, v in (headers or {}).items()}
    socket.scope = {"subprotocols": subprotocols or []}
    socket.accept = AsyncMock()
    socket.close = AsyncMock()
    socket.send_json = AsyncMock()
    socket.receive_json = AsyncMock(side_effect=WebSocketDisconnect())
    pm = MagicMock()
    pm.get_all_statuses.return_value = {}
    with (
        patch.object(ws_route, "async_session", database.async_session),
        patch("backend.app.core.auth.async_session", database.async_session),
        patch.object(ws_route, "printer_manager", pm),
    ):
        await ws_route.websocket_endpoint(socket, token=None)
    return socket


async def test_bearer_header_is_accepted(admin_token):
    socket = await _connect(headers={"Authorization": f"Bearer {admin_token}"})

    socket.close.assert_not_awaited()
    socket.accept.assert_awaited_once_with()


async def test_token_in_subprotocol_is_accepted_and_not_echoed(admin_token):
    socket = await _connect(subprotocols=[WS_SUBPROTOCOL, f"bearer.{admin_token}"])

    socket.close.assert_not_awaited()
    socket.accept.assert_awaited_once_with(subprotocol=WS_SUBPROTOCOL)


async def test_api_key_header_is_accepted(async_client: AsyncClient, admin_token):
    created = await async_client.post(
        "/api/v1/api-keys/",
        headers={"Authorization": f"Bearer {admin_token}"},
        json={"name": "app", "can_read_status": True},
    )
    assert created.status_code in (200, 201), created.text

    socket = await _connect(headers={"X-API-Key": created.json()["key"]})

    socket.close.assert_not_awaited()
    socket.accept.assert_awaited_once()


async def test_missing_credential_is_refused(admin_token):
    socket = await _connect()

    socket.close.assert_awaited_once_with(code=4401)
    socket.accept.assert_not_awaited()


async def test_garbage_credential_is_refused(admin_token):
    socket = await _connect(headers={"Authorization": "Bearer not-a-jwt"})

    socket.close.assert_awaited_once_with(code=4401)
    socket.accept.assert_not_awaited()


async def test_unknown_api_key_is_refused(admin_token):
    socket = await _connect(headers={"X-API-Key": "bb_doesnotexist_0123456789"})

    socket.close.assert_awaited_once_with(code=4401)
    socket.accept.assert_not_awaited()


async def test_websocket_credential_picks_headers_before_subprotocol():
    assert websocket_credential({"x-api-key": " bb_key "}, ["bearer.jwt"]) == "bb_key"
    assert websocket_credential({"authorization": "Bearer abc"}, ["bearer.jwt"]) == "abc"
    assert websocket_credential({}, [WS_SUBPROTOCOL, "bearer.jwt"]) == "jwt"
    assert websocket_credential({}, [WS_SUBPROTOCOL]) is None
