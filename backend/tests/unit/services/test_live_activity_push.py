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


START = {
    "push_to_start_token": "cd" * 32,
    "environment": "production",
    "bundle_id": "tech.printbuddy.app",
    "relay_url": "https://relay.example.com/live-activity",
    "labels": REG["labels"],
    "time_zone": "Europe/Berlin",
    "hour12": False,
    "printer_names": {"1": "X1C"},
    "attributes": {"name": "ExpoLiveActivity", "progressViewTint": "#2563EB"},
}


@pytest.fixture(autouse=True)
def _no_cover_lookup(monkeypatch):
    """The model picture comes from the printer's cover; these tests have none."""
    monkeypatch.setattr(la, "cover_png", AsyncMock(return_value=None))
    monkeypatch.setattr(la, "PICTURE_RETRY_DELAYS_S", (0,))


def _push_with_starter(monkeypatch, regs=None):
    monkeypatch.delenv(la.RELAY_ENV, raising=False)
    push = LiveActivityPush()
    # no cover is looked for here: the start does not wait for a picture
    push._ensure_picture = lambda printer_id, state: push._picture_jobs.__setitem__(printer_id, la.job_name(state))
    push._by_printer = {1: regs or []}
    push._starters = [(7, START)]
    push.remove = AsyncMock()
    push.remove_starter = AsyncMock()
    client = MagicMock()
    client.post = AsyncMock(return_value=SimpleNamespace(status_code=200, text="ok"))
    push._client = client
    return push, client


@pytest.mark.asyncio
async def test_print_start_starts_the_activity_with_the_push_to_start_token(monkeypatch):
    push, client = _push_with_starter(monkeypatch)
    await push.observe(1, _state("IDLE", progress=0, remaining=0))
    client.post.assert_not_called()

    await push.observe(1, _state("RUNNING", progress=1, remaining=90))
    assert client.post.call_count == 1
    body = client.post.call_args.kwargs["json"]
    assert body["event"] == "start" and body["priority"] == 10
    assert body["token"] == START["push_to_start_token"]
    assert body["bundle_id"] == "tech.printbuddy.app"
    assert body["attributes_type"] == "LiveActivityAttributes"
    assert body["attributes"] == {"name": "ExpoLiveActivity", "progressViewTint": "#2563EB"}
    assert body["content_state"]["title"] == "X1C"
    assert body["content_state"]["timerEndDateInMilliseconds"] > 0
    assert body["alert"]["title"] == "X1C" and body["alert"]["body"]
    assert "dismissal_date" not in body


@pytest.mark.asyncio
async def test_start_is_sent_once_per_print(monkeypatch):
    push, client = _push_with_starter(monkeypatch)
    await push.observe(1, _state("IDLE", progress=0, remaining=0))
    await push.observe(1, _state("PREPARE", progress=0, remaining=0))
    await push.observe(1, _state("RUNNING", progress=2, remaining=90))
    await push.observe(1, _state("RUNNING", progress=30, remaining=60))
    assert [c.kwargs["json"]["event"] for c in client.post.call_args_list] == ["start"]

    await push.observe(1, _state("FINISH", progress=100, remaining=0))
    await push.observe(1, _state("RUNNING", progress=1, remaining=90))
    assert [c.kwargs["json"]["event"] for c in client.post.call_args_list] == ["start", "start"]


@pytest.mark.asyncio
async def test_no_start_for_idle_busy_flaps_without_a_print(monkeypatch):
    """Prusa reports BUSY (-> PREPARE) while loading filament; that is not a print."""
    push, client = _push_with_starter(monkeypatch)
    for _ in range(3):
        await push.observe(1, _state("IDLE", progress=0, remaining=0))
        await push.observe(1, _state("PREPARE", progress=0, remaining=0))
    await push.observe(1, _state("IDLE", progress=0, remaining=0))
    client.post.assert_not_called()

    # a real print afterwards still starts exactly once, even though the last state was PREPARE
    await push.observe(1, _state("PREPARE", progress=0, remaining=0))
    await push.observe(1, _state("RUNNING", progress=1, remaining=90))
    assert [c.kwargs["json"]["event"] for c in client.post.call_args_list] == ["start"]


@pytest.mark.asyncio
async def test_no_start_when_the_app_already_runs_an_activity(monkeypatch):
    push, client = _push_with_starter(monkeypatch, regs=[(7, REG)])
    await push.observe(1, _state("IDLE", progress=0, remaining=0))
    await push.observe(1, _state("RUNNING", progress=1, remaining=90))
    events = [c.kwargs["json"]["event"] for c in client.post.call_args_list]
    assert "start" not in events


@pytest.mark.asyncio
async def test_no_start_for_a_print_already_running_when_the_server_boots(monkeypatch):
    """A swiped-away activity must not come back after a server restart."""
    push, client = _push_with_starter(monkeypatch)
    await push.observe(1, _state("RUNNING", progress=40, remaining=60))
    await push.observe(1, _state("RUNNING", progress=41, remaining=59))
    client.post.assert_not_called()


@pytest.mark.asyncio
async def test_no_start_for_offline_printers_or_without_token(monkeypatch):
    push, client = _push_with_starter(monkeypatch)
    await push.observe(1, _state("IDLE", progress=0, remaining=0))
    await push.observe(1, _state("RUNNING", connected=False))
    client.post.assert_not_called()

    push._starters = []
    await push.observe(1, _state("RUNNING", progress=1, remaining=90))
    client.post.assert_not_called()


@pytest.mark.asyncio
async def test_gone_push_to_start_token_is_forgotten(monkeypatch):
    push, client = _push_with_starter(monkeypatch)
    client.post.return_value = SimpleNamespace(status_code=410, text="gone")
    await push.observe(1, _state("IDLE", progress=0, remaining=0))
    await push.observe(1, _state("RUNNING", progress=1, remaining=90))
    push.remove_starter.assert_awaited_once_with(7)


@pytest.mark.asyncio
async def test_start_without_a_relay_sends_nothing(monkeypatch):
    push, client = _push_with_starter(monkeypatch)
    push._starters = [(7, {**START, "relay_url": None})]
    await push.observe(1, _state("IDLE", progress=0, remaining=0))
    await push.observe(1, _state("RUNNING", progress=1, remaining=90))
    client.post.assert_not_called()


@pytest.mark.asyncio
async def test_printer_id_placeholder_is_filled_in_the_attributes(monkeypatch):
    push, client = _push_with_starter(monkeypatch)
    push._starters = [
        (
            7,
            {
                **START,
                "attributes": {
                    "name": "printbuddy:{printer_id}",
                    "deepLinkUrl": "printbuddy://printers/{printer_id}",
                    "padding": 4,
                },
            },
        )
    ]
    await push.observe(1, _state("IDLE", progress=0, remaining=0))
    await push.observe(1, _state("RUNNING", progress=1, remaining=90))
    attrs = client.post.call_args.kwargs["json"]["attributes"]
    assert attrs == {"name": "printbuddy:1", "deepLinkUrl": "printbuddy://printers/1", "padding": 4}


@pytest.mark.asyncio
async def test_start_decision_and_relay_answer_are_logged(monkeypatch, caplog):
    push, _client = _push_with_starter(monkeypatch)
    with caplog.at_level("INFO", logger=la.logger.name):
        await push.observe(1, _state("IDLE", progress=0, remaining=0))
        await push.observe(1, _state("RUNNING", progress=1, remaining=90))
    text = " | ".join(r.getMessage() for r in caplog.records)
    assert "printer 1 went idle -> printing; phones with a start token: 1, already with an activity: 0" in text
    assert "Live Activity start for printer 1: relay answered HTTP 200" in text


@pytest.mark.asyncio
async def test_start_without_relay_is_not_reported_as_sent(monkeypatch, caplog):
    push, client = _push_with_starter(monkeypatch)
    push._starters = [(7, {**START, "relay_url": None})]
    with caplog.at_level("INFO", logger=la.logger.name):
        await push.observe(1, _state("IDLE", progress=0, remaining=0))
        await push.observe(1, _state("RUNNING", progress=1, remaining=90))
    client.post.assert_not_called()
    text = " | ".join(r.getMessage() for r in caplog.records)
    assert "not sent: no relay address" in text and "relay answered" not in text


@pytest.mark.asyncio
async def test_a_gone_start_token_answer_is_logged(monkeypatch, caplog):
    push, client = _push_with_starter(monkeypatch)
    client.post.return_value = SimpleNamespace(status_code=410, text="gone")
    with caplog.at_level("INFO", logger=la.logger.name):
        await push.observe(1, _state("IDLE", progress=0, remaining=0))
        await push.observe(1, _state("RUNNING", progress=1, remaining=90))
    assert any("relay answered HTTP 410" in r.getMessage() for r in caplog.records)


def test_progress_alone_moves_the_lock_screen_percentage_even_when_the_finish_time_holds():
    """The percentage on the lock screen is read off the timeline when iOS redraws; only an update redraws it."""
    push = LiveActivityPush()
    eta = 1_000_000_000
    push._sent[(1, 1)] = la._Sent("printing", eta, 10, 0)
    assert not push.should_send(1, 1, "printing", eta, 11, 120), "one percent is not worth a push"
    assert not push.should_send(1, 1, "printing", eta + 30_000, 14, 30), "too soon after the last one"
    assert push.should_send(1, 1, "printing", eta, 12, 120), "finish time unchanged, progress moved"
    assert push.should_send(1, 1, "printing", eta + 10_000, 40, 3600)


@pytest.mark.asyncio
async def test_a_running_print_gets_routine_updates_as_progress_advances(monkeypatch):
    push, client = _push_with_starter(monkeypatch, regs=[(7, REG)])
    await push.observe(1, _state("RUNNING", progress=10, remaining=90))
    first = client.post.call_count
    await push.observe(1, _state("RUNNING", progress=10.5, remaining=90))
    assert client.post.call_count == first, "nothing new"
    push._sent[(7, 1)].at -= 120  # time passes
    await push.observe(1, _state("RUNNING", progress=13, remaining=90))
    body = client.post.call_args.kwargs["json"]
    assert client.post.call_count == first + 1
    assert body["event"] == "update" and body["priority"] == 5


@pytest.mark.asyncio
async def test_an_update_and_the_end_are_logged_with_the_relay_answer(monkeypatch, caplog):
    push, _client = _push_with_starter(monkeypatch, regs=[(7, REG)])
    with caplog.at_level("INFO", logger=la.logger.name):
        await push.observe(1, _state("RUNNING", progress=10, remaining=90))
        await push.observe(1, _state("FINISH", progress=100, remaining=0))
    text = " | ".join(r.getMessage() for r in caplog.records)
    assert "Live Activity update for printer 1: relay answered HTTP 200" in text
    assert "Live Activity end for printer 1: relay answered HTTP 200" in text


def test_unnamed_registrations_include_the_placeholder_of_older_apps():
    assert la._unnamed("")
    assert la._unnamed(None)
    assert la._unnamed("#8")
    assert not la._unnamed("P1S Werkstatt")
    assert not la._unnamed("#8 Prusa")


@pytest.mark.asyncio
async def test_printer_name_comes_from_the_database_and_is_cached(monkeypatch):
    push = LiveActivityPush()
    calls = []

    class _Result:
        def scalar_one_or_none(self):
            return "Kantengriff P1S"

    class _Db:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def execute(self, _query):
            calls.append(1)
            return _Result()

    monkeypatch.setattr("backend.app.core.database.async_session", lambda: _Db())
    assert await push._printer_name(8) == "Kantengriff P1S"
    assert await push._printer_name(8) == "Kantengriff P1S"
    assert len(calls) == 1
    push.invalidate()
    assert await push._printer_name(8) == "Kantengriff P1S"
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_start_waits_for_the_finish_time_so_the_activity_runs_on_its_own(monkeypatch):
    push, client = _push_with_starter(monkeypatch)
    await push.observe(1, _state("IDLE", progress=0, remaining=0))
    # the first frames of a print have no remaining time yet: a start now would sit at "0 %" on the lock screen
    await push.observe(1, _state("RUNNING", progress=0, remaining=0))
    await push.observe(1, _state("RUNNING", progress=1, remaining=0))
    client.post.assert_not_called()

    await push.observe(1, _state("RUNNING", progress=2, remaining=170))
    assert [c.kwargs["json"]["event"] for c in client.post.call_args_list] == ["start"]
    assert client.post.call_args.kwargs["json"]["content_state"]["timerEndDateInMilliseconds"] > 0

    await push.observe(1, _state("RUNNING", progress=3, remaining=168))
    assert [c.kwargs["json"]["event"] for c in client.post.call_args_list] == ["start"]


@pytest.mark.asyncio
async def test_start_goes_out_without_a_finish_time_after_the_wait(monkeypatch):
    push, client = _push_with_starter(monkeypatch)
    await push.observe(1, _state("IDLE", progress=0, remaining=0))
    await push.observe(1, _state("RUNNING", progress=0, remaining=0))
    client.post.assert_not_called()
    push._pending_start[1] -= la.START_WAIT_S + 1
    await push.observe(1, _state("RUNNING", progress=4, remaining=0))
    assert [c.kwargs["json"]["event"] for c in client.post.call_args_list] == ["start"]


@pytest.mark.asyncio
async def test_a_print_that_ends_before_its_finish_time_is_known_starts_nothing(monkeypatch):
    push, client = _push_with_starter(monkeypatch)
    await push.observe(1, _state("IDLE", progress=0, remaining=0))
    await push.observe(1, _state("RUNNING", progress=0, remaining=0))
    await push.observe(1, _state("IDLE", progress=0, remaining=0))
    await push.observe(1, _state("RUNNING", progress=0, remaining=90))
    # the second print is a new transition: it starts once, the first one left nothing pending
    assert [c.kwargs["json"]["event"] for c in client.post.call_args_list] == ["start"]


# ---- model picture inside the push ----


def _noisy_png(size: int = 512) -> bytes:
    """A plate-sized picture that compresses badly: the worst case for the push size."""
    import io
    import os

    from PIL import Image

    image = Image.frombytes("RGB", (size, size), os.urandom(size * size * 3))
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def test_the_picture_is_shrunk_to_fit_the_push():
    import base64

    from backend.app.services.live_activity_picture import MAX_PICTURE_B64, shrink_to_b64

    text = shrink_to_b64(_noisy_png())
    assert text is not None and len(text) <= MAX_PICTURE_B64
    assert base64.b64decode(text)[:2] == b"\xff\xd8"  # a JPEG
    assert shrink_to_b64(b"not a picture") is None


def test_content_carries_the_picture_only_while_a_print_is_active():
    now = 1_700_000_000_000
    content, _ = build_content(REG, _state("RUNNING", progress=10, remaining=60), now, "QUJD")
    assert content["imageName"] == "b64:QUJD"
    content, _ = build_content(REG, _state("FINISH", progress=100, remaining=0), now, "QUJD")
    assert "imageName" not in content
    content, _ = build_content(REG, _state("RUNNING", progress=10, remaining=60), now)
    assert "imageName" not in content


@pytest.mark.asyncio
async def test_start_push_with_the_picture_stays_under_the_apns_limit(monkeypatch):
    import json

    from backend.app.services.live_activity_picture import shrink_to_b64

    push, client = _push_with_starter(monkeypatch)
    await push.observe(1, _state("IDLE", progress=0, remaining=0))
    push._pictures[1] = ("Benchy", shrink_to_b64(_noisy_png()))
    await push.observe(1, _state("RUNNING", progress=1, remaining=90))
    body = client.post.call_args.kwargs["json"]
    assert body["event"] == "start"
    assert body["content_state"]["imageName"].startswith("b64:")
    assert len(json.dumps(body)) <= la.MAX_PUSH_BYTES


@pytest.mark.asyncio
async def test_a_picture_that_makes_the_push_too_large_is_left_out(monkeypatch):
    push, client = _push_with_starter(monkeypatch)
    await push.observe(1, _state("IDLE", progress=0, remaining=0))
    push._pictures[1] = ("Benchy", "A" * 5000)
    await push.observe(1, _state("RUNNING", progress=1, remaining=90))
    assert "imageName" not in client.post.call_args.kwargs["json"]["content_state"]


@pytest.mark.asyncio
async def test_payload_too_large_from_apns_is_retried_without_the_picture(monkeypatch):
    import copy

    push, client = _push_with_starter(monkeypatch)
    sent = []
    answers = [
        SimpleNamespace(status_code=502, text='{"error":"PayloadTooLarge"}'),
        SimpleNamespace(status_code=200, text="ok"),
    ]

    async def post(url, json):
        sent.append(copy.deepcopy(json))
        return answers[len(sent) - 1]

    client.post = post
    await push.observe(1, _state("IDLE", progress=0, remaining=0))
    push._pictures[1] = ("Benchy", "A" * 1200)
    await push.observe(1, _state("RUNNING", progress=1, remaining=90))
    first, second = sent
    assert "imageName" in first["content_state"] and "imageName" not in second["content_state"]


@pytest.mark.asyncio
async def test_the_start_waits_for_the_picture_but_not_for_ever(monkeypatch):
    import asyncio

    monkeypatch.delenv(la.RELAY_ENV, raising=False)
    cover = _noisy_png(200)
    gate = asyncio.Event()

    async def slow_cover(_printer_id):
        await gate.wait()
        return cover

    monkeypatch.setattr(la, "cover_png", slow_cover)
    push = LiveActivityPush()
    push._by_printer = {1: []}
    push._starters = [(7, START)]
    push.remove_starter = AsyncMock()
    client = MagicMock()
    client.post = AsyncMock(return_value=SimpleNamespace(status_code=200, text="ok"))
    push._client = client

    await push.observe(1, _state("IDLE", progress=0, remaining=0))
    await push.observe(1, _state("RUNNING", progress=1, remaining=90))
    client.post.assert_not_called()  # finish time known, picture still on its way

    gate.set()
    await asyncio.sleep(0.05)
    await push.observe(1, _state("RUNNING", progress=2, remaining=89))
    assert client.post.call_count == 1
    assert client.post.call_args.kwargs["json"]["content_state"]["imageName"].startswith("b64:")

    # a printer whose cover never comes: after the grace period the start goes out without it
    push2 = LiveActivityPush()
    push2._by_printer = {1: []}
    push2._starters = [(7, START)]
    push2._client = client
    client.post.reset_mock()
    gate.clear()
    await push2.observe(1, _state("IDLE", progress=0, remaining=0))
    await push2.observe(1, _state("RUNNING", progress=1, remaining=90))
    client.post.assert_not_called()
    push2._pending_start[1] -= la.START_PICTURE_WAIT_S + 1
    await push2.observe(1, _state("RUNNING", progress=2, remaining=89))
    assert client.post.call_count == 1
    assert "imageName" not in client.post.call_args.kwargs["json"]["content_state"]
    push2._forget_picture(1)


@pytest.mark.asyncio
async def test_the_cover_is_looked_for_again_until_it_is_on_disk(monkeypatch):
    monkeypatch.setattr(la, "PICTURE_RETRY_DELAYS_S", (0, 0, 0))
    cover = _noisy_png(200)
    answers = [None, None, cover]
    calls = []

    async def cover_png(_printer_id):
        calls.append(1)
        return answers.pop(0)

    monkeypatch.setattr(la, "cover_png", cover_png)
    push = LiveActivityPush()
    push._picture_jobs[1] = "Benchy"
    await push._load_picture(1, "Benchy")
    assert len(calls) == 3
    assert push._pictures[1][0] == "Benchy"


@pytest.mark.asyncio
async def test_a_picture_that_arrives_late_lets_the_next_update_through(monkeypatch):
    monkeypatch.setattr(la, "cover_png", AsyncMock(return_value=_noisy_png(200)))
    push = LiveActivityPush()
    push._picture_jobs[1] = "Benchy"
    push._sent[(7, 1)] = la._Sent("printing", None, 2, 0.0)
    push._sent[(7, 2)] = la._Sent("printing", None, 2, 0.0)
    await push._load_picture(1, "Benchy")
    assert (7, 1) not in push._sent and (7, 2) in push._sent  # only that printer's


@pytest.mark.asyncio
async def test_a_print_that_ended_stops_the_search(monkeypatch):
    cover_png = AsyncMock(return_value=None)
    monkeypatch.setattr(la, "cover_png", cover_png)
    monkeypatch.setattr(la, "PICTURE_RETRY_DELAYS_S", (0, 0))
    push = LiveActivityPush()
    push._picture_jobs[1] = "Other print"  # the printer moved on
    await push._load_picture(1, "Benchy")
    cover_png.assert_not_awaited()


def test_reset_sent_by_printer_and_provider():
    push = LiveActivityPush()
    push._sent[(7, 1)] = la._Sent("printing", None, 2, 0.0)
    push._sent[(8, 1)] = la._Sent("printing", None, 2, 0.0)
    push.reset_sent(1, 7)
    assert list(push._sent) == [(8, 1)]
    push.reset_sent(1)
    assert not push._sent
