"""#89: Moonraker printers drive the layer timelapse.

Only the Bambu client fired ``on_layer_change``, so the layer timelapse of a
Snapmaker U1 started a session that never got a frame.
"""

from unittest.mock import MagicMock

from backend.app.services.printer_providers.moonraker import (
    MoonrakerPrinterClient,
    create_moonraker_client,
)


def _client(callback):
    return MoonrakerPrinterClient("http://u1:7125", on_layer_change=callback)


def _tick(client, *, state="RUNNING", layer=0, total=0, progress=0.0, previous="RUNNING"):
    client.state.state = state
    client.state.layer_num = layer
    client.state.total_layers = total
    client.state.progress = progress
    client._emit_status_callbacks(previous)


def test_reported_layers_fire_once_per_increase():
    cb = MagicMock()
    c = _client(cb)
    _tick(c, layer=1)
    _tick(c, layer=1)
    _tick(c, layer=2)
    _tick(c, layer=2)
    _tick(c, layer=4)
    assert [call.args[0] for call in cb.call_args_list] == [1, 2, 4]


def test_no_event_while_paused_or_idle():
    cb = MagicMock()
    c = _client(cb)
    _tick(c, state="PAUSE", layer=3, previous="PAUSE")
    _tick(c, state="IDLE", layer=3, previous="IDLE")
    cb.assert_not_called()


def test_progress_fallback_with_metadata_layer_count():
    cb = MagicMock()
    c = _client(cb)
    c._current_file_metadata = {"total_layers": 100}
    _tick(c, progress=0.4)  # layer 1
    _tick(c, progress=0.8)  # still layer 1
    _tick(c, progress=1.5)  # layer 2
    _tick(c, progress=100.0)
    assert [call.args[0] for call in cb.call_args_list] == [1, 2, 100]
    assert c.state.layer_num == 0  # the fake layer is never shown to the user


def test_progress_fallback_without_layer_info_uses_one_percent_steps():
    cb = MagicMock()
    c = _client(cb)
    _tick(c, progress=0.2)
    _tick(c, progress=0.9)
    _tick(c, progress=1.0)
    assert [call.args[0] for call in cb.call_args_list] == [1, 2]


def test_zero_progress_without_layers_fires_nothing():
    cb = MagicMock()
    _tick(_client(cb), progress=0.0)
    cb.assert_not_called()


def test_new_print_resets_counter():
    cb = MagicMock()
    c = _client(cb)
    _tick(c, layer=5)
    _tick(c, state="FINISH", layer=5)
    cb.reset_mock()
    c._has_status_sample = True
    _tick(c, state="RUNNING", layer=1, previous="IDLE")
    assert [call.args[0] for call in cb.call_args_list] == [1]


def test_factory_passes_callback_through():
    cb = MagicMock()
    printer = MagicMock(api_url="http://u1:7125", ip_address="u1", auth_token=None, model="Snapmaker U1")
    client = create_moonraker_client(printer, on_layer_change=cb)
    assert client.on_layer_change is cb


def test_no_callback_is_harmless():
    _tick(_client(None), layer=3)
