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

    @pytest.mark.asyncio
    async def test_overlapping_poll_cannot_overwrite_completed_refresh(self):
        manager = HASelectManager()
        refresh_item = SimpleNamespace(
            id=1, entity_id="select.lens", last_state=None, last_options=None, last_changed=None, last_checked=None
        )
        poll_item = SimpleNamespace(
            id=1, entity_id="select.lens", last_state=None, last_options=None, last_changed=None, last_checked=None
        )
        fetch_started = asyncio.Event()
        release_refresh = asyncio.Event()

        async def fake_fetch(_entity_ids):
            fetch_started.set()
            await release_refresh.wait()
            return {"select.lens": {"state": "birdseye", "attributes": {"options": ["main", "birdseye"]}}}

        refresh_db = AsyncMock()
        poll_db = AsyncMock()
        with (
            patch.object(manager, "configure", AsyncMock(return_value=True)),
            patch("backend.app.services.ha_select_manager.homeassistant_service.fetch_states", side_effect=fake_fetch),
        ):
            refresh_task = asyncio.create_task(manager.refresh_one(refresh_db, refresh_item))  # type: ignore[arg-type]
            await fetch_started.wait()
            # Poll begins while refresh_one is awaiting HA and captures the refresh's initial version.
            captured_versions = {1: manager._versions[1]}
            release_refresh.set()
            await refresh_task

        await manager._apply(
            poll_db,
            [poll_item],  # type: ignore[list-item]
            {"select.lens": {"state": "main", "attributes": {"options": ["main", "birdseye"]}}},
            captured_versions,
        )

        assert manager.get_reading(1) == SelectReading(state="birdseye", options=["main", "birdseye"], reachable=True)
        assert poll_item.last_state is None
        poll_db.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_apply_does_not_publish_if_forgotten_during_commit_or_commit_fails(self):
        manager = HASelectManager()
        item = SimpleNamespace(
            id=1, entity_id="select.lens", last_state=None, last_options=None, last_changed=None, last_checked=None
        )

        failing_db = AsyncMock()
        failing_db.commit.side_effect = RuntimeError("db locked")
        with pytest.raises(RuntimeError, match="db locked"):
            await manager._apply(
                failing_db,
                [item],  # type: ignore[list-item]
                {"select.lens": {"state": "main", "attributes": {"options": ["main"]}}},
                {1: 0},
            )
        assert manager.get_reading(1) is None

        forgetting_db = AsyncMock()

        async def forget_on_commit():
            manager.forget(1)

        forgetting_db.commit.side_effect = forget_on_commit
        await manager._apply(
            forgetting_db,
            [item],  # type: ignore[list-item]
            {"select.lens": {"state": "main", "attributes": {"options": ["main"]}}},
            {1: 0},
        )
        assert manager.get_reading(1) is None

    @pytest.mark.asyncio
    async def test_apply_and_record_selection_serialize_commits(self):
        manager = HASelectManager()
        poll_item = SimpleNamespace(
            id=1, entity_id="select.lens", last_state=None, last_options=None, last_changed=None, last_checked=None
        )
        sel_item = SimpleNamespace(
            id=1,
            entity_id="select.lens",
            last_state="main",
            last_options=["main", "birdseye"],
            last_changed=None,
            last_checked=None,
        )
        poll_commit_entered = asyncio.Event()
        release_poll_commit = asyncio.Event()
        record_commit_started = asyncio.Event()

        poll_db = AsyncMock()

        async def slow_poll_commit():
            poll_commit_entered.set()
            await release_poll_commit.wait()

        poll_db.commit.side_effect = slow_poll_commit

        sel_db = AsyncMock()
        sel_db.get.return_value = sel_item

        async def record_commit():
            record_commit_started.set()

        sel_db.commit.side_effect = record_commit

        poll_task = asyncio.create_task(
            manager._apply(
                poll_db,
                [poll_item],  # type: ignore[list-item]
                {"select.lens": {"state": "main", "attributes": {"options": ["main", "birdseye"]}}},
                {1: 0},
            )
        )
        await poll_commit_entered.wait()

        record_task = asyncio.create_task(
            manager.record_selection(sel_db, sel_item, "birdseye", ["main", "birdseye"])  # type: ignore[arg-type]
        )
        await asyncio.sleep(0)
        assert not record_commit_started.is_set()

        release_poll_commit.set()
        await asyncio.gather(poll_task, record_task)
        assert manager.get_reading(1) == SelectReading(state="birdseye", options=["main", "birdseye"], reachable=True)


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
