"""Home Assistant printer selects stay scoped to the caller's printers and permissions."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient

from backend.app.services.ha_select_manager import SelectReading, ha_select_manager
from backend.app.services.homeassistant import homeassistant_service
from backend.tests.integration.test_printer_scope_1727 import _admin_token, _auth, _group, _user

pytestmark = [pytest.mark.asyncio, pytest.mark.integration]

ALL_PERMS = [
    "printers:read",
    "smart_plugs:read",
    "smart_plugs:create",
    "smart_plugs:update",
    "smart_plugs:delete",
    "smart_plugs:control",
]


@pytest.fixture(autouse=True)
def _no_live_ha():
    with patch.object(ha_select_manager, "refresh_one", AsyncMock(return_value=SelectReading(state=None))):
        yield


@pytest.fixture(autouse=True)
def _clean_cache():
    yield
    ha_select_manager._readings.clear()
    ha_select_manager._versions.clear()


def _select_payload(printer_id: int, entity: str = "select.lens") -> dict:
    return {"name": "Lens", "entity_id": entity, "printer_id": printer_id}


async def _setup(client: AsyncClient, printer_factory):
    a, b = await printer_factory(name="A"), await printer_factory(name="B")
    token = await _admin_token(client)
    admin = _auth(token)
    perms = await _group(client, token, "perms", permissions=ALL_PERMS)
    readonly_perms = await _group(client, token, "ro_perms", permissions=["printers:read", "smart_plugs:read"])
    team = await _group(client, token, "team", printer_ids=[a.id])
    member = _auth((await _user(client, token, "member", [perms, team]))[0])
    viewer = _auth((await _user(client, token, "viewer", [readonly_perms, team]))[0])

    ids = {}
    for label, printer_id in (("ours", a.id), ("theirs", b.id)):
        created = await client.post("/api/v1/ha-selects/", headers=admin, json=_select_payload(printer_id))
        assert created.status_code == 200, created.text
        ids[label] = created.json()["id"]
    return a.id, b.id, admin, member, viewer, ids


async def test_member_sees_only_in_scope_selects(async_client: AsyncClient, printer_factory):
    a_id, b_id, admin, member, _viewer, ids = await _setup(async_client, printer_factory)

    listed = await async_client.get("/api/v1/ha-selects/", headers=member)
    filtered = await async_client.get("/api/v1/ha-selects/", headers=member, params={"printer_id": b_id})
    ours = await async_client.get(f"/api/v1/ha-selects/{ids['ours']}", headers=member)
    theirs = await async_client.get(f"/api/v1/ha-selects/{ids['theirs']}", headers=member)
    missing = await async_client.get("/api/v1/ha-selects/999999", headers=member)
    everything = await async_client.get("/api/v1/ha-selects/", headers=admin)

    assert [s["id"] for s in listed.json()] == [ids["ours"]]
    assert filtered.json() == []
    assert ours.status_code == 200
    assert (
        (theirs.status_code, theirs.json())
        == (missing.status_code, missing.json())
        == (404, {"detail": "Select not found"})
    )
    assert {s["id"] for s in everything.json()} == {ids["ours"], ids["theirs"]}

    theirs_states = await async_client.get(f"/api/v1/ha-selects/by-printer/{b_id}/states", headers=member)
    assert theirs_states.status_code in (403, 404)

    bulk = await async_client.get(f"/api/v1/bulk/ha-select-states?ids={a_id},{b_id}", headers=member)
    assert bulk.status_code == 200
    assert list(bulk.json().keys()) == [str(a_id)]


async def test_mutations_and_control_enforce_scope_and_permission(async_client: AsyncClient, printer_factory):
    _a_id, b_id, _admin, member, viewer, ids = await _setup(async_client, printer_factory)

    create_theirs = await async_client.post(
        "/api/v1/ha-selects/", headers=member, json=_select_payload(b_id, "select.other")
    )
    assert create_theirs.status_code in (403, 404)

    assert (
        await async_client.patch(f"/api/v1/ha-selects/{ids['theirs']}", headers=member, json={"name": "Nope"})
    ).status_code == 404
    assert (await async_client.delete(f"/api/v1/ha-selects/{ids['theirs']}", headers=member)).status_code == 404
    assert (
        await async_client.post(f"/api/v1/ha-selects/{ids['theirs']}/select", headers=member, json={"option": "main"})
    ).status_code == 404

    # Viewer lacks smart_plugs:control -> 403 on choose.
    assert (
        await async_client.post(f"/api/v1/ha-selects/{ids['ours']}/select", headers=viewer, json={"option": "main"})
    ).status_code == 403

    # Member with control succeeds on their own printer.
    ha_select_manager._readings[ids["ours"]] = SelectReading(state="main", options=["main", "birdseye"], reachable=True)
    with (
        patch.object(ha_select_manager, "configure", AsyncMock(return_value=True)),
        patch.object(homeassistant_service, "select_option", AsyncMock(return_value=True)),
    ):
        ok = await async_client.post(
            f"/api/v1/ha-selects/{ids['ours']}/select", headers=member, json={"option": "birdseye"}
        )
    assert ok.status_code == 200
    assert ok.json()["state"] == "birdseye"
