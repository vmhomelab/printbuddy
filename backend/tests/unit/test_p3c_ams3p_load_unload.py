"""Load and unload on the P3C's AMS 3P (#90, upstream #3737).

Tested upstream by the reporter on a P3C (firmware 01.01.00.00) over MQTT:

- The load/unload routes refused the AMS 3P's tray ids 37-43, which only the
  AMS 3H's 28-36 passed.
- The MQTT client refused to load an AMS 3P slot, after Bambu Studio's
  CanAutoFeed. The printer does accept the load and asks for a hand feed.

Printbuddy has no "Unload all" (the H3C's #3531) on either rack AMS, so that
part of the upstream change is not ported here.
"""

import copy
import json
from unittest.mock import MagicMock

from backend.app.services.bambu_mqtt import BambuMQTTClient
from backend.app.utils.tray_ids import is_rack_tray_id
from backend.tests.unit.test_p3c_ams3p import FRAME


def _client(model: str = "P3C", frame: dict | None = None) -> BambuMQTTClient:
    client = BambuMQTTClient(ip_address="10.0.0.1", serial_number=model, access_code="c", model=model)
    client._process_message({"print": copy.deepcopy(frame if frame is not None else FRAME)})
    client._client = MagicMock()
    client.state.connected = True
    return client


def _sent(client: BambuMQTTClient) -> dict:
    return json.loads(client._client.publish.call_args[0][1])["print"]


class TestLoadAndUnload:
    def test_a_slot_loads_and_the_printer_asks_for_the_hand_feed(self):
        client = _client()

        assert client.ams_load_filament(41) is True

        sent = _sent(client)
        assert (sent["command"], sent["ams_id"], sent["target"], sent["slot_id"]) == ("ams_change_filament", 33, 33, 4)
        assert client.state.pending_tray_target == 41

    def test_a_slot_without_a_spool_is_not_loaded(self):
        client = _client()

        assert client.ams_load_filament(42) is False  # slot 6: no filament set
        client._client.publish.assert_not_called()

    def test_an_external_input_is_not_loaded(self):
        client = _client()

        assert client.ams_load_filament(249) is False
        client._client.publish.assert_not_called()

    def test_a_named_slot_unloads_through_its_feeder(self):
        client = _client()

        assert client.ams_unload_filament(38) is True

        sent = _sent(client)
        assert (sent["ams_id"], sent["target"], sent["slot_id"]) == (33, 255, 254)

    def test_an_unnamed_unload_takes_the_slot_on_the_toolhead(self):
        client = _client()
        assert client.state.tray_now == 41

        assert client.ams_unload_filament() is True

        sent = _sent(client)
        assert (sent["ams_id"], sent["target"], sent["slot_id"]) == (33, 255, 255 - 4)

    def test_a_tray_that_is_no_rack_slot_is_not_unloaded(self):
        client = _client()

        assert client.ams_unload_filament(2) is False
        client._client.publish.assert_not_called()

    def test_an_ams3p_slot_names_nothing_on_an_h3c(self):
        h3c_frame = {
            "command": "push_status",
            "ams": {
                "tray_now": "4",
                "ams": [{"id": "32", "info": "140001006", "tray": FRAME["ams"]["ams"][0]["tray"]}],
            },
        }
        client = _client("H3C", h3c_frame)

        assert client.ams_load_filament(41) is False
        assert client.ams_unload_filament(41) is False
        client._client.publish.assert_not_called()

    def test_the_ams3h_still_loads_through_unit_32(self):
        h3c_frame = {
            "command": "push_status",
            "ams": {
                "tray_now": "255",
                "ams": [{"id": "32", "info": "140001006", "tray": FRAME["ams"]["ams"][0]["tray"]}],
            },
        }
        client = _client("H3C", h3c_frame)

        assert client.ams_load_filament(30) is True

        sent = _sent(client)
        assert (sent["ams_id"], sent["target"], sent["slot_id"]) == (32, 32, 2)


class TestTrayIds:
    def test_both_rack_ranges_are_rack_trays(self):
        assert [t for t in range(256) if is_rack_tray_id(t)] == list(range(28, 44))
        assert is_rack_tray_id("37") is False
        assert is_rack_tray_id(True) is False
