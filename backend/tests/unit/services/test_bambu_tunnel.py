"""Unit tests for Bambu TCP port 6000 internal-storage 3MF downloads."""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
import socket
import ssl
import struct
import threading
import zipfile
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from fastapi import HTTPException

import backend.app.api.routes.printers as printers_mod
from backend.app.services import bambu_tunnel as tunnel_mod
from backend.app.services.bambu_tunnel import (
    CMD_FILE_DOWNLOAD,
    CMD_LIST_INFO,
    CMD_MEDIA_ABILITY,
    MAGIC_CTRL,
    MAGIC_LOGIN,
    MTYPE_CTRL_JSON,
    MTYPE_CTRL_SETUP,
    RESULT_CONTINUE,
    RESULT_NOT_FOUND,
    RESULT_OK,
    RESULT_UNSUPPORTED,
    BambuTunnelClient,
    TunnelCapability,
    TunnelDownloadUnsupportedError,
    TunnelError,
    TunnelTransientError,
    _parse_ability_reply,
    _sanitize_internal_path,
    _split_json_and_binary,
    clear_tunnel_capability_cache,
    download_internal_3mf_async,
    find_internal_3mf_async,
    get_cached_tunnel_capability,
    supports_tunnel_media,
)
from backend.app.services.print_storage import (
    internal_download_candidates,
    internal_remote_path_from_url,
)

pytestmark = pytest.mark.unit


def _make_self_signed_cert(tmp_path: Path) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "cert.pem"
    key_path = tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


def _make_3mf_bytes(
    *,
    plate_png: bytes = b"\x89PNG\r\n\x1a\nplate-1-cover",
    top_png: bytes = b"\x89PNG\r\n\x1a\ntop-1-cover",
    pick_png: bytes = b"\x89PNG\r\n\x1a\npick-1-mask",
) -> bytes:
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("Metadata/plate_1.png", plate_png)
        zf.writestr("Metadata/top_1.png", top_png)
        zf.writestr("Metadata/pick_1.png", pick_png)
    return buf.getvalue()


class _MockTunnelServer:
    """Minimal local TLS server speaking the Bambu TCP 6000 framed protocol."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        access_code: str = "12345678",
        ability_reply: dict[str, Any] | None = None,
        files: dict[str, bytes] | None = None,
        download_result_override: int | None = None,
        corrupt_md5: bool = False,
        omit_md5: bool = False,
        chunk_size: int = 16,
        send_mem_param_frame: bool = False,
    ) -> None:
        self.access_code = access_code
        self.ability_reply = (
            ability_reply
            if ability_reply is not None
            else {
                "allow_internal_model_download": True,
                "api_version": 3,
                "storage": ["emmc", "udisk"],
                "upload_storage": ["emmc", "udisk"],
            }
        )
        self.files: dict[str, bytes] = dict(files or {})
        self.download_result_override = download_result_override
        self.corrupt_md5 = corrupt_md5
        self.omit_md5 = omit_md5
        self.chunk_size = chunk_size
        self.send_mem_param_frame = send_mem_param_frame
        self.connections = 0
        self.commands: list[tuple[int, dict[str, Any]]] = []

        cert_path, key_path = _make_self_signed_cert(tmp_path)
        self._ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._ssl_ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))

        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(5)
        self._sock.settimeout(0.2)
        self.port = self._sock.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=3.0)

    def __enter__(self) -> _MockTunnelServer:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    @staticmethod
    def _recv_exact(conn: ssl.SSLSocket, length: int) -> bytes:
        buf = bytearray()
        while len(buf) < length:
            chunk = conn.recv(length - len(buf))
            if not chunk:
                raise EOFError()
            buf.extend(chunk)
        return bytes(buf)

    @staticmethod
    def _send_frame(conn: ssl.SSLSocket, magic: int, seq: int, payload: bytes) -> None:
        conn.sendall(struct.pack("<IIII", len(payload), magic, seq, 0) + payload)

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                raw, _addr = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            self.connections += 1
            threading.Thread(target=self._handle_conn, args=(raw,), daemon=True).start()

    def _handle_conn(self, raw: socket.socket) -> None:
        conn: ssl.SSLSocket | None = None
        try:
            conn = self._ssl_ctx.wrap_socket(raw, server_side=True)
            conn.settimeout(5.0)
            while not self._stop.is_set():
                try:
                    header = self._recv_exact(conn, 16)
                except (EOFError, TimeoutError, OSError):
                    break
                plen, magic, seq, _ = struct.unpack("<IIII", header)
                payload = self._recv_exact(conn, plen) if plen else b""

                if magic == MAGIC_LOGIN:
                    code = payload[8:16].rstrip(b"\x00").decode("ascii", errors="ignore")
                    if code != self.access_code:
                        break
                    self._send_frame(conn, 0x0001013F, 0, b"")
                    continue

                if magic != MAGIC_CTRL:
                    break

                msg = json.loads(payload.decode("utf-8"))
                if msg.get("mtype") == MTYPE_CTRL_SETUP:
                    resp = {"mtype": MTYPE_CTRL_SETUP, "sequence": 0, "result": RESULT_OK, "reply": {}}
                    self._send_frame(conn, MAGIC_CTRL, seq, json.dumps(resp).encode("utf-8"))
                    continue

                cmdtype = int(msg.get("cmdtype", -1))
                cmd_seq = int(msg.get("sequence", 0))
                req = msg.get("req") or {}
                self.commands.append((cmdtype, req))

                if cmdtype == CMD_MEDIA_ABILITY:
                    resp = {
                        "mtype": MTYPE_CTRL_JSON,
                        "cmdtype": CMD_MEDIA_ABILITY,
                        "sequence": cmd_seq,
                        "result": RESULT_OK,
                        "reply": self.ability_reply,
                    }
                    self._send_frame(conn, MAGIC_CTRL, seq, json.dumps(resp).encode("utf-8"))
                elif cmdtype == CMD_LIST_INFO:
                    entries = [
                        {"name": p.rsplit("/", 1)[-1], "path": p, "size": len(data)} for p, data in self.files.items()
                    ]
                    resp = {
                        "mtype": MTYPE_CTRL_JSON,
                        "cmdtype": CMD_LIST_INFO,
                        "sequence": cmd_seq,
                        "result": RESULT_OK,
                        "reply": {"file_lists": entries},
                    }
                    self._send_frame(conn, MAGIC_CTRL, seq, json.dumps(resp).encode("utf-8"))
                elif cmdtype == CMD_FILE_DOWNLOAD:
                    path = req.get("path", "")
                    if self.download_result_override is not None:
                        resp = {
                            "mtype": MTYPE_CTRL_JSON,
                            "cmdtype": CMD_FILE_DOWNLOAD,
                            "sequence": cmd_seq,
                            "result": self.download_result_override,
                            "reply": None,
                        }
                        self._send_frame(conn, MAGIC_CTRL, seq, json.dumps(resp).encode("utf-8"))
                        continue

                    data = self.files.get(path)
                    if data is None:
                        resp = {
                            "mtype": MTYPE_CTRL_JSON,
                            "cmdtype": CMD_FILE_DOWNLOAD,
                            "sequence": cmd_seq,
                            "result": RESULT_NOT_FOUND,
                            "reply": {"file": path},
                        }
                        self._send_frame(conn, MAGIC_CTRL, seq, json.dumps(resp).encode("utf-8"))
                        continue

                    if self.send_mem_param_frame:
                        meta_resp = {
                            "mtype": MTYPE_CTRL_JSON,
                            "cmdtype": CMD_FILE_DOWNLOAD,
                            "sequence": cmd_seq,
                            "result": RESULT_CONTINUE,
                            "reply": {"mem_dl_param_size": 4, "total": len(data)},
                        }
                        self._send_frame(conn, MAGIC_CTRL, seq, json.dumps(meta_resp).encode("utf-8") + b"\n\nNOISE")

                    digest = hashlib.md5(data, usedforsecurity=False).hexdigest()
                    if self.corrupt_md5:
                        digest = "0" * 32

                    total = len(data)
                    offset = 0
                    while offset < total:
                        chunk = data[offset : offset + self.chunk_size]
                        is_last = offset + len(chunk) >= total
                        reply_body: dict[str, Any] = {
                            "offset": offset,
                            "size": len(chunk),
                            "total": total,
                        }
                        if is_last and not self.omit_md5:
                            reply_body["file_md5"] = digest
                        frame_json = {
                            "mtype": MTYPE_CTRL_JSON,
                            "cmdtype": CMD_FILE_DOWNLOAD,
                            "sequence": cmd_seq,
                            "result": RESULT_OK if is_last else RESULT_CONTINUE,
                            "reply": reply_body,
                        }
                        frame = json.dumps(frame_json).encode("utf-8") + b"\n\n" + chunk
                        self._send_frame(conn, MAGIC_CTRL, seq, frame)
                        offset += len(chunk)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except OSError:
                    pass
            try:
                raw.close()
            except OSError:
                pass


class TestModelGateAndWireHelpers:
    @pytest.mark.parametrize(
        "model",
        [
            "H3C",
            "H2D",
            "H2DPRO",
            "H2C",
            "H2S",
            "P2S",
            "P3C",
            "X2D",
            "N6",
            "N7",
            "N10",
            "N11",
            "O1C",
            "O1C2",
            "O1D",
            "O1E",
            "O1S",
            "O2D",
        ],
    )
    def test_gen2_emmc_models_are_eligible_for_tunnel_probe(self, model: str):
        assert supports_tunnel_media(model) is True

    @pytest.mark.parametrize(
        "model",
        ["A1", "A1MINI", "P1P", "P1S", "N1", "N2S", "C11", "C12", "X1", "X1C", "X1E", "BL-P001", "C13", None, ""],
    )
    def test_gen1_chamber_and_unknown_models_never_touch_port_6000(self, model: str | None):
        assert supports_tunnel_media(model) is False

    def test_split_json_and_binary_handles_escaped_braces_and_separators(self):
        raw = b'{"reply":{"name":"a}b\\"c"},"result":0}\n\nPK\x03\x04payload'
        obj, binary = _split_json_and_binary(raw)
        assert obj == {"reply": {"name": 'a}b"c'}, "result": 0}
        assert binary == b"PK\x03\x04payload"

        raw_crlf = b'{"result":1}\r\n\r\nCHUNK'
        obj2, binary2 = _split_json_and_binary(raw_crlf)
        assert obj2 == {"result": 1}
        assert binary2 == b"CHUNK"

    def test_parse_ability_reply_extracts_storages_and_download_flag(self):
        cap = _parse_ability_reply(
            {
                "allow_internal_model_download": True,
                "storage": ["emmc", "udisk"],
                "upload_storage": ["emmc", "udisk"],
            }
        )
        assert cap.supported is True
        assert cap.storages == ("emmc", "udisk")
        assert cap.allow_internal_model_download is True
        assert cap.can_download_internal_models is True

        denied = _parse_ability_reply({"allow_internal_model_download": False, "storage": ["emmc"]})
        assert denied.can_download_internal_models is False


class TestInternalStorageUrlHelpers:
    def test_resolves_emmc_and_userdata_urls(self):
        assert (
            internal_remote_path_from_url("brtc://emmc/S3_super_slim.gcode.3mf")
            == "/userdata/model/history/S3_super_slim.gcode.3mf"
        )
        assert (
            internal_remote_path_from_url("file:///userdata/model/history/Cube.gcode.3mf")
            == "/userdata/model/history/Cube.gcode.3mf"
        )

    @pytest.mark.parametrize(
        "url",
        [
            "ftp://Cube.gcode.3mf",
            "https://example.com/Cube.gcode.3mf",
            "brtc://udisk/Cube.gcode.3mf",
            "brtc:///emmc/Cube.gcode.3mf",
            "brtc://emmc/Cube.gcode.3mf/",
            "brtc://emmc/../Cube.gcode.3mf",
            "brtc://emmc/sub\ndir/Cube.gcode.3mf",
            "brtc://emmc/plate_1.gcode",
            "file:///userdata/Cube.3mf/",
            "file:///userdata/model/history/../secret.3mf",
            "file:///userdata/model\\evil.3mf",
            "file:///media/usb0/Cube.gcode.3mf",
            None,
        ],
    )
    def test_rejects_non_internal_or_unsafe_urls(self, url: str | None):
        assert internal_remote_path_from_url(url) is None

    def test_sanitize_internal_path_rejects_trailing_slash(self):
        assert _sanitize_internal_path("/userdata/model/history/Cube.3mf/") is None
        assert _sanitize_internal_path("/userdata/model/history/Cube.3mf") == "/userdata/model/history/Cube.3mf"
        assert _sanitize_internal_path("/userdata/ .Cube.3mf") == "/userdata/ .Cube.3mf"
        assert _sanitize_internal_path("/userdata/.Cube.3mf") is None

    def test_internal_download_candidates_honors_url_scheme(self):
        assert internal_download_candidates("ftp://Cube.gcode.3mf", ["Cube.gcode.3mf"]) == ([], [])
        assert internal_download_candidates("file:///media/usb0/Cube.gcode.3mf", ["Cube.gcode.3mf"]) == ([], [])
        assert internal_download_candidates("http://example.com/Cube.gcode.3mf", ["Cube.gcode.3mf"]) == ([], [])
        assert internal_download_candidates("brtc://emmc/plate_1.gcode", ["plate_1.gcode.3mf"]) == ([], [])
        assert internal_download_candidates("brtc://udisk/Cube.gcode.3mf", ["Cube.gcode.3mf"]) == ([], [])
        assert internal_download_candidates("brtc:///emmc/Cube.gcode.3mf", ["Cube.gcode.3mf"]) == ([], [])
        assert internal_download_candidates("brtc://emmc/Cube.gcode.3mf/", ["Cube.gcode.3mf"]) == ([], [])
        assert internal_download_candidates("file:///userdata/Cube.3mf/", ["Cube.3mf"]) == ([], [])
        assert internal_download_candidates("brtc://emmc/../Cube.gcode.3mf", ["Cube.gcode.3mf"]) == ([], [])
        assert internal_download_candidates("file:///userdata/model/history/../evil.3mf", ["evil.3mf"]) == ([], [])
        assert internal_download_candidates("brtc://emmc/S3.gcode.3mf", ["other.3mf"]) == (["S3.gcode.3mf"], [])
        assert internal_download_candidates("file:///userdata/project_file.gcode.3mf", ["other.3mf"]) == (
            [],
            ["/userdata/project_file.gcode.3mf"],
        )
        assert internal_download_candidates(None, ["a.gcode.3mf", "../evil.3mf", "a.gcode.3mf", "b.gcode"]) == (
            ["a.gcode.3mf"],
            [],
        )


class TestMockTunnelClientAndAsyncApi:
    @pytest.mark.asyncio
    async def test_downloads_multi_chunk_3mf_directly_and_verifies_md5(self, tmp_path: Path):
        payload = _make_3mf_bytes()
        remote = "/userdata/model/history/S3_super_slim.gcode.3mf"
        out = tmp_path / "downloaded.gcode.3mf"

        with (
            _MockTunnelServer(tmp_path, files={remote: payload}, send_mem_param_frame=True) as srv,
            patch.object(tunnel_mod, "TUNNEL_PORT", srv.port),
            patch.object(
                tunnel_mod,
                "BambuTunnelClient",
                lambda ip, ac, **kw: BambuTunnelClient(ip, ac, port=srv.port, **kw),
            ),
        ):
            hit = await download_internal_3mf_async(
                "127.0.0.1",
                "12345678",
                ["S3_super_slim.gcode.3mf"],
                out,
                remote_paths=[remote],
                printer_model="H3C",
            )

        assert hit == remote
        assert out.read_bytes() == payload
        assert [c[0] for c in srv.commands] == [CMD_MEDIA_ABILITY, CMD_FILE_DOWNLOAD]

    @pytest.mark.asyncio
    async def test_falls_back_to_list_info_when_direct_name_differs_by_case_or_spaces(self, tmp_path: Path):
        payload = _make_3mf_bytes()
        remote = "/userdata/model/history/My Model Plate 1.gcode.3mf"
        out = tmp_path / "downloaded.gcode.3mf"

        with (
            _MockTunnelServer(tmp_path, files={remote: payload}) as srv,
            patch.object(
                tunnel_mod,
                "BambuTunnelClient",
                lambda ip, ac, **kw: BambuTunnelClient(ip, ac, port=srv.port, **kw),
            ),
        ):
            hit = await download_internal_3mf_async(
                "127.0.0.1",
                "12345678",
                ["my_model_plate_1.gcode.3mf"],
                out,
                printer_model="H3C",
            )

        assert hit == remote
        assert out.read_bytes() == payload
        assert [c[0] for c in srv.commands] == [
            CMD_MEDIA_ABILITY,
            CMD_FILE_DOWNLOAD,
            CMD_LIST_INFO,
            CMD_FILE_DOWNLOAD,
        ]

    @pytest.mark.asyncio
    async def test_caches_negative_capability_when_firmware_returns_result_2(self, tmp_path: Path):
        out = tmp_path / "out.gcode.3mf"
        ability_without_flag = {"api_version": 2, "storage": ["emmc", "udisk"]}

        with (
            _MockTunnelServer(
                tmp_path,
                ability_reply=ability_without_flag,
                download_result_override=RESULT_UNSUPPORTED,
            ) as srv,
            patch.object(
                tunnel_mod,
                "BambuTunnelClient",
                lambda ip, ac, **kw: BambuTunnelClient(ip, ac, port=srv.port, **kw),
            ),
        ):
            first = await download_internal_3mf_async(
                "127.0.0.1", "12345678", ["Benchy.gcode.3mf"], out, printer_model="H2C"
            )
            second = await download_internal_3mf_async(
                "127.0.0.1", "12345678", ["Benchy.gcode.3mf"], out, printer_model="H2C"
            )

        assert first is None
        assert second is None
        assert srv.connections == 1
        cap = get_cached_tunnel_capability("127.0.0.1")
        assert cap is not None and cap.allow_internal_model_download is False
        assert not out.exists()

    @pytest.mark.asyncio
    async def test_skips_download_when_ability_explicitly_forbids_it(self, tmp_path: Path):
        out = tmp_path / "out.gcode.3mf"

        with (
            _MockTunnelServer(
                tmp_path,
                ability_reply={"allow_internal_model_download": False, "storage": ["emmc"]},
            ) as srv,
            patch.object(
                tunnel_mod,
                "BambuTunnelClient",
                lambda ip, ac, **kw: BambuTunnelClient(ip, ac, port=srv.port, **kw),
            ),
        ):
            hit = await download_internal_3mf_async(
                "127.0.0.1", "12345678", ["Benchy.gcode.3mf"], out, printer_model="H2C"
            )

        assert hit is None
        assert [c[0] for c in srv.commands] == [CMD_MEDIA_ABILITY]

    @pytest.mark.asyncio
    async def test_md5_mismatch_rejects_file_and_cleans_temp(self, tmp_path: Path):
        payload = _make_3mf_bytes()
        remote = "/userdata/model/history/Corrupt.gcode.3mf"
        out = tmp_path / "corrupt.gcode.3mf"

        with (
            _MockTunnelServer(tmp_path, files={remote: payload}, corrupt_md5=True) as srv,
            patch.object(
                tunnel_mod,
                "BambuTunnelClient",
                lambda ip, ac, **kw: BambuTunnelClient(ip, ac, port=srv.port, **kw),
            ),
        ):
            hit = await download_internal_3mf_async(
                "127.0.0.1", "12345678", ["Corrupt.gcode.3mf"], out, printer_model="H3C"
            )

        assert hit is None
        assert not out.exists()
        assert list(tmp_path.glob(".tunnel_*")) == []

    @pytest.mark.asyncio
    async def test_find_internal_3mf_requires_explicit_allow_flag(self, tmp_path: Path):
        remote = "/userdata/model/history/S3.gcode.3mf"
        payload = _make_3mf_bytes()

        with (
            _MockTunnelServer(
                tmp_path,
                ability_reply={"api_version": 2, "storage": ["emmc"]},  # no allow_internal_model_download
                files={remote: payload},
            ) as srv_without_flag,
            patch.object(
                tunnel_mod,
                "BambuTunnelClient",
                lambda ip, ac, **kw: BambuTunnelClient(ip, ac, port=srv_without_flag.port, **kw),
            ),
        ):
            assert await find_internal_3mf_async("127.0.0.1", "12345678", ["S3.gcode.3mf"], printer_model="H2C") is None

        clear_tunnel_capability_cache()

        with (
            _MockTunnelServer(tmp_path, files={remote: payload}) as srv_with_flag,
            patch.object(
                tunnel_mod,
                "BambuTunnelClient",
                lambda ip, ac, **kw: BambuTunnelClient(ip, ac, port=srv_with_flag.port, **kw),
            ),
        ):
            found = await find_internal_3mf_async("127.0.0.1", "12345678", ["S3.gcode.3mf"], printer_model="H3C")
            assert found == remote

    @pytest.mark.asyncio
    async def test_chamber_camera_model_never_connects(self, tmp_path: Path):
        with patch.object(tunnel_mod, "BambuTunnelClient") as client_cls:
            hit = await download_internal_3mf_async(
                "127.0.0.1", "12345678", ["Model.gcode.3mf"], tmp_path / "x.3mf", printer_model="P1S"
            )
            assert hit is None
            client_cls.assert_not_called()

    @pytest.mark.asyncio
    async def test_explicit_remote_path_does_not_substitute_history_copy_when_missing(self, tmp_path: Path):
        history_payload = _make_3mf_bytes(plate_png=b"\x89PNG\r\n\x1a\nhistory-copy")
        explicit_path = "/userdata/project_file.gcode.3mf"
        history_path = "/userdata/model/history/project_file.gcode.3mf"
        out = tmp_path / "out.gcode.3mf"

        with (
            _MockTunnelServer(tmp_path, files={history_path: history_payload}) as srv,
            patch.object(
                tunnel_mod,
                "BambuTunnelClient",
                lambda ip, ac, **kw: BambuTunnelClient(ip, ac, port=srv.port, **kw),
            ),
        ):
            found = await find_internal_3mf_async(
                "127.0.0.1",
                "12345678",
                ["project_file.gcode.3mf"],
                remote_paths=[explicit_path],
                printer_model="H3C",
            )
            hit = await download_internal_3mf_async(
                "127.0.0.1",
                "12345678",
                ["project_file.gcode.3mf"],
                out,
                remote_paths=[explicit_path],
                printer_model="H3C",
            )

        assert found is None
        assert hit is None
        assert not out.exists()

    @pytest.mark.asyncio
    async def test_transient_timeout_does_not_poison_firmware_capability_cache(self, tmp_path: Path):
        fake_client = MagicMock()
        fake_client.connect.side_effect = TimeoutError("transient stall")

        with patch.object(tunnel_mod, "BambuTunnelClient", return_value=fake_client):
            hit = await download_internal_3mf_async(
                "127.0.0.1", "12345678", ["Benchy.gcode.3mf"], tmp_path / "x.3mf", printer_model="H3C"
            )

        assert hit is None
        assert get_cached_tunnel_capability("127.0.0.1") is None
        assert tunnel_mod._in_transient_backoff("127.0.0.1") is True

    @pytest.mark.asyncio
    async def test_explicit_remote_path_takes_precedence_over_inferred_history_path(self, tmp_path: Path):
        explicit_payload = _make_3mf_bytes(plate_png=b"\x89PNG\r\n\x1a\nexplicit-dispatch")
        history_payload = _make_3mf_bytes(plate_png=b"\x89PNG\r\n\x1a\nhistory-copy")
        explicit_path = "/userdata/project_file.gcode.3mf"
        history_path = "/userdata/model/history/project_file.gcode.3mf"
        out = tmp_path / "out.gcode.3mf"

        # Put history_path FIRST in dict insertion order so listing returns it first.
        files = {history_path: history_payload, explicit_path: explicit_payload}

        with (
            _MockTunnelServer(tmp_path, files=files) as srv,
            patch.object(
                tunnel_mod,
                "BambuTunnelClient",
                lambda ip, ac, **kw: BambuTunnelClient(ip, ac, port=srv.port, **kw),
            ),
        ):
            found = await find_internal_3mf_async(
                "127.0.0.1",
                "12345678",
                ["project_file.gcode.3mf"],
                remote_paths=[explicit_path],
                printer_model="H3C",
            )
            hit = await download_internal_3mf_async(
                "127.0.0.1",
                "12345678",
                ["project_file.gcode.3mf"],
                out,
                remote_paths=[explicit_path],
                printer_model="H3C",
            )

        assert found == explicit_path
        assert hit == explicit_path
        assert out.read_bytes() == explicit_payload

    @pytest.mark.asyncio
    async def test_ambiguous_normalized_listing_match_is_rejected(self, tmp_path: Path):
        p1 = _make_3mf_bytes(plate_png=b"\x89PNG\r\n\x1a\nfirst")
        p2 = _make_3mf_bytes(plate_png=b"\x89PNG\r\n\x1a\nsecond")
        files = {
            "/userdata/model/history/My Model.3mf": p1,
            "/userdata/model/history/my_model.3mf": p2,
        }
        out = tmp_path / "ambig.3mf"

        with (
            _MockTunnelServer(tmp_path, files=files) as srv,
            patch.object(
                tunnel_mod,
                "BambuTunnelClient",
                lambda ip, ac, **kw: BambuTunnelClient(ip, ac, port=srv.port, **kw),
            ),
        ):
            hit = await download_internal_3mf_async("127.0.0.1", "12345678", ["My_Model.3mf"], out, printer_model="H3C")

        assert hit is None
        assert not out.exists()

    @pytest.mark.asyncio
    async def test_non_zip_payload_is_rejected_before_publish(self, tmp_path: Path):
        remote = "/userdata/model/history/CorruptZip.gcode.3mf"
        out = tmp_path / "corrupt_zip.3mf"

        with (
            _MockTunnelServer(tmp_path, files={remote: b"not-a-valid-zip-file"}) as srv,
            patch.object(
                tunnel_mod,
                "BambuTunnelClient",
                lambda ip, ac, **kw: BambuTunnelClient(ip, ac, port=srv.port, **kw),
            ),
        ):
            hit = await download_internal_3mf_async(
                "127.0.0.1", "12345678", ["CorruptZip.gcode.3mf"], out, printer_model="H3C"
            )

        assert hit is None
        assert not out.exists()
        assert list(tmp_path.glob(".tunnel_*")) == []

    @pytest.mark.asyncio
    async def test_duplicate_exact_basename_across_paths_is_rejected(self, tmp_path: Path):
        p1 = _make_3mf_bytes(plate_png=b"\x89PNG\r\n\x1a\nfirst")
        p2 = _make_3mf_bytes(plate_png=b"\x89PNG\r\n\x1a\nsecond")
        files = {
            "/userdata/model/a/Cube.3mf": p1,
            "/userdata/model/b/Cube.3mf": p2,
        }
        out = tmp_path / "dup.3mf"

        with (
            _MockTunnelServer(tmp_path, files=files) as srv,
            patch.object(
                tunnel_mod,
                "BambuTunnelClient",
                lambda ip, ac, **kw: BambuTunnelClient(ip, ac, port=srv.port, **kw),
            ),
        ):
            hit = await download_internal_3mf_async("127.0.0.1", "12345678", ["Cube.3mf"], out, printer_model="H3C")

        assert hit is None
        assert not out.exists()

    @pytest.mark.asyncio
    async def test_confirmed_download_proof_survives_subsequent_file_miss(self, tmp_path: Path):
        payload = _make_3mf_bytes()
        remote = "/userdata/model/history/A.gcode.3mf"
        out_a = tmp_path / "a.3mf"
        out_b = tmp_path / "b.3mf"

        with (
            _MockTunnelServer(
                tmp_path,
                ability_reply={"api_version": 2, "storage": ["emmc"]},  # omits allow_internal_model_download
                files={remote: payload},
            ) as srv,
            patch.object(
                tunnel_mod,
                "BambuTunnelClient",
                lambda ip, ac, **kw: BambuTunnelClient(ip, ac, port=srv.port, **kw),
            ),
        ):
            assert (
                await download_internal_3mf_async("127.0.0.1", "12345678", ["A.gcode.3mf"], out_a, printer_model="H3C")
                == remote
            )
            assert (
                await download_internal_3mf_async(
                    "127.0.0.1", "12345678", ["Missing.gcode.3mf"], out_b, printer_model="H3C"
                )
                is None
            )
            cap = get_cached_tunnel_capability("127.0.0.1")
            assert cap is not None and cap.allow_internal_model_download is True
            assert (
                await find_internal_3mf_async("127.0.0.1", "12345678", ["A.gcode.3mf"], printer_model="H3C") == remote
            )


class TestCoverRouteTcp6000Integration:
    @pytest.fixture(autouse=True)
    def _clear_cover_state(self):
        printers_mod._cover_cache.clear()
        printers_mod._cover_404_cache.clear()
        printers_mod._cover_inflight.clear()
        yield
        printers_mod._cover_cache.clear()
        printers_mod._cover_404_cache.clear()
        printers_mod._cover_inflight.clear()

    @pytest.mark.asyncio
    async def test_stickless_h3c_emmc_cover_downloads_over_tcp6000_without_ftps(self, tmp_path: Path):
        cover_png = b"\x89PNG\r\n\x1a\nh3c-plate-1"
        payload = _make_3mf_bytes(plate_png=cover_png)
        printer = SimpleNamespace(id=2, ip_address="172.16.23.67", access_code="12345678", model="H3C", name="H3C")
        state = SimpleNamespace(
            current_project_url="brtc://emmc/S3_super_slim.gcode.3mf",
            sdcard=False,
            sdcard_reported=True,
        )
        registered: list[tuple[int, str, Path]] = []
        ftp_mock = AsyncMock(return_value=None)

        async def _fake_tunnel(ip, code, names, local_path, **kwargs):
            assert names == ["S3_super_slim.gcode.3mf"]
            assert kwargs["remote_paths"] == []
            local_path.parent.mkdir(parents=True, exist_ok=True)
            local_path.write_bytes(payload)
            return "/userdata/model/history/S3_super_slim.gcode.3mf"

        with (
            patch.object(printers_mod.settings, "archive_dir", tmp_path / "archive"),
            patch.object(printers_mod.printer_manager, "get_status", MagicMock(return_value=state)),
            patch.object(printers_mod, "get_cached_3mf", MagicMock(return_value=None)),
            patch.object(
                printers_mod,
                "cache_3mf_download",
                lambda pid, name, path: registered.append((pid, name, path)),
            ),
            patch.object(printers_mod, "download_file_try_paths_async", new=ftp_mock),
            patch.object(printers_mod, "download_internal_3mf_async", side_effect=_fake_tunnel),
            patch("backend.app.main.try_recover_fallback_archive", new=AsyncMock(return_value=False)),
        ):
            img = await printers_mod._produce_cover_image(
                printer, 2, "S3_super_slim", None, "default", 1, ("S3_super_slim", "default")
            )

        assert img == cover_png
        ftp_mock.assert_not_awaited()
        assert [name for _, name, _ in registered] == ["S3_super_slim.gcode.3mf"]
        assert printers_mod._cover_cache[2][("S3_super_slim", "default")] == cover_png

    @pytest.mark.asyncio
    async def test_h3c_with_usb_falls_back_to_tcp6000_after_ftps_probe_miss(self, tmp_path: Path):
        top_png = b"\x89PNG\r\n\x1a\nh3c-top-1"
        payload = _make_3mf_bytes(top_png=top_png)
        printer = SimpleNamespace(id=2, ip_address="172.16.23.67", access_code="12345678", model="H3C", name="H3C")
        state = SimpleNamespace(
            current_project_url="brtc://emmc/S3_super_slim-gen.gcode.3mf",
            sdcard=True,
            sdcard_reported=True,
        )
        ftp_mock = AsyncMock(return_value=None)

        async def _fake_tunnel(ip, code, names, local_path, **kwargs):
            local_path.parent.mkdir(parents=True, exist_ok=True)
            local_path.write_bytes(payload)
            return "/userdata/model/history/S3_super_slim-gen.gcode.3mf"

        with (
            patch.object(printers_mod.settings, "archive_dir", tmp_path / "archive"),
            patch.object(printers_mod.printer_manager, "get_status", MagicMock(return_value=state)),
            patch.object(printers_mod, "get_cached_3mf", MagicMock(return_value=None)),
            patch.object(printers_mod, "cache_3mf_download", MagicMock()),
            patch.object(printers_mod, "download_file_try_paths_async", new=ftp_mock),
            patch.object(printers_mod, "download_internal_3mf_async", side_effect=_fake_tunnel),
            patch("backend.app.main.try_recover_fallback_archive", new=AsyncMock(return_value=False)),
        ):
            img = await printers_mod._produce_cover_image(
                printer, 2, "S3_super_slim-gen", "top", "top", 1, ("S3_super_slim-gen", "top")
            )

        assert img == top_png
        ftp_mock.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_emmc_cover_still_caches_404_when_tcp6000_unavailable(self, tmp_path: Path):
        printer = SimpleNamespace(id=2, ip_address="172.16.23.67", access_code="12345678", model="H2C", name="H2C")
        state = SimpleNamespace(
            current_project_url="brtc://emmc/Benchy.gcode.3mf",
            sdcard=False,
            sdcard_reported=True,
        )

        with (
            patch.object(printers_mod.settings, "archive_dir", tmp_path / "archive"),
            patch.object(printers_mod.printer_manager, "get_status", MagicMock(return_value=state)),
            patch.object(printers_mod, "get_cached_3mf", MagicMock(return_value=None)),
            patch.object(printers_mod, "download_file_try_paths_async", new=AsyncMock(return_value=None)),
            patch.object(printers_mod, "download_internal_3mf_async", new=AsyncMock(return_value=None)),
            pytest.raises(HTTPException) as exc,
        ):
            await printers_mod._produce_cover_image(printer, 2, "Benchy", None, "default", 1, ("Benchy", "default"))

        assert exc.value.status_code == 404
        assert ("Benchy", "default") in printers_mod._cover_404_cache[2]

    @pytest.mark.asyncio
    async def test_emmc_cover_tries_tunnel_even_when_ftps_probe_raises(self, tmp_path: Path):
        cover_png = b"\x89PNG\r\n\x1a\nh3c-after-ftps-error"
        payload = _make_3mf_bytes(plate_png=cover_png)
        printer = SimpleNamespace(id=2, ip_address="172.16.23.67", access_code="12345678", model="H3C", name="H3C")
        state = SimpleNamespace(
            current_project_url="brtc://emmc/S3_super_slim.gcode.3mf",
            sdcard=True,
            sdcard_reported=True,
        )

        async def _fake_tunnel(ip, code, names, local_path, **kwargs):
            local_path.parent.mkdir(parents=True, exist_ok=True)
            local_path.write_bytes(payload)
            return "/userdata/model/history/S3_super_slim.gcode.3mf"

        with (
            patch.object(printers_mod.settings, "archive_dir", tmp_path / "archive"),
            patch.object(printers_mod.printer_manager, "get_status", MagicMock(return_value=state)),
            patch.object(printers_mod, "get_cached_3mf", MagicMock(return_value=None)),
            patch.object(printers_mod, "cache_3mf_download", MagicMock()),
            patch.object(printers_mod, "download_file_try_paths_async", side_effect=OSError("ftp reset")),
            patch.object(printers_mod, "download_internal_3mf_async", side_effect=_fake_tunnel),
            patch("backend.app.main.try_recover_fallback_archive", new=AsyncMock(return_value=False)),
        ):
            img = await printers_mod._produce_cover_image(
                printer, 2, "S3_super_slim", None, "default", 1, ("S3_super_slim", "default")
            )

        assert img == cover_png

    @pytest.mark.asyncio
    async def test_tunnel_exception_returns_503_without_negative_caching(self, tmp_path: Path):
        printer = SimpleNamespace(id=2, ip_address="172.16.23.67", access_code="12345678", model="H3C", name="H3C")
        state = SimpleNamespace(
            current_project_url="brtc://emmc/S3_super_slim.gcode.3mf",
            sdcard=False,
            sdcard_reported=True,
        )

        with (
            patch.object(printers_mod.settings, "archive_dir", tmp_path / "archive"),
            patch.object(printers_mod.printer_manager, "get_status", MagicMock(return_value=state)),
            patch.object(printers_mod, "get_cached_3mf", MagicMock(return_value=None)),
            patch.object(printers_mod, "download_file_try_paths_async", new=AsyncMock(return_value=None)),
            patch.object(printers_mod, "download_internal_3mf_async", side_effect=RuntimeError("transient error")),
            pytest.raises(HTTPException) as exc,
        ):
            await printers_mod._produce_cover_image(
                printer, 2, "S3_super_slim", None, "default", 1, ("S3_super_slim", "default")
            )

        assert exc.value.status_code == 503
        assert ("S3_super_slim", "default") not in printers_mod._cover_404_cache.get(2, set())

    @pytest.mark.asyncio
    async def test_tunnel_timeout_and_backoff_return_503_without_404_cache(self, tmp_path: Path):
        printer = SimpleNamespace(id=2, ip_address="192.0.2.77", access_code="12345678", model="H3C", name="H3C")
        state = SimpleNamespace(
            current_project_url="brtc://emmc/S3_super_slim.gcode.3mf",
            sdcard=False,
            sdcard_reported=True,
        )

        class _TimeoutClient:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            def connect(self, cancel_event: threading.Event | None = None) -> None:
                raise TimeoutError("connect timed out")

            def close(self) -> None:
                pass

        with (
            patch.object(printers_mod.settings, "archive_dir", tmp_path / "archive"),
            patch.object(printers_mod.printer_manager, "get_status", MagicMock(return_value=state)),
            patch.object(printers_mod, "get_cached_3mf", MagicMock(return_value=None)),
            patch.object(printers_mod, "download_file_try_paths_async", new=AsyncMock(return_value=None)),
            patch.object(tunnel_mod, "BambuTunnelClient", _TimeoutClient),
        ):
            # First call hits real connect timeout -> 503 and enters transient backoff.
            with pytest.raises(HTTPException) as exc1:
                await printers_mod._produce_cover_image(
                    printer, 2, "S3_super_slim", None, "default", 1, ("S3_super_slim", "default")
                )
            assert exc1.value.status_code == 503
            assert ("S3_super_slim", "default") not in printers_mod._cover_404_cache.get(2, set())

            # Second call during active backoff also returns 503 without negative-caching 404.
            with pytest.raises(HTTPException) as exc2:
                await printers_mod._produce_cover_image(
                    printer, 2, "S3_super_slim", None, "default", 1, ("S3_super_slim", "default")
                )
            assert exc2.value.status_code == 503
            assert ("S3_super_slim", "default") not in printers_mod._cover_404_cache.get(2, set())

    @pytest.mark.asyncio
    async def test_corrupt_zip_member_rejected_when_md5_omitted_and_intact_accepted(self, tmp_path: Path):
        import io

        marker = b"\x89PNG\r\n\x1a\nintact-plate-payload"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("Metadata/plate_1.png", marker)
        intact_zip = buf.getvalue()

        corrupt_zip = bytearray(intact_zip)
        idx = corrupt_zip.index(b"intact-plate-payload")
        corrupt_zip[idx] ^= 0xFF
        # Sanity: central directory still opens cleanly, only member read detects CRC error.
        with zipfile.ZipFile(io.BytesIO(bytes(corrupt_zip)), "r"):
            pass

        corrupt_remote = "/userdata/model/history/Corrupt.gcode.3mf"
        intact_remote = "/userdata/model/history/Intact.gcode.3mf"
        with (
            _MockTunnelServer(
                tmp_path,
                files={corrupt_remote: bytes(corrupt_zip), intact_remote: intact_zip},
                omit_md5=True,
                chunk_size=128,
            ) as srv,
            patch.object(
                tunnel_mod,
                "BambuTunnelClient",
                lambda ip, ac, **kw: BambuTunnelClient(ip, ac, port=srv.port, **kw),
            ),
        ):
            corrupt_out = tmp_path / "corrupt.3mf"
            with pytest.raises(TunnelTransientError):
                await download_internal_3mf_async(
                    "127.0.0.1",
                    "12345678",
                    ["Corrupt.gcode.3mf"],
                    corrupt_out,
                    printer_model="H3C",
                    raise_on_transient=True,
                )
            assert not corrupt_out.exists()

            intact_out = tmp_path / "intact.3mf"
            hit = await download_internal_3mf_async(
                "127.0.0.1",
                "12345678",
                ["Intact.gcode.3mf"],
                intact_out,
                printer_model="H3C",
                raise_on_transient=True,
            )
            assert hit == intact_remote
            assert intact_out.read_bytes() == intact_zip

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("exc_cls", "expect_transient"),
        [(ConnectionRefusedError, False), (TimeoutError, True)],
    )
    async def test_queued_callers_recheck_refusal_and_backoff_under_lock(
        self, tmp_path: Path, exc_cls: type[Exception], expect_transient: bool
    ):
        clear_tunnel_capability_cache()
        connect_calls = 0
        started = threading.Event()
        release = threading.Event()

        class _SlowFailClient:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            def connect(self, cancel_event: threading.Event | None = None) -> None:
                nonlocal connect_calls
                connect_calls += 1
                started.set()
                release.wait(timeout=2.0)
                raise exc_cls("boom")

            def close(self) -> None:
                pass

        with patch.object(tunnel_mod, "BambuTunnelClient", _SlowFailClient):
            t1 = asyncio.create_task(
                download_internal_3mf_async(
                    "192.0.2.88",
                    "12345678",
                    ["A.gcode.3mf"],
                    tmp_path / "a.3mf",
                    printer_model="H3C",
                    raise_on_transient=True,
                )
            )
            await asyncio.to_thread(started.wait, 2.0)
            t2 = asyncio.create_task(
                download_internal_3mf_async(
                    "192.0.2.88",
                    "12345678",
                    ["B.gcode.3mf"],
                    tmp_path / "b.3mf",
                    printer_model="H3C",
                    raise_on_transient=True,
                )
            )
            t3 = asyncio.create_task(
                find_internal_3mf_async(
                    "192.0.2.88",
                    "12345678",
                    ["C.gcode.3mf"],
                    printer_model="H3C",
                )
            )
            # Let t2 and t3 queue behind the per-IP lock before t1 finishes.
            await asyncio.sleep(0.05)
            release.set()
            results = await asyncio.gather(t1, t2, t3, return_exceptions=True)

        assert connect_calls == 1
        if expect_transient:
            assert isinstance(results[0], TunnelTransientError)
            assert isinstance(results[1], TunnelTransientError)
            assert results[2] is None
        else:
            assert results == [None, None, None]

    @pytest.mark.asyncio
    async def test_corrupt_zip_member_rejected_even_with_matching_md5(self, tmp_path: Path):
        import io

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("Metadata/plate_1.png", b"\x89PNG\r\n\x1a\ncorrupt-with-md5")
        corrupt_zip = bytearray(buf.getvalue())
        corrupt_zip[corrupt_zip.index(b"corrupt-with-md5")] ^= 0xFF

        remote = "/userdata/model/history/BadMember.gcode.3mf"
        out = tmp_path / "bad.3mf"
        with (
            _MockTunnelServer(tmp_path, files={remote: bytes(corrupt_zip)}, omit_md5=False, chunk_size=128) as srv,
            patch.object(
                tunnel_mod,
                "BambuTunnelClient",
                lambda ip, ac, **kw: BambuTunnelClient(ip, ac, port=srv.port, **kw),
            ),
            pytest.raises(TunnelTransientError),
        ):
            await download_internal_3mf_async(
                "127.0.0.1",
                "12345678",
                ["BadMember.gcode.3mf"],
                out,
                printer_model="H3C",
                raise_on_transient=True,
            )
        assert not out.exists()

    @pytest.mark.asyncio
    async def test_listing_transport_error_raises_transient_error(self, tmp_path: Path):
        class _ListingFailClient:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            def connect(self, cancel_event: threading.Event | None = None) -> None:
                pass

            def query_media_ability(
                self, cancel_event: threading.Event | None = None, *, deadline: float | None = None
            ) -> TunnelCapability:
                return TunnelCapability(supported=True, storages=("emmc",), allow_internal_model_download=True)

            def download_to_staging(self, *args: Any, **kwargs: Any) -> tuple[Path, int]:
                raise tunnel_mod.TunnelFileNotFoundError("not found")

            def _send_ctrl_request(self, *args: Any, **kwargs: Any) -> int:
                return 1

            def _read_matching_reply(self, *args: Any, **kwargs: Any) -> tuple[dict[str, Any], bytes]:
                raise TunnelError("stalled LIST_INFO")

            list_internal_models = BambuTunnelClient.list_internal_models

            def close(self) -> None:
                pass

        with (
            patch.object(tunnel_mod, "BambuTunnelClient", _ListingFailClient),
            pytest.raises(TunnelTransientError),
        ):
            await download_internal_3mf_async(
                "192.0.2.91",
                "12345678",
                ["Missing.gcode.3mf"],
                tmp_path / "m.3mf",
                printer_model="H3C",
                raise_on_transient=True,
            )

    @pytest.mark.asyncio
    async def test_flagless_firmware_refreshes_proof_timestamp_and_diagnostic_refreshes_unknown(self, tmp_path: Path):
        payload = _make_3mf_bytes()
        remote = "/userdata/model/history/Proof.gcode.3mf"
        out1 = tmp_path / "p1.3mf"
        out2 = tmp_path / "p2.3mf"

        with (
            _MockTunnelServer(
                tmp_path,
                ability_reply={"api_version": 2, "storage": ["emmc"]},
                files={remote: payload},
                chunk_size=128,
            ) as srv,
            patch.object(
                tunnel_mod,
                "BambuTunnelClient",
                lambda ip, ac, **kw: BambuTunnelClient(ip, ac, port=srv.port, **kw),
            ),
        ):
            # First diagnostic caches unknown (allow=None) and returns None.
            assert (
                await find_internal_3mf_async("127.0.0.1", "12345678", ["Proof.gcode.3mf"], printer_model="H3C") is None
            )
            # When firmware later advertises allow=True, diagnostic refreshes unknown instead of skipping.
            srv.ability_reply = {"allow_internal_model_download": True, "api_version": 3, "storage": ["emmc"]}
            assert (
                await find_internal_3mf_async("127.0.0.1", "12345678", ["Proof.gcode.3mf"], printer_model="H3C")
                == remote
            )

            # Now test flagless firmware refreshing proof_timestamp across consecutive downloads.
            clear_tunnel_capability_cache()
            srv.ability_reply = {"api_version": 2, "storage": ["emmc"]}
            assert (
                await download_internal_3mf_async(
                    "127.0.0.1", "12345678", ["Proof.gcode.3mf"], out1, printer_model="H3C"
                )
                == remote
            )
            first_proof = tunnel_mod._capability_cache["127.0.0.1"][2]
            assert first_proof is not None
            await asyncio.sleep(0.02)
            assert (
                await download_internal_3mf_async(
                    "127.0.0.1", "12345678", ["Proof.gcode.3mf"], out2, printer_model="H3C"
                )
                == remote
            )
            second_proof = tunnel_mod._capability_cache["127.0.0.1"][2]
            assert second_proof is not None and second_proof > first_proof


class TestPrintStartTcp6000Integration:
    @pytest.fixture(autouse=True)
    def _clear_main_state(self):
        from backend.app.main import (
            _active_prints,
            _expected_print_creators,
            _expected_print_registered_at,
            _expected_prints,
            _print_ams_mappings,
            _timelapse_baselines,
        )

        maps = (
            _expected_prints,
            _expected_print_registered_at,
            _expected_print_creators,
            _print_ams_mappings,
            _active_prints,
            _timelapse_baselines,
        )
        for d in maps:
            d.clear()
        yield
        for d in maps:
            d.clear()

    @pytest.mark.asyncio
    async def test_stickless_h3c_emmc_print_archives_in_full_via_tcp6000(self, tmp_path: Path):
        from backend.app.main import on_print_start

        printer = MagicMock()
        printer.id = 2
        printer.auto_archive = True
        printer.external_camera_enabled = False
        printer.external_camera_url = None
        printer.plate_detection_enabled = False
        printer.name = "H3C"
        printer.model = "H3C"
        printer.ip_address = "172.16.23.67"
        printer.access_code = "12345678"

        state = MagicMock(
            current_project_url="brtc://emmc/S3_super_slim.gcode.3mf",
            sdcard=False,
            sdcard_reported=True,
        )

        added: list[Any] = []

        def execute_router(stmt, *args, **kwargs):
            sql = str(stmt).lower()
            if "from printers" in sql or "from printer " in sql:
                return MagicMock(
                    scalar_one_or_none=MagicMock(return_value=printer),
                    scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[printer]))),
                )
            return MagicMock(
                scalar_one_or_none=MagicMock(return_value=None),
                scalars=MagicMock(return_value=MagicMock(all=MagicMock(return_value=[]))),
            )

        session = AsyncMock()
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock()
        session.execute = AsyncMock(side_effect=execute_router)
        session.commit = AsyncMock()
        session.refresh = AsyncMock()
        session.add = MagicMock(side_effect=added.append)

        archive_service = MagicMock()
        archive_service.archive_print = AsyncMock(
            return_value=MagicMock(id=42, print_name="S3_super_slim", status="printing")
        )
        ftp_probe = AsyncMock(return_value=None)
        cache_mock = MagicMock()

        async def _fake_tunnel(ip, code, names, local_path, **kwargs):
            local_path.parent.mkdir(parents=True, exist_ok=True)
            local_path.write_bytes(_make_3mf_bytes())
            return "/userdata/model/history/S3_super_slim.gcode.3mf"

        with ExitStack() as stack:
            stack.enter_context(patch("backend.app.main.app_settings.archive_dir", tmp_path / "archive"))
            stack.enter_context(patch("backend.app.main.async_session", return_value=session))
            notif = stack.enter_context(patch("backend.app.main.notification_service"))
            plug = stack.enter_context(patch("backend.app.main.smart_plug_manager"))
            ws = stack.enter_context(patch("backend.app.main.ws_manager"))
            relay = stack.enter_context(patch("backend.app.main.mqtt_relay"))
            pm = stack.enter_context(patch("backend.app.main.printer_manager"))
            stack.enter_context(patch("backend.app.main.download_file_try_paths_async", new=ftp_probe))
            stack.enter_context(patch("backend.app.main.download_internal_3mf_async", side_effect=_fake_tunnel))
            stack.enter_context(patch("backend.app.main.download_file_async", new=AsyncMock(return_value=False)))
            stack.enter_context(patch("backend.app.main.with_ftp_retry", new=AsyncMock(return_value=False)))
            stack.enter_context(patch("backend.app.main.get_cached_3mf", return_value=None))
            stack.enter_context(patch("backend.app.main.cache_3mf_download", new=cache_mock))
            stack.enter_context(
                patch("backend.app.services.bambu_ftp.list_files_async", new=AsyncMock(return_value=[]))
            )
            stack.enter_context(patch("backend.app.main.ftps_handshake_blocked", return_value=False))
            stack.enter_context(
                patch("backend.app.main.get_ftp_retry_settings", new=AsyncMock(return_value=(False, 3, 2.0, 30)))
            )
            stack.enter_context(patch("backend.app.main.ArchiveService", return_value=archive_service))
            stack.enter_context(patch("backend.app.main.peek_plate_index_in_3mf", return_value=1))
            stack.enter_context(patch("backend.app.main._record_energy_start", new_callable=AsyncMock))
            stack.enter_context(patch("backend.app.main._send_print_start_notification", new_callable=AsyncMock))
            stack.enter_context(patch("backend.app.main._maybe_start_layer_timelapse"))
            stack.enter_context(patch("backend.app.main._capture_timelapse_baseline_at_start", new_callable=AsyncMock))
            notif.on_print_start = AsyncMock()
            plug.on_print_start = AsyncMock()
            ws.send_print_start = AsyncMock()
            ws.send_archive_created = AsyncMock()
            ws.send_archive_updated = AsyncMock()
            relay.on_print_start = AsyncMock()
            relay.on_archive_created = AsyncMock()
            pm.get_status = MagicMock(return_value=state)
            pm.get_client = MagicMock(return_value=None)
            pm.get_printer = MagicMock(return_value=MagicMock(serial_number="32X89B03A6B0501954"))

            await on_print_start(2, {"filename": "/data/Metadata/plate_1.gcode", "subtask_name": "S3_super_slim"})

        ftp_probe.assert_not_awaited()
        archive_service.archive_print.assert_awaited_once()
        assert Path(archive_service.archive_print.await_args.kwargs["source_file"]).name == "S3_super_slim.gcode.3mf"
        assert Path(archive_service.archive_print.await_args.kwargs["source_file"]).parent.name == "tunnel_2"
        cache_mock.assert_called_once()
        assert cache_mock.call_args.args[1] == "S3_super_slim.gcode.3mf"
        fallback_rows = [
            r
            for r in added
            if isinstance(getattr(r, "extra_data", None), dict) and r.extra_data.get("no_3mf_available")
        ]
        assert fallback_rows == []
