"""The Printbuddy mobile app registers itself for push notifications."""

import json

import pytest
from httpx import AsyncClient

TOKEN = "ExponentPushToken[abcdefghij1234567890]"
BASE = "/api/v1/notifications/app-devices"


@pytest.mark.asyncio
@pytest.mark.integration
class TestAppDevicesAPI:
    async def test_register_creates_printbuddy_app_provider(self, async_client: AsyncClient):
        resp = await async_client.post(
            BASE, json={"push_token": TOKEN, "device_name": "iPhone", "platform": "ios", "on_print_stopped": True}
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["provider_type"] == "printbuddy_app"
        assert body["name"] == "Printbuddy App (iPhone)"
        assert body["enabled"] is True
        assert body["on_print_complete"] is True
        assert body["on_print_failed"] is True
        assert body["on_print_stopped"] is True
        assert body["on_printer_error"] is True
        config = body["config"] if isinstance(body["config"], dict) else json.loads(body["config"])
        # the phone gets its secret for the Live Activity token hand-over (see TestLiveActivityTokenHandOver)
        secret = config.pop("device_secret")
        assert len(secret) >= 16
        assert config == {"push_token": TOKEN, "device_name": "iPhone", "platform": "ios"}

    async def test_register_is_idempotent_and_updates_toggles(self, async_client: AsyncClient):
        first = (await async_client.post(BASE, json={"push_token": TOKEN})).json()
        second = (
            await async_client.post(BASE, json={"push_token": TOKEN, "device_name": "Pixel", "on_printer_error": False})
        ).json()
        assert first["id"] == second["id"]
        assert second["name"] == "Printbuddy App (Pixel)"
        assert second["on_printer_error"] is False
        providers = (await async_client.get("/api/v1/notifications/")).json()
        assert sum(p["provider_type"] == "printbuddy_app" for p in providers) == 1

    async def test_lookup_and_unregister(self, async_client: AsyncClient):
        assert (await async_client.post(f"{BASE}/lookup", json={"push_token": TOKEN})).status_code == 404
        created = (await async_client.post(BASE, json={"push_token": TOKEN})).json()
        found = await async_client.post(f"{BASE}/lookup", json={"push_token": TOKEN})
        assert found.status_code == 200 and found.json()["id"] == created["id"]

        gone = await async_client.post(f"{BASE}/unregister", json={"push_token": TOKEN})
        assert gone.json() == {"deleted": True}
        again = await async_client.post(f"{BASE}/unregister", json={"push_token": TOKEN})
        assert again.json() == {"deleted": False}
        assert (await async_client.post(f"{BASE}/lookup", json={"push_token": TOKEN})).status_code == 404

    async def test_rejects_tokens_that_are_not_expo_tokens(self, async_client: AsyncClient):
        for bad in ["", "abc", "ExponentPushToken[]", "https://evil.example/push", "ExponentPushToken[a b]"]:
            resp = await async_client.post(BASE, json={"push_token": bad})
            assert resp.status_code == 422, bad

    async def test_existing_routes_still_work_next_to_app_devices(self, async_client: AsyncClient):
        # /app-devices sits next to /{provider_id}; numeric ids must keep resolving.
        created = (await async_client.post(BASE, json={"push_token": TOKEN})).json()
        resp = await async_client.get(f"/api/v1/notifications/{created['id']}")
        assert resp.status_code == 200
        assert resp.json()["provider_type"] == "printbuddy_app"

    async def test_requires_auth_when_enabled(self, async_client: AsyncClient, db_session):
        from backend.app.models.settings import Settings

        db_session.add(Settings(key="auth_enabled", value="true"))
        await db_session.commit()
        resp = await async_client.post(BASE, json={"push_token": TOKEN})
        assert resp.status_code == 401


@pytest.mark.asyncio
@pytest.mark.integration
class TestAppDeviceServerIdAndLiveActivities:
    async def test_register_keeps_the_app_server_id(self, async_client: AsyncClient):
        body = (await async_client.post(BASE, json={"push_token": TOKEN, "app_server_id": "srv_1a2b"})).json()
        config = body["config"] if isinstance(body["config"], dict) else json.loads(body["config"])
        assert config["app_server_id"] == "srv_1a2b"
        bad = await async_client.post(BASE, json={"push_token": TOKEN, "app_server_id": "no spaces/allowed"})
        assert bad.status_code == 422

    async def test_live_activity_register_and_end(self, async_client: AsyncClient):
        la = {
            "push_token": TOKEN,
            "printer_id": 3,
            "printer_name": "P1S",
            "activity_token": "cd" * 32,
            "bundle_id": "tech.printbuddy.app",
            "relay_url": "https://relay.example.com/la",
            "labels": {"eta_prefix": "fertig", "states": {"paused": "Pausiert"}},
        }
        # the phone must be registered for push first
        assert (await async_client.post(f"{BASE}/live-activity", json=la)).status_code == 404
        await async_client.post(BASE, json={"push_token": TOKEN})
        ok = await async_client.post(f"{BASE}/live-activity", json=la)
        assert ok.status_code == 200 and ok.json() == {"registered": True, "relay": True}

        # changing the toggles later keeps the activity
        body = (await async_client.post(BASE, json={"push_token": TOKEN, "on_printer_error": False})).json()
        config = body["config"] if isinstance(body["config"], dict) else json.loads(body["config"])
        assert "3" in config["live_activities"]

        bad = await async_client.post(f"{BASE}/live-activity", json={**la, "relay_url": "http://192.168.1.2/x"})
        assert bad.status_code == 422
        ended = await async_client.post(f"{BASE}/live-activity/end", json={"push_token": TOKEN, "printer_id": 3})
        assert ended.json() == {"removed": True}

    async def test_register_keeps_sounds_and_rejects_bad_ids(self, async_client: AsyncClient):
        body = (
            await async_client.post(
                BASE, json={"push_token": TOKEN, "sounds": {"print_failed": "error"}, "printer_sounds": {"3": "bell"}}
            )
        ).json()
        config = body["config"] if isinstance(body["config"], dict) else json.loads(body["config"])
        assert config["sounds"] == {"print_failed": "error"}
        assert config["printer_sounds"] == {"3": "bell"}
        bad = await async_client.post(BASE, json={"push_token": TOKEN, "sounds": {"print_failed": "../etc"}})
        assert bad.status_code == 422
        cleared = (await async_client.post(BASE, json={"push_token": TOKEN})).json()
        config = cleared["config"] if isinstance(cleared["config"], dict) else json.loads(cleared["config"])
        assert "sounds" not in config

    async def test_push_to_start_register_keep_and_end(self, async_client: AsyncClient):
        start = {
            "push_token": TOKEN,
            "push_to_start_token": "ab" * 32,
            "bundle_id": "tech.printbuddy.app",
            "relay_url": "https://relay.example.com/live-activity",
            "printer_names": {"3": "X1C"},
            "attributes": {"name": "ExpoLiveActivity", "progressViewTint": "#2563EB"},
        }
        url = f"{BASE}/live-activity/push-to-start"
        assert (await async_client.post(url, json=start)).status_code == 404, "phone not registered yet"

        await async_client.post(BASE, json={"push_token": TOKEN})
        ok = await async_client.post(url, json=start)
        assert ok.status_code == 200 and ok.json() == {"registered": True, "relay": True}
        found = (await async_client.post(f"{BASE}/lookup", json={"push_token": TOKEN})).json()
        config = found["config"] if isinstance(found["config"], dict) else json.loads(found["config"])
        assert config["live_activity_start"]["push_to_start_token"] == "ab" * 32
        assert "push_token" not in config["live_activity_start"]

        # changing the toggles must not drop the registration
        await async_client.post(BASE, json={"push_token": TOKEN, "on_printer_error": False})
        found = (await async_client.post(f"{BASE}/lookup", json={"push_token": TOKEN})).json()
        config = found["config"] if isinstance(found["config"], dict) else json.loads(found["config"])
        assert config["live_activity_start"]["push_to_start_token"] == "ab" * 32

        ended = await async_client.post(f"{url}/end", json={"push_token": TOKEN})
        assert ended.json() == {"removed": True}
        assert (await async_client.post(f"{url}/end", json={"push_token": TOKEN})).json() == {"removed": False}

    async def test_push_to_start_rejects_bad_input(self, async_client: AsyncClient):
        await async_client.post(BASE, json={"push_token": TOKEN})
        url = f"{BASE}/live-activity/push-to-start"
        good = {"push_token": TOKEN, "push_to_start_token": "ab" * 32, "bundle_id": "tech.printbuddy.app"}
        assert (await async_client.post(url, json=good)).status_code == 200
        for bad in [
            {**good, "push_to_start_token": "not-hex"},
            {**good, "relay_url": "http://192.168.1.2/x"},
            {**good, "attributes": {"evil": "x"}},
            {**good, "printer_names": {"abc": "X1C"}},
        ]:
            assert (await async_client.post(url, json=bad)).status_code == 422, bad


TOKEN2 = "ExponentPushToken[zzzzzzzzzzzzzzzzzzzzzz]"
ACTIVITY = "ab" * 32
START_BODY = {
    "push_token": TOKEN,
    "push_to_start_token": "cd" * 32,
    "bundle_id": "tech.printbuddy.app",
    "relay_url": "https://relay.example.com/live-activity",
    "printer_names": {"3": "X1C"},
    "time_zone": "Europe/Berlin",
}


@pytest.mark.asyncio
@pytest.mark.integration
class TestLiveActivityTokenHandOver:
    async def _register(self, client: AsyncClient) -> str:
        body = (await client.post(BASE, json={"push_token": TOKEN})).json()
        config = body["config"] if isinstance(body["config"], dict) else json.loads(body["config"])
        return config["device_secret"]

    async def test_the_phone_gets_a_secret_everyone_else_sees_masked(self, async_client: AsyncClient):
        secret = await self._register(async_client)
        assert len(secret) >= 16
        again = await self._register(async_client)  # re-registering keeps it
        assert again == secret
        looked_up = (await async_client.post(f"{BASE}/lookup", json={"push_token": TOKEN})).json()
        config = looked_up["config"] if isinstance(looked_up["config"], dict) else json.loads(looked_up["config"])
        assert config["device_secret"] != secret
        listed = (await async_client.get("/api/v1/notifications/")).json()
        assert all(secret not in json.dumps(p) for p in listed)

    async def test_token_handover_registers_the_activity_from_the_start_registration(self, async_client: AsyncClient):
        secret = await self._register(async_client)
        await async_client.post(f"{BASE}/live-activity/push-to-start", json=START_BODY)
        resp = await async_client.post(
            f"{BASE}/live-activity/token",
            json={"push_token": TOKEN, "device_secret": secret, "printer_id": 3, "activity_token": ACTIVITY},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["registered"] is True
        provider = (await async_client.post(f"{BASE}/lookup", json={"push_token": TOKEN})).json()
        config = provider["config"] if isinstance(provider["config"], dict) else json.loads(provider["config"])
        reg = config["live_activities"]["3"]
        assert reg["activity_token"] == ACTIVITY and reg["printer_name"] == "X1C"
        assert reg["relay_url"] == START_BODY["relay_url"] and reg["time_zone"] == "Europe/Berlin"

    async def test_wrong_secret_or_unknown_phone_is_refused_alike(self, async_client: AsyncClient):
        secret = await self._register(async_client)
        await async_client.post(f"{BASE}/live-activity/push-to-start", json=START_BODY)
        body = {"printer_id": 3, "activity_token": ACTIVITY}
        wrong = await async_client.post(
            f"{BASE}/live-activity/token", json={**body, "push_token": TOKEN, "device_secret": "x" * 20}
        )
        unknown = await async_client.post(
            f"{BASE}/live-activity/token", json={**body, "push_token": TOKEN2, "device_secret": secret}
        )
        assert wrong.status_code == unknown.status_code == 403
        assert wrong.json() == unknown.json()

    async def test_needs_a_push_to_start_registration(self, async_client: AsyncClient):
        secret = await self._register(async_client)
        resp = await async_client.post(
            f"{BASE}/live-activity/token",
            json={"push_token": TOKEN, "device_secret": secret, "printer_id": 3, "activity_token": ACTIVITY},
        )
        assert resp.status_code == 409

    async def test_works_with_auth_enabled_without_a_sign_in(self, async_client: AsyncClient, db_session):
        secret = await self._register(async_client)
        await async_client.post(f"{BASE}/live-activity/push-to-start", json=START_BODY)
        from backend.app.models.settings import Settings

        db_session.add(Settings(key="auth_enabled", value="true"))
        await db_session.commit()
        resp = await async_client.post(
            f"{BASE}/live-activity/token",
            json={"push_token": TOKEN, "device_secret": secret, "printer_id": 3, "activity_token": ACTIVITY},
        )
        assert resp.status_code == 200, resp.text


@pytest.mark.asyncio
@pytest.mark.integration
class TestDeviceSecretSurvivesEdits:
    async def test_editing_the_provider_keeps_the_secret(self, async_client: AsyncClient):
        created = (await async_client.post(BASE, json={"push_token": TOKEN})).json()
        config = created["config"] if isinstance(created["config"], dict) else json.loads(created["config"])
        secret = config["device_secret"]
        await async_client.post(f"{BASE}/live-activity/push-to-start", json=START_BODY)

        # the web UI's edit dialog sends back the masked config it was shown ...
        looked_up = (await async_client.post(f"{BASE}/lookup", json={"push_token": TOKEN})).json()
        masked = looked_up["config"] if isinstance(looked_up["config"], dict) else json.loads(looked_up["config"])
        edited = await async_client.patch(f"/api/v1/notifications/{created['id']}", json={"config": masked})
        assert edited.status_code == 200, edited.text
        # ... the phone's notification settings send only toggles
        toggled = await async_client.patch(f"/api/v1/notifications/{created['id']}", json={"on_print_stopped": True})
        assert toggled.status_code == 200, toggled.text

        resp = await async_client.post(
            f"{BASE}/live-activity/token",
            json={"push_token": TOKEN, "device_secret": secret, "printer_id": 3, "activity_token": ACTIVITY},
        )
        assert resp.status_code == 200, resp.text

    async def test_the_hand_over_lets_the_next_update_through(self, async_client: AsyncClient):
        from backend.app.services import live_activity_push as la

        config = (await async_client.post(BASE, json={"push_token": TOKEN})).json()["config"]
        secret = config["device_secret"] if isinstance(config, dict) else json.loads(config)["device_secret"]
        await async_client.post(f"{BASE}/live-activity/push-to-start", json=START_BODY)
        provider = (await async_client.post(f"{BASE}/lookup", json={"push_token": TOKEN})).json()
        la.live_activity_push._sent[(provider["id"], 3)] = la._Sent("printing", None, 0, 0.0)
        await async_client.post(
            f"{BASE}/live-activity/token",
            json={"push_token": TOKEN, "device_secret": secret, "printer_id": 3, "activity_token": ACTIVITY},
        )
        assert (provider["id"], 3) not in la.live_activity_push._sent
