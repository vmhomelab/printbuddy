"""Push notifications to the Printbuddy mobile app via Expo's push service."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.services.notification_service import NotificationService

TOKEN = "ExponentPushToken[abcdefghij1234567890]"


def _response(status: int = 200, body: object | None = None):
    response = MagicMock()
    response.status_code = status
    response.json.return_value = body
    response.text = str(body)
    return response


async def _send(response, **kwargs):
    service = NotificationService()
    client = AsyncMock()
    client.post = AsyncMock(return_value=response)
    with patch.object(service, "_get_client", new_callable=AsyncMock, return_value=client):
        result = await service._send_printbuddy_app({"push_token": TOKEN}, "Print finished", "Benchy is done", **kwargs)
    return result, client


@pytest.mark.asyncio
async def test_sends_expo_message_with_event_and_printer():
    (ok, msg), client = await _send(
        _response(200, {"data": {"status": "ok", "id": "ticket"}}), event_type="print_complete", printer_id=3
    )
    assert ok, msg
    url = client.post.call_args.args[0]
    payload = client.post.call_args.kwargs["json"]
    assert url == "https://exp.host/--/api/v2/push/send"
    assert payload["to"] == TOKEN
    assert payload["title"] == "Print finished"
    assert payload["body"] == "Benchy is done"
    assert payload["channelId"] == "print-events"
    assert payload["data"] == {"event_type": "print_complete", "printer_id": 3}
    assert payload["priority"] == "default"


@pytest.mark.asyncio
async def test_failures_get_high_priority():
    (_, _), client = await _send(_response(200, {"data": {"status": "ok"}}), event_type="print_failed")
    assert client.post.call_args.kwargs["json"]["priority"] == "high"


@pytest.mark.asyncio
async def test_list_shaped_ticket_is_accepted():
    (ok, _), _client = await _send(_response(200, {"data": [{"status": "ok"}]}))
    assert ok


@pytest.mark.asyncio
async def test_device_not_registered_explains_what_to_do():
    (ok, msg), _client = await _send(
        _response(200, {"data": {"status": "error", "message": "gone", "details": {"error": "DeviceNotRegistered"}}})
    )
    assert not ok
    assert "no longer accepts notifications" in msg


@pytest.mark.asyncio
async def test_request_level_errors_and_http_errors():
    (ok, msg), _ = await _send(_response(200, {"errors": [{"code": "VALIDATION_ERROR", "message": "bad token"}]}))
    assert not ok and "bad token" in msg
    (ok, msg), _ = await _send(_response(503, {"oops": True}))
    assert not ok and "503" in msg


@pytest.mark.asyncio
async def test_missing_token_does_not_call_out():
    service = NotificationService()
    with patch.object(service, "_get_client", new_callable=AsyncMock) as get_client:
        ok, msg = await service._send_printbuddy_app({}, "t", "m")
    assert not ok and "token" in msg.lower()
    get_client.assert_not_called()


@pytest.mark.asyncio
async def test_dispatch_routes_printbuddy_app_and_passes_printer_id():
    service = NotificationService()
    provider = MagicMock()
    provider.provider_type = "printbuddy_app"
    provider.config = json.dumps({"push_token": TOKEN})
    provider.quiet_hours_enabled = False
    with patch.object(service, "_send_printbuddy_app", new_callable=AsyncMock, return_value=(True, "ok")) as send:
        ok, _ = await service._send_to_provider(provider, "T", "M", event_type="printer_error", printer_id=7)
    assert ok
    send.assert_awaited_once()
    assert send.call_args.kwargs == {
        "event_type": "printer_error",
        "printer_id": 7,
        "photo_name": None,
        "photo_url": None,
    }


@pytest.mark.asyncio
async def test_test_notification_supports_printbuddy_app():
    service = NotificationService()
    with (
        patch.object(service, "_send_printbuddy_app", new_callable=AsyncMock, return_value=(True, "ok")) as send,
        # the bundled sample image lives in static/, which the Docker test image leaves out (.dockerignore)
        patch("backend.app.services.notification_service._load_sample_notification_image", return_value=b"jpeg"),
        patch("backend.app.services.notification_service.save_notification_photo", return_value="test_sample.jpg"),
    ):
        ok, _ = await service.send_test_notification("printbuddy_app", {"push_token": TOKEN})
    assert ok
    # the test notification carries the sample photo, so the app's picture handling can be checked
    assert send.call_args.kwargs == {"event_type": "test", "photo_name": "test_sample.jpg", "photo_url": None}


@pytest.mark.asyncio
async def test_unreachable_push_service_is_explained():
    import httpx

    service = NotificationService()
    client = AsyncMock()
    client.post = AsyncMock(side_effect=httpx.ProxyError("403 Forbidden"))
    with patch.object(service, "_get_client", new_callable=AsyncMock, return_value=client):
        ok, msg = await service._send_printbuddy_app({"push_token": TOKEN}, "t", "m")
    assert not ok
    assert "exp.host" in msg and "403 Forbidden" in msg


@pytest.mark.asyncio
async def test_server_id_from_registration_goes_into_push_data():
    service = NotificationService()
    client = AsyncMock()
    client.post = AsyncMock(return_value=_response(200, {"data": {"status": "ok"}}))
    with patch.object(service, "_get_client", new_callable=AsyncMock, return_value=client):
        ok, _ = await service._send_printbuddy_app(
            {"push_token": TOKEN, "app_server_id": "srv_abc123"}, "Print finished", "Benchy", printer_id=3
        )
    assert ok
    data = client.post.call_args.kwargs["json"]["data"]
    assert data == {"event_type": "printbuddy", "printer_id": 3, "server_id": "srv_abc123"}


@pytest.mark.asyncio
async def test_no_server_id_without_registration_value():
    service = NotificationService()
    client = AsyncMock()
    client.post = AsyncMock(return_value=_response(200, {"data": {"status": "ok"}}))
    with patch.object(service, "_get_client", new_callable=AsyncMock, return_value=client):
        await service._send_printbuddy_app({"push_token": TOKEN}, "t", "m")
    assert "server_id" not in client.post.call_args.kwargs["json"]["data"]


def _client(body=None, status=200):
    client = AsyncMock()
    client.post = AsyncMock(return_value=_response(status, body or {"data": {"status": "ok"}}))
    return client


@pytest.mark.asyncio
async def test_photo_name_goes_into_data_and_turns_on_mutable_content():
    service = NotificationService()
    client = _client()
    with patch.object(service, "_get_client", new_callable=AsyncMock, return_value=client):
        ok, _ = await service._send_printbuddy_app(
            {"push_token": TOKEN},
            "t",
            "m",
            printer_id=2,
            photo_name="print_complete_20261205_101500_" + "a" * 32 + ".jpg",
        )
    assert ok
    payload = client.post.call_args.kwargs["json"]
    assert payload["data"]["photo"].endswith(".jpg") and payload["mutableContent"] is True
    assert "richContent" not in payload, "no absolute address without external_url"


@pytest.mark.asyncio
async def test_android_image_only_with_an_absolute_url_and_retry_without_it_on_400():
    service = NotificationService()
    client = AsyncMock()
    client.post = AsyncMock(
        side_effect=[_response(400, {"errors": [{"message": "bad"}]}), _response(200, {"data": {"status": "ok"}})]
    )
    with patch.object(service, "_get_client", new_callable=AsyncMock, return_value=client):
        ok, _ = await service._send_printbuddy_app(
            {"push_token": TOKEN},
            "t",
            "m",
            photo_name="x.jpg",
            photo_url="https://pb.example.com/api/v1/notifications/photos/x.jpg",
        )
    assert ok and client.post.call_count == 2
    first, second = (c.kwargs["json"] for c in client.post.call_args_list)
    assert first["richContent"] == {"image": "https://pb.example.com/api/v1/notifications/photos/x.jpg"}
    assert "richContent" not in second and second["data"]["photo"] == "x.jpg"


@pytest.mark.asyncio
async def test_no_photo_no_extra_fields():
    service = NotificationService()
    client = _client()
    with patch.object(service, "_get_client", new_callable=AsyncMock, return_value=client):
        await service._send_printbuddy_app({"push_token": TOKEN}, "t", "m")
    payload = client.post.call_args.kwargs["json"]
    assert "mutableContent" not in payload and "photo" not in payload["data"]


@pytest.mark.asyncio
async def test_photo_is_saved_once_per_send_and_not_given_to_devices_with_photo_off():
    service = NotificationService()
    cache: dict = {}
    with patch("backend.app.services.notification_service.save_notification_photo", return_value="one.jpg") as save:
        first = await service._get_or_save_photo_name(b"jpeg", "print_complete", cache)
        second = await service._get_or_save_photo_name(b"jpeg", "print_complete", cache)
        off = await service._get_or_save_photo_name(None, "print_complete", cache)
    assert first == second == "one.jpg" and save.call_count == 1
    assert off is None, "a device with attach_photo off must not get the name an earlier device cached"


@pytest.mark.asyncio
async def test_photo_url_needs_external_url():
    service = NotificationService()
    db = AsyncMock()
    with patch(
        "backend.app.api.routes.settings.get_setting", new_callable=AsyncMock, return_value="https://pb.example.com/"
    ):
        assert await service._app_photo_url(db, "x.jpg") == "https://pb.example.com/api/v1/notifications/photos/x.jpg"
    with patch("backend.app.api.routes.settings.get_setting", new_callable=AsyncMock, return_value=""):
        assert await service._app_photo_url(db, "x.jpg") is None
    assert await service._app_photo_url(None, "x.jpg") is None
    assert await service._app_photo_url(db, None) is None


@pytest.mark.asyncio
async def test_sound_per_event_and_printer_wins():
    config = {
        "push_token": TOKEN,
        "sounds": {"print_failed": "error"},
        "printer_sounds": {"3": "bell"},
    }
    service = NotificationService()
    client = AsyncMock()
    client.post = AsyncMock(return_value=_response(200, {"data": {"status": "ok"}}))
    with patch.object(service, "_get_client", new_callable=AsyncMock, return_value=client):
        await service._send_printbuddy_app(config, "t", "m", event_type="print_failed", printer_id=4)
        failed = client.post.call_args.kwargs["json"]
        await service._send_printbuddy_app(config, "t", "m", event_type="print_failed", printer_id=3)
        printer = client.post.call_args.kwargs["json"]
        await service._send_printbuddy_app(config, "t", "m", event_type="print_complete", printer_id=4)
        other = client.post.call_args.kwargs["json"]
    assert (failed["sound"], failed["channelId"]) == ("error.wav", "print-events-error")
    assert (printer["sound"], printer["channelId"]) == ("bell.wav", "print-events-bell")
    assert (other["sound"], other["channelId"]) == ("default", "print-events")


def test_unsafe_sound_ids_fall_back_to_default():
    assert NotificationService._app_sound({"sounds": {"print_complete": "../x"}}, "print_complete", None) == "default"
    assert NotificationService._app_sound({"sounds": "oops"}, "print_complete", None) == "default"
