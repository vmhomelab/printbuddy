"""Bambu monitor-only mode (#88): read status, never write.

A printer kept in cloud mode without Developer Mode refuses every control
command and raises HMS 0500-0500-0001-0007 for each one. Monitor-only is a
per-printer flag; with it set, every MQTT write goes through one gate that
lets only the read-only status requests out, and FTP deletes are refused.

The tests below cover the allowlist, the blocked-write path through the
client's publish gate, and the FTP delete guard -- and, just as much, that a
printer without the flag behaves exactly as before.
"""

import json
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.app.services.bambu_ftp import BambuFTPClient, DeleteResult, delete_file_async
from backend.app.services.bambu_mqtt import (
    MONITOR_ONLY_ALLOWED_COMMANDS,
    BambuMQTTClient,
    KProfileReadError,
    monitor_only_allows,
)

pytestmark = pytest.mark.unit


def _client(monitor_only: bool) -> BambuMQTTClient:
    client = BambuMQTTClient(
        ip_address="192.168.1.100",
        serial_number="MONONLY01",
        access_code="12345678",
        monitor_only=monitor_only,
    )
    client._client = MagicMock()
    client.state.connected = True
    return client


def _sent(client: BambuMQTTClient) -> list[dict]:
    return [json.loads(call.args[1]) for call in client._client.publish.call_args_list]


class TestAllowlist:
    def test_the_allowlist_is_exactly_the_three_read_requests(self):
        assert {
            ("pushing", "pushall"),
            ("pushing", "start"),
            ("info", "get_version"),
        } == MONITOR_ONLY_ALLOWED_COMMANDS

    @pytest.mark.parametrize(
        "payload",
        [
            {"pushing": {"command": "pushall"}},
            {"pushing": {"command": "pushall", "sequence_id": "0"}},
            {"pushing": {"command": "start", "sequence_id": "0"}},
            {"info": {"command": "get_version", "sequence_id": "7"}},
        ],
    )
    def test_read_requests_pass(self, payload):
        assert monitor_only_allows(json.dumps(payload)) is True

    def test_bytes_payloads_are_read_too(self):
        assert monitor_only_allows(json.dumps({"pushing": {"command": "pushall"}}).encode()) is True

    @pytest.mark.parametrize(
        "payload",
        [
            # The writes #88 saw blocked on real printers.
            {"print": {"command": "ams_filament_setting", "ams_id": 255}},  # dev-mode probe
            {"print": {"command": "extrusion_cali_get", "nozzle_diameter": "0.4"}},  # K-profile read
            {"print": {"command": "gcode_line", "param": "G1 Z10"}},  # plate-restore move
            {"print": {"command": "project_file"}},
            {"system": {"command": "ledctrl", "led_node": "chamber_light"}},
            # An allowed command name in the wrong section is not allowed.
            {"print": {"command": "pushall"}},
            {"info": {"command": "pushall"}},
            # A second section smuggled alongside an allowed one.
            {"pushing": {"command": "pushall"}, "print": {"command": "stop"}},
            # No command at all, or not a string.
            {"pushing": {}},
            {"pushing": {"command": ["pushall"]}},
            {"pushing": "pushall"},
            {},
        ],
    )
    def test_everything_else_is_a_write(self, payload):
        assert monitor_only_allows(json.dumps(payload)) is False

    @pytest.mark.parametrize("payload", ["", "not json", "[]", '"pushall"', None, 42, b"\xff\xfe"])
    def test_unreadable_payloads_are_refused(self, payload):
        """Unknown means no: an allowlist that let what it can't parse through
        would not be one."""
        assert monitor_only_allows(payload) is False


class TestBlockedWrites:
    def test_a_write_is_dropped_and_logged(self, caplog):
        client = _client(monitor_only=True)
        with caplog.at_level(logging.WARNING, logger="backend.app.services.bambu_mqtt"):
            assert client.send_gcode("G1 Z10") is False
        client._client.publish.assert_not_called()
        assert "monitor-only: blocked MQTT write print.gcode_line" in caplog.text

    def test_each_blocked_write_logs_its_own_warning(self, caplog):
        client = _client(monitor_only=True)
        with caplog.at_level(logging.WARNING, logger="backend.app.services.bambu_mqtt"):
            client.pause_print()
            client.resume_print()
        blocked = [r for r in caplog.records if "monitor-only: blocked MQTT write" in r.getMessage()]
        assert [r.getMessage().rsplit(" ", 1)[1] for r in blocked] == ["print.pause", "print.resume"]

    @pytest.mark.parametrize(
        "call",
        [
            lambda c: c.stop_print(),
            lambda c: c.pause_print(),
            lambda c: c.set_chamber_light(True),
            lambda c: c.set_bed_temperature(60),
            lambda c: c.ams_control("resume"),
            lambda c: c.clear_hms_errors(),
            lambda c: c.reset_ams_slot(0, 0),
        ],
    )
    def test_commands_report_not_sent(self, call):
        client = _client(monitor_only=True)
        assert call(client) is False
        client._client.publish.assert_not_called()

    def test_read_requests_still_go_out(self):
        client = _client(monitor_only=True)
        client._request_push_all()
        client._request_version()
        assert [next(iter(m)) + "." + next(iter(m.values()))["command"] for m in _sent(client)] == [
            "pushing.pushall",
            "info.get_version",
        ]

    def test_a_print_is_not_started(self):
        client = _client(monitor_only=True)
        with patch.object(client, "_publish", wraps=client._publish) as gate:
            result = client.start_print("Benchy.gcode.3mf", plate_id=1)
        assert result is False
        assert gate.called
        client._client.publish.assert_not_called()
        assert client._own_project_file_key is None

    async def test_k_profile_reads_fail_fast(self):
        client = _client(monitor_only=True)
        with pytest.raises(KProfileReadError, match="monitor-only"):
            await client.get_kprofiles(nozzle_diameter="0.4", timeout=5.0, max_retries=3)
        client._client.publish.assert_not_called()
        assert client._pending_kprofile_requests == {}

    def test_the_raw_bridge_goes_through_the_same_gate(self):
        client = _client(monitor_only=True)
        topic = client.topic_publish
        assert client.publish_raw(topic, json.dumps({"print": {"command": "stop"}})) is False
        client._client.publish.assert_not_called()
        client._client.publish.return_value.rc = 0
        assert client.publish_raw(topic, json.dumps({"pushing": {"command": "pushall"}})) is True

    def test_the_developer_mode_probe_is_never_sent(self):
        client = _client(monitor_only=True)
        client._probe_developer_mode()
        client._client.publish.assert_not_called()
        assert client._dev_mode_probed is True

    def test_the_request_topic_is_not_subscribed(self):
        assert _client(monitor_only=True)._request_topic_supported is False


class TestNormalPrintersAreUnchanged:
    def test_writes_are_sent(self):
        client = _client(monitor_only=False)
        assert client.send_gcode("G28") is True
        assert _sent(client) == [{"print": {"command": "gcode_line", "param": "G28", "sequence_id": "1"}}]

    def test_the_probe_is_still_sent(self):
        client = _client(monitor_only=False)
        client._probe_developer_mode()
        assert _sent(client)[0]["print"]["command"] == "ams_filament_setting"

    def test_monitor_only_defaults_off(self):
        client = BambuMQTTClient(ip_address="192.168.1.100", serial_number="X", access_code="1")
        assert client.monitor_only is False


class TestFtpDeleteGuard:
    def test_the_client_refuses_before_any_ftp_command(self, caplog):
        client = BambuFTPClient("192.168.1.100", "12345678", monitor_only=True)
        client._ftp = MagicMock()
        with caplog.at_level(logging.WARNING, logger="backend.app.services.bambu_ftp"):
            assert client.delete_file("/Benchy.gcode.3mf") is DeleteResult.FAILED
        client._ftp.delete.assert_not_called()
        assert "monitor-only: blocked FTP delete of /Benchy.gcode.3mf" in caplog.text

    def test_a_normal_printer_still_deletes(self):
        client = BambuFTPClient("192.168.1.100", "12345678")
        client._ftp = MagicMock()
        assert client.delete_file("/Benchy.gcode.3mf") is DeleteResult.DELETED
        client._ftp.delete.assert_called_once_with("/Benchy.gcode.3mf")

    async def test_the_async_wrapper_opens_no_connection(self):
        with patch("backend.app.services.bambu_ftp.BambuFTPClient") as ftp_cls:
            result = await delete_file_async("192.168.1.100", "12345678", "/x.3mf", monitor_only=True)
        assert result is DeleteResult.FAILED
        ftp_cls.assert_not_called()

    async def test_the_async_wrapper_passes_the_flag_through_otherwise(self):
        with patch("backend.app.services.bambu_ftp.BambuFTPClient") as ftp_cls:
            ftp_cls.return_value.connect.return_value = True
            ftp_cls.return_value.delete_file.return_value = DeleteResult.DELETED
            result = await delete_file_async("192.168.1.100", "12345678", "/x.3mf")
        assert result is DeleteResult.DELETED
        assert ftp_cls.call_args.kwargs["monitor_only"] is False

    async def test_the_archived_timelapse_stays_on_the_printer(self):
        from backend.app.services.bambu_ftp import delete_archived_timelapse

        with patch("backend.app.services.bambu_ftp.delete_file_async") as delete:
            kept = await delete_archived_timelapse(
                "192.168.1.100", "12345678", "/timelapse/a.mp4", verified=True, monitor_only=True
            )
        assert kept is False
        delete.assert_not_called()


class TestFtpUploadGuard:
    """A monitor-only printer is not written to, and an upload is a write."""

    def test_the_client_refuses_before_any_ftp_command(self, tmp_path, caplog):
        local = tmp_path / "Benchy.gcode.3mf"
        local.write_bytes(b"3mf")
        client = BambuFTPClient("192.168.1.100", "12345678", monitor_only=True)
        client._ftp = MagicMock()
        with caplog.at_level(logging.WARNING, logger="backend.app.services.bambu_ftp"):
            assert client.upload_file(local, "/Benchy.gcode.3mf") is False
        client._ftp.transfercmd.assert_not_called()
        assert "monitor-only: blocked FTP upload of /Benchy.gcode.3mf" in caplog.text
        assert client.last_failure is not None

    async def test_the_async_wrapper_opens_no_connection(self, tmp_path):
        from backend.app.services.bambu_ftp import upload_file_async

        local = tmp_path / "Benchy.gcode.3mf"
        local.write_bytes(b"3mf")
        with patch("backend.app.services.bambu_ftp.BambuFTPClient") as ftp_cls:
            ok = await upload_file_async("192.168.1.100", "12345678", local, "/x.3mf", monitor_only=True)
        assert ok is False
        ftp_cls.assert_not_called()


class TestDiagnosticProbeIsMonitorOnly:
    async def test_the_credential_probe_does_not_write(self):
        from backend.app.services import printer_diagnostic as diag

        seen = {}

        async def fake_test_connection(**kwargs):
            seen.update(kwargs)
            return {"success": True}

        with (
            patch.object(diag, "_check_port", new=AsyncMock(return_value=True)),
            patch.object(diag, "_check_ftps_tls", new=AsyncMock(return_value="ok")),
            patch.object(diag.printer_manager, "test_connection", new=fake_test_connection),
            patch.object(diag.printer_manager, "get_status", return_value=None, create=True),
        ):
            try:
                await diag.run_connection_diagnostic(
                    "192.168.1.100", serial_number="S", access_code="12345678", monitor_only=True
                )
            except Exception:
                # Later checks may need a live printer; only the probe call matters.
                pass
        assert seen.get("bambu_monitor_only") is True
