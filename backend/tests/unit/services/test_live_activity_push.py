"""Live Activities of the Printbuddy app, updated by the server while the app is closed."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.app.services import live_activity_push as la
from backend.app.services.live_activity_push import (
    LiveActivityPush,
    build_content,
    estimated_start,
    state_key,
    valid_relay_url,
)

REG = {
    "printer_id": 1,
    "printer_name": "X1C",
    "activity_token": "ab" * 32,
    "environment": "production",
    "bundle_id": "tech.printbuddy.app",
    "relay_url": "https://relay.example.com/live-activity",
    "labels": {
        "eta_prefix": "fertig",
        "states": {"paused": "Pausiert", "finished": "Fertig", "failed": "Fehlgeschlagen"},
    },
    "time_zone": "Europe/Berlin",
    "hour12": False,
}


def _state(state="RUNNING", progress=40.0, remaining=90, connected=True, job="Benchy.gcode.3mf"):
    return SimpleNamespace(
        connected=connected, state=state, progress=progress, remaining_time=remaining, subtask_name=job, gcode_file=None
    )


def test_state_keys_match_the_app():
    assert state_key(_state("RUNNING")) == "printing"
    assert state_key(_state("PAUSE")) == "paused"
    assert state_key(_state("FINISH")) == "finished"
    assert state_key(_state("FAILED")) == "failed"
    assert state_key(_state("IDLE")) == "idle"
    assert state_key(_state(connected=False)) == "offline"


def test_content_with_finish_time_runs_the_bar_from_the_estimated_start():
    now = 1_765_000_000_000  # 2025-12-06 05:46:40 UTC
    content, eta = build_content(REG, _state(), now)
    assert eta == now + 90 * 60_000
    assert content["title"] == "X1C"
    assert content["subtitle"].startswith("Benchy · fertig ")
    assert content["timerEndDateInMilliseconds"] == eta
    assert content["progress"] == estimated_start(now, eta, 0.4) and content["progress"] > 1


def test_content_when_paused_shows_percentage_and_state():
    content, eta = build_content(REG, _state("PAUSE", progress=53.4), 0)
    assert eta is None
    assert content == {"title": "X1C · 53 %", "subtitle": "Benchy · Pausiert", "progress": 0.53}


def test_relay_urls_must_be_public_https():
    assert valid_relay_url("https://printbuddy-relay.example.workers.dev/la")
    for bad in [
        None,
        "",
        "http://relay.example.com",
        "https://192.168.1.5/x",
        "https://localhost/x",
        "https://nas.local/x",
        "ftp://a.b/c",
        "https://0x7f.0.0.1/x",
        "https://0177.0.0.1/x",
        "https://metadata.google.internal/x",
        "https://relay.ex\u00e4mple.com/x",
    ]:
        assert not valid_relay_url(bad), bad


def test_throttle_state_changes_at_once_routine_updates_spaced():
    push = LiveActivityPush()
    assert push.should_send(1, 1, "printing", 1_000_000, 40, 0)
    push._sent[(1, 1)] = la._Sent("printing", 1_000_000, 40, 0)
    assert not push.should_send(1, 1, "printing", 1_000_000 + 600_000, 41, 30), "too soon"
    assert not push.should_send(1, 1, "printing", 1_000_000 + 60_000, 41, 120), "finish time moved too little"
    assert push.should_send(1, 1, "printing", 1_000_000 + 600_000, 41, 120)
    assert push.should_send(1, 1, "paused", None, 41, 1), "state change goes at once"


@pytest.mark.asyncio
async def test_observe_sends_update_then_end_and_forgets_the_activity(monkeypatch):
    monkeypatch.delenv(la.RELAY_ENV, raising=False)
    push = LiveActivityPush()
    push._by_printer = {1: [(7, REG)]}
    push.remove = AsyncMock()
    client = MagicMock()
    client.post = AsyncMock(return_value=SimpleNamespace(status_code=200, text="ok"))
    push._client = client

    await push.observe(1, _state())
    url, kwargs = client.post.call_args.args[0], client.post.call_args.kwargs
    assert url == REG["relay_url"]
    body = kwargs["json"]
    assert body["event"] == "update" and body["token"] == REG["activity_token"] and body["priority"] == 10
    assert body["bundle_id"] == "tech.printbuddy.app" and "stale_date" in body

    await push.observe(1, _state())  # nothing new
    assert client.post.call_count == 1

    await push.observe(1, _state("FINISH", progress=100, remaining=0))
    body = client.post.call_args.kwargs["json"]
    assert body["event"] == "end" and "dismissal_date" in body
    push.remove.assert_awaited_once_with(7, 1)


@pytest.mark.asyncio
async def test_no_relay_no_request(monkeypatch):
    monkeypatch.delenv(la.RELAY_ENV, raising=False)
    push = LiveActivityPush()
    push._by_printer = {1: [(7, {**REG, "relay_url": None})]}
    client = MagicMock()
    client.post = AsyncMock()
    push._client = client
    await push.observe(1, _state())
    client.post.assert_not_called()


@pytest.mark.asyncio
async def test_server_setting_overrides_the_app_relay(monkeypatch):
    monkeypatch.setenv(la.RELAY_ENV, "https://own-relay.example.org/la")
    push = LiveActivityPush()
    push._by_printer = {1: [(7, REG)]}
    client = MagicMock()
    client.post = AsyncMock(return_value=SimpleNamespace(status_code=200, text="ok"))
    push._client = client
    await push.observe(1, _state())
    assert client.post.call_args.args[0] == "https://own-relay.example.org/la"


@pytest.mark.asyncio
async def test_gone_token_removes_the_activity(monkeypatch):
    monkeypatch.delenv(la.RELAY_ENV, raising=False)
    push = LiveActivityPush()
    push._by_printer = {1: [(7, REG)]}
    push.remove = AsyncMock()
    client = MagicMock()
    client.post = AsyncMock(return_value=SimpleNamespace(status_code=410, text="gone"))
    push._client = client
    await push.observe(1, _state())
    push.remove.assert_awaited_once_with(7, 1)
