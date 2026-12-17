"""Unit tests for Home Assistant select entity evaluation, polling, and HA client helpers."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from backend.app.models.printer_ha_select import LAST_STATE_MAX_LENGTH
from backend.app.services.ha_select_manager import HASelectManager, SelectReading, evaluate_select
from backend.app.services.homeassistant import HomeAssistantService


class TestEvaluateSelect:
    def test_none_and_non_dict_are_unreachable(self):
        assert evaluate_select(None) == SelectReading(state=None, options=[], reachable=False)
        assert evaluate_select("bad") == SelectReading(state=None, options=[], reachable=False)  # type: ignore[arg-type]

    def test_unavailable_is_unreachable(self):
        payload = {"state": "unavailable", "attributes": {"options": ["main", "birdseye"]}}
        assert evaluate_select(payload) == SelectReading(state=None, options=[], reachable=False)

    def test_unknown_with_options_stays_reachable_so_user_can_pick(self):
        payload = {"state": "unknown", "attributes": {"options": ["Main", "Birdseye"]}}
        assert evaluate_select(payload) == SelectReading(state=None, options=["Main", "Birdseye"], reachable=True)

    def test_unknown_without_options_is_unreachable(self):
        assert evaluate_select({"state": "unknown", "attributes": {}}) == SelectReading(
            state=None, options=[], reachable=False
        )

    def test_preserves_exact_casing_and_filters_non_string_options(self):
        payload = {
            "state": "BirdseyeView",
            "attributes": {"options": ["Main", "BirdseyeView", 42, None, "Macro Lens"]},
        }
        reading = evaluate_select(payload)
        assert reading == SelectReading(
            state="BirdseyeView",
            options=["Main", "BirdseyeView", "Macro Lens"],
            reachable=True,
        )


class TestHASelectManager:
    @pytest.mark.asyncio
    async def test_apply_skips_rows_superseded_mid_poll(self):
        manager = HASelectManager()
        kept = SimpleNamespace(
            id=1, entity_id="select.a", last_state=None, last_options=None, last_changed=None, last_checked=None
        )
        superseded = SimpleNamespace(
            id=2,
            entity_id="select.b",
            last_state="main",
            last_options=["main", "birdseye"],
            last_changed=None,
            last_checked=None,
        )
        forgotten = SimpleNamespace(
            id=3,
            entity_id="select.c",
            last_state="low",
            last_options=["low", "high"],
            last_changed=None,
            last_checked=None,
        )

        versions = {1: 0, 2: 0, 3: 0}
        # Simulate record_selection bumping row 2 and delete calling forget on row 3 while poll was in flight.
        manager._bump(2)
        manager._readings[2] = SelectReading(state="birdseye", options=["main", "birdseye"], reachable=True)
        manager.forget(3)

        db = AsyncMock()
        states = {
            "select.a": {"state": "Auto", "attributes": {"options": ["Auto", "Manual"]}},
            "select.b": {"state": "main", "attributes": {"options": ["main", "birdseye"]}},
            "select.c": {"state": "high", "attributes": {"options": ["low", "high"]}},
        }
        await manager._apply(db, [kept, superseded, forgotten], states, versions)  # type: ignore[arg-type]

        assert manager.get_reading(1) == SelectReading(state="Auto", options=["Auto", "Manual"], reachable=True)
        assert manager.get_reading(2) == SelectReading(state="birdseye", options=["main", "birdseye"], reachable=True)
        assert manager.get_reading(3) is None
        assert kept.last_state == "Auto"
        assert superseded.last_state == "main"
        assert forgotten.last_state == "low"
        db.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_apply_truncates_oversized_state_for_persistence_only(self):
        manager = HASelectManager()
        long_value = "x" * (LAST_STATE_MAX_LENGTH + 40)
        item = SimpleNamespace(
            id=1, entity_id="select.long", last_state=None, last_options=None, last_changed=None, last_checked=None
        )
        db = AsyncMock()

        await manager._apply(
            db,
            [item],  # type: ignore[list-item]
            {"select.long": {"state": long_value, "attributes": {"options": [long_value]}}},
            {1: 0},
        )

        reading = manager.get_reading(1)
        assert reading is not None and reading.state == long_value
        assert item.last_state == "x" * LAST_STATE_MAX_LENGTH

    @pytest.mark.asyncio
    async def test_poll_loop_polls_immediately_and_sleeps_after_error(self):
        manager = HASelectManager()
        events: list[str] = []

        async def fake_poll():
            events.append("poll")
            if len(events) == 1:
                raise RuntimeError("boom")

        async def fake_sleep(seconds: float):
            events.append(f"sleep:{seconds}")
            if events.count("poll") >= 2:
                raise asyncio.CancelledError

        with (
            patch.object(manager, "poll_once", side_effect=fake_poll),
            patch("backend.app.services.ha_select_manager.asyncio.sleep", side_effect=fake_sleep),
        ):
            await manager._poll_loop()

        assert events == ["poll", "sleep:15", "poll", "sleep:15"]


class TestHomeAssistantSelectClient:
    @pytest.mark.asyncio
    async def test_list_select_entities_filters_and_sorts(self):
        payload = [
            {"entity_id": "switch.printer_power", "state": "on", "attributes": {"friendly_name": "Power"}},
            {"entity_id": "sensor.temp", "state": "22", "attributes": {"friendly_name": "Temp"}},
            {
                "entity_id": "select.h3c_lens",
                "state": "main",
                "attributes": {"friendly_name": "Zebra Lens", "options": ["main", "birdseye"]},
            },
            {
                "entity_id": "input_select.chamber_mode",
                "state": "ABS Warm",
                "attributes": {"friendly_name": "Alpha Mode", "options": ["PLA", "ABS Warm"]},
            },
        ]
        response = MagicMock()
        response.json.return_value = payload
        response.raise_for_status.return_value = None

        mock_client = AsyncMock()
        mock_client.__aenter__.return_value.get = AsyncMock(return_value=response)

        svc = HomeAssistantService()
        with patch("backend.app.services.homeassistant.httpx.AsyncClient", return_value=mock_client):
            all_entities = await svc.list_select_entities("http://ha.local:8123/", "tok")
            filtered = await svc.list_select_entities("http://ha.local:8123", "tok", search="lens")

        assert [e["entity_id"] for e in all_entities] == ["input_select.chamber_mode", "select.h3c_lens"]
        assert all_entities[0]["options"] == ["PLA", "ABS Warm"]
        assert all_entities[1]["options"] == ["main", "birdseye"]
        assert [e["entity_id"] for e in filtered] == ["select.h3c_lens"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("entity_id", "option", "expected_path"),
        [
            ("select.h3c_lens", "birdseye", "http://ha.local:8123/api/services/select/select_option"),
            ("input_select.mode", "ABS Warm", "http://ha.local:8123/api/services/input_select/select_option"),
        ],
    )
    async def test_select_option_calls_matching_domain_service(self, entity_id, option, expected_path):
        response = MagicMock()
        response.raise_for_status.return_value = None
        post = AsyncMock(return_value=response)
        mock_client = AsyncMock()
        mock_client.__aenter__.return_value.post = post

        svc = HomeAssistantService()
        svc.configure("http://ha.local:8123/", "secret")
        with patch("backend.app.services.homeassistant.httpx.AsyncClient", return_value=mock_client):
            assert await svc.select_option(entity_id, option) is True

        post.assert_awaited_once_with(
            expected_path,
            headers={"Authorization": "Bearer secret", "Content-Type": "application/json"},
            json={"entity_id": entity_id, "option": option},
        )

    @pytest.mark.asyncio
    async def test_select_option_rejects_unsupported_domain_and_handles_errors(self):
        svc = HomeAssistantService()
        assert await svc.select_option("select.lens", "main") is False

        svc.configure("http://ha.local:8123", "secret")
        assert await svc.select_option("switch.power", "on") is False

        mock_client = AsyncMock()
        mock_client.__aenter__.return_value.post = AsyncMock(side_effect=httpx.ConnectError("down"))
        with patch("backend.app.services.homeassistant.httpx.AsyncClient", return_value=mock_client):
            assert await svc.select_option("select.lens", "main") is False
