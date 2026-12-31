"""Opt-in wall-clock timestamps for external RTSP live streams.

``_stream_rtsp`` feeds a live, video-only (``-an``) RTSP/RTSPS source into
ffmpeg's default constant-frame-rate MJPEG output (``-r <fps>``). Unlike the
built-in printer path in ``camera_profiles.py``, it has no printer model to
look up, so relayed Bambu feeds (such as a P2S or H3C behind go2rtc) and IP
cameras with broken RTP timestamps can freeze on frame 1 (non-advancing RTP
timestamps) or flood thousands of duplicate JPEGs (large forward PTS jumps).

Healthy and bursty TCP RTSP streams should retain their original RTP timing,
so ``-use_wallclock_as_timestamps 1`` is opt-in per printer, mirroring Home
Assistant's Generic Camera option and ``camera_profiles.py``'s P2S profile.
"""

import pytest

from backend.app.api.routes.camera import _external_fanout_key
from backend.app.schemas.printer import PrinterCreate, PrinterUpdate
from backend.app.services.external_camera import _capture_rtsp_frame, _stream_rtsp, generate_mjpeg_stream
from backend.tests._fixtures.external_camera import fake_ffmpeg, spawn_spy

CAMERA = "rtsp://admin:hunter2@192.168.1.50:554/live"


async def _stream_argv(*, use_wallclock_timestamps: bool = False) -> tuple[str, ...]:
    with fake_ffmpeg(), spawn_spy(returncode=None) as spawn:
        [frame async for frame in _stream_rtsp(CAMERA, fps=5, use_wallclock_timestamps=use_wallclock_timestamps)]
    return spawn.await_args.args


async def _capture_argv() -> tuple[str, ...]:
    with fake_ffmpeg(), spawn_spy() as spawn:
        await _capture_rtsp_frame(CAMERA, timeout=5)
    return spawn.await_args.args


class TestExternalRtspWallclockTimestamps:
    @pytest.mark.asyncio
    async def test_off_by_default_preserves_rtp_timestamps(self):
        argv = await _stream_argv()
        assert "-use_wallclock_as_timestamps" not in argv

    @pytest.mark.asyncio
    async def test_enabled_passes_flag_as_adjacent_input_option(self):
        argv = await _stream_argv(use_wallclock_timestamps=True)
        assert "-use_wallclock_as_timestamps" in argv, f"missing flag in {argv!r}"
        idx = argv.index("-use_wallclock_as_timestamps")
        assert argv[idx + 1] == "1", f"expected '1' after flag in {argv!r}"
        assert idx + 1 < argv.index("-i"), f"flag must appear before -i in {argv!r}"

    @pytest.mark.asyncio
    async def test_generate_mjpeg_stream_forwards_flag_to_rtsp(self):
        with fake_ffmpeg(), spawn_spy(returncode=None) as spawn:
            [frame async for frame in generate_mjpeg_stream(CAMERA, "rtsp", fps=5, use_wallclock_timestamps=True)]
        argv = spawn.await_args.args
        idx = argv.index("-use_wallclock_as_timestamps")
        assert argv[idx + 1] == "1"
        assert idx + 1 < argv.index("-i")

    @pytest.mark.asyncio
    async def test_one_shot_capture_does_not_add_wallclock_flag(self):
        argv = await _capture_argv()
        assert "-use_wallclock_as_timestamps" not in argv

    def test_fanout_key_changes_when_toggled_for_rtsp_only(self):
        off_rtsp = _external_fanout_key(1, CAMERA, "rtsp", use_wallclock_timestamps=False)
        on_rtsp = _external_fanout_key(1, CAMERA, "rtsp", use_wallclock_timestamps=True)
        assert off_rtsp != on_rtsp
        assert _external_fanout_key(1, CAMERA, "rtsp") == off_rtsp
        # Non-RTSP cameras never pass the flag, so the broadcaster key stays identical.
        off_mjpeg = _external_fanout_key(1, "http://cam/mjpeg", "mjpeg", use_wallclock_timestamps=False)
        on_mjpeg = _external_fanout_key(1, "http://cam/mjpeg", "mjpeg", use_wallclock_timestamps=True)
        assert off_mjpeg == on_mjpeg

    def test_schema_defaults_false_and_update_ignores_null(self):
        created = PrinterCreate(
            name="H3C", serial_number="00M09A000000001", ip_address="192.168.1.50", access_code="12345678"
        )
        assert created.external_camera_use_wallclock_timestamps is False
        patch = PrinterUpdate.model_validate({"external_camera_use_wallclock_timestamps": None})
        assert "external_camera_use_wallclock_timestamps" not in patch.model_dump(exclude_unset=True)
        enabled = PrinterUpdate.model_validate({"external_camera_use_wallclock_timestamps": True})
        assert enabled.external_camera_use_wallclock_timestamps is True
