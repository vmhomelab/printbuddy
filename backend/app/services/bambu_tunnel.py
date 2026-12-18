"""Bambu Lab local TLS tunnel (TCP port 6000) client for internal-storage 3MF reads.

Newer Bambu Lab printers (H2-series, H3C, P2S, P3C, X2D) default to storing
Bambu Studio ``Print plate`` jobs on internal eMMC (``brtc://emmc/<name>`` ->
``/userdata/model/history/<name>``). Implicit FTPS on port 990 serves external
storage (SD card / USB drive) only, so when a file stays on internal eMMC,
FTPS cannot see it.

These models expose a TLS-framed control/media tunnel on TCP port 6000
(authenticated with ``bblp`` + the printer's LAN access code). Firmware that
advertises ``allow_internal_model_download: true`` (such as H3C) serves the
active/historical ``.gcode.3mf`` directly over this channel even when no
external storage is attached. Conclusive negative capabilities (port refused,
no internal storage, ``allow_internal_model_download: false``, or download
result code ``2``) are cached for ``TUNNEL_CAPABILITY_TTL_SECONDS`` so repeated
lookups cost zero network round trips; transient timeouts use a separate short
backoff so recovery is prompt.

IMPORTANT: A1, A1 Mini, P1P and P1S printers serve their chamber-image camera
stream on port 6000 rather than this tunnel, and Gen-1 X1/X1C/X1E models store
prints on microSD over FTPS without BambuTunnelLocal. Every entry point gates
on :func:`supports_tunnel_media` (Gen-2+ eMMC models only) before opening a
socket.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import secrets
import shutil
import socket
import ssl
import struct
import tempfile
import threading
import time
import weakref
import zipfile
import zlib
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TypeVar

from backend.app.services.camera import supports_rtsp

logger = logging.getLogger(__name__)

TUNNEL_PORT = 6000
MAGIC_LOGIN = 0x0101013F
MAGIC_CTRL = 0x0102013F
MTYPE_CTRL_SETUP = 12291
MTYPE_CTRL_JSON = 12289

CMD_LIST_INFO = 1
CMD_FILE_DOWNLOAD = 4
CMD_MEDIA_ABILITY = 7

RESULT_OK = 0
RESULT_CONTINUE = 1
RESULT_UNSUPPORTED = 2
RESULT_NOT_FOUND = 15

INTERNAL_STORAGES = frozenset({"emmc", "internal"})
INTERNAL_MODEL_HISTORY_DIR = "/userdata/model/history"

# Guard against corrupted or malicious frame/file lengths exhausting memory or disk.
MAX_FRAME_PAYLOAD_BYTES = 16 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024
MAX_FILENAME_LENGTH = 255
_FREE_CHECK_INTERVAL_BYTES = 8 * 1024 * 1024

# Conclusive capability cache (port refused, media-ability reply, or result=2).
TUNNEL_CAPABILITY_TTL_SECONDS = 300.0
# Separate short backoff for transient network/timeout probe failures so a
# momentary glitch never marks a capable printer unsupported for five minutes.
TUNNEL_TRANSIENT_BACKOFF_SECONDS = 30.0
_POLL_SLICE_SECONDS = 1.0

_tunnel_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="bambu-tunnel")

# Per-event-loop, per-IP serialization lock so concurrent cover/archive lookups
# do not compete over port 6000 on the same printer. The lock stays held until
# the executor worker has finished closing its socket.
_tunnel_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)


class TunnelError(Exception):
    """Base error for Bambu TCP 6000 tunnel operations."""


class TunnelCancelled(TunnelError):
    """Raised when an in-flight download is cancelled by its caller."""


class TunnelDownloadUnsupportedError(TunnelError):
    """Raised when the printer firmware explicitly refuses internal downloads (result=2)."""


class TunnelFileNotFoundError(TunnelError):
    """Raised when the requested remote file does not exist (result=15)."""


class TunnelTransientError(TunnelError):
    """Raised for retryable transport, timeout, or backoff failures when requested."""


class TunnelDownloadLimitExceededError(TunnelError):
    """Raised when an internal download exceeds the caller's ``max_bytes`` limit."""


class TunnelInsufficientSpaceError(TunnelError):
    """Raised when the staging volume lacks ``min_free_bytes`` free during transfer."""


class CancelEvent(Protocol):
    """Read-only cancellation predicate accepted by tunnel operations."""

    def is_set(self) -> bool: ...


class _CombinedCancelEvent:
    def __init__(self, primary: threading.Event, secondary: CancelEvent | None) -> None:
        self._primary = primary
        self._secondary = secondary

    def is_set(self) -> bool:
        return self._primary.is_set() or (self._secondary is not None and self._secondary.is_set())


@dataclass(frozen=True)
class TunnelCapability:
    """Cached port-6000 media capability for a printer IP."""

    supported: bool
    storages: tuple[str, ...] = ()
    allow_internal_model_download: bool | None = None

    @property
    def has_internal_storage(self) -> bool:
        return any(s in INTERNAL_STORAGES for s in self.storages)

    @property
    def can_download_internal_models(self) -> bool:
        """True when an internal model download attempt is worthwhile.

        Returns False if the tunnel is unsupported, the printer reports no
        internal storage, or firmware explicitly reports/proved that internal
        model downloads are disallowed.
        """
        return self.supported and self.has_internal_storage and self.allow_internal_model_download is not False


@dataclass(frozen=True)
class TunnelRemoteFile:
    """One model entry returned by ``LIST_INFO`` (cmdtype=1)."""

    name: str
    path: str
    size: int
    storage: str = ""
    mtime: int | None = None


@dataclass(frozen=True)
class TunnelModelListResult:
    """Outcome of listing internal ``.3mf`` models over TCP port 6000."""

    files: list[TunnelRemoteFile]
    available: bool
    timed_out: bool = False


_capability_lock = threading.Lock()
# Maps ip_address -> (checked_at, capability, download_proof_at).
# download_proof_at tracks empirical proof independently of ability refreshes so
# repeated read-only ability replies omitting the flag never renew stale proof.
_capability_cache: dict[str, tuple[float, TunnelCapability, float | None]] = {}
_transient_backoff: dict[str, float] = {}


def get_cached_tunnel_capability(ip_address: str) -> TunnelCapability | None:
    """Return a fresh cached capability for *ip_address*, or None if absent/expired."""
    now = time.monotonic()
    with _capability_lock:
        entry = _capability_cache.get(ip_address)
        if entry is None:
            return None
        checked_at, capability, proof_at = entry
        if now - checked_at >= TUNNEL_CAPABILITY_TTL_SECONDS:
            _capability_cache.pop(ip_address, None)
            return None
        if (
            proof_at is not None
            and capability.allow_internal_model_download is not None
            and now - proof_at >= TUNNEL_CAPABILITY_TTL_SECONDS
        ):
            capability = TunnelCapability(
                supported=capability.supported,
                storages=capability.storages,
                allow_internal_model_download=None,
            )
            _capability_cache[ip_address] = (checked_at, capability, None)
        return capability


def set_cached_tunnel_capability(
    ip_address: str,
    capability: TunnelCapability,
    *,
    proof_timestamp: float | None = None,
) -> None:
    """Store a conclusive capability snapshot for *ip_address*."""
    now = time.monotonic()
    with _capability_lock:
        _capability_cache[ip_address] = (now, capability, proof_timestamp)
        _transient_backoff.pop(ip_address, None)


def _in_transient_backoff(ip_address: str) -> bool:
    now = time.monotonic()
    with _capability_lock:
        until = _transient_backoff.get(ip_address)
        if until is None:
            return False
        if now >= until:
            _transient_backoff.pop(ip_address, None)
            return False
        return True


def _record_transient_backoff(ip_address: str) -> None:
    with _capability_lock:
        _transient_backoff[ip_address] = time.monotonic() + TUNNEL_TRANSIENT_BACKOFF_SECONDS


def clear_tunnel_capability_cache(ip_address: str | None = None) -> None:
    """Clear cached capabilities and transient backoffs (for tests or reconnects)."""
    with _capability_lock:
        if ip_address is None:
            _capability_cache.clear()
            _transient_backoff.clear()
        else:
            _capability_cache.pop(ip_address, None)
            _transient_backoff.pop(ip_address, None)


_TUNNEL_MEDIA_MODEL_PREFIXES = ("X2", "H2", "H3", "P2", "P3")
_TUNNEL_MEDIA_INTERNAL_CODES = frozenset({"N6", "N7", "N10", "N11", "O1C", "O1C2", "O1D", "O1E", "O1S", "O2D"})


def supports_tunnel_media(printer_model: str | None) -> bool:
    """Return True if *printer_model* is a Gen-2+ Bambu model with TCP 6000 media tunnel.

    A1/A1MINI/P1P/P1S (and unknown models) serve their camera stream on TCP
    port 6000, so probing them could disrupt camera streaming. Gen-1 X1/X1C/X1E
    models (``BL-P001``, ``C13``) store prints on microSD over FTPS and do not
    run BambuTunnelLocal on port 6000, so excluding them avoids futile 5-second
    connection timeouts on firewalled VLANs.
    """
    if not printer_model or not supports_rtsp(printer_model):
        return False
    model_upper = printer_model.strip().upper()
    return model_upper.startswith(_TUNNEL_MEDIA_MODEL_PREFIXES) or model_upper in _TUNNEL_MEDIA_INTERNAL_CODES


def _tunnel_lock(loop: asyncio.AbstractEventLoop, ip_address: str) -> asyncio.Lock:
    by_ip = _tunnel_locks.get(loop)
    if by_ip is None:
        by_ip = {}
        _tunnel_locks[loop] = by_ip
    lock = by_ip.get(ip_address)
    if lock is None:
        lock = asyncio.Lock()
        by_ip[ip_address] = lock
    return lock


def _build_frame_header(payload_len: int, magic: int, sequence: int) -> bytes:
    return struct.pack("<IIII", payload_len, magic, sequence & 0xFFFFFFFF, 0)


def _build_login_payload(username: str, access_code: str) -> bytes:
    user = username.encode("ascii", errors="replace")[:8].ljust(8, b"\x00")
    code = access_code.encode("ascii", errors="replace")[:8].ljust(8, b"\x00")
    return user + code


def _build_ctrl_setup_json(pid: str) -> bytes:
    payload = {
        "sequence": 0,
        "mtype": MTYPE_CTRL_SETUP,
        "req": {
            "t_av": 1,
            "mtype": MTYPE_CTRL_JSON,
            "peer_t": 3,
            "pid": pid,
            "ver": "02.03.00.00",
        },
    }
    return json.dumps(payload, separators=(",", ":")).encode("ascii")


def _wrap_ctrl_json(obj: dict[str, Any]) -> bytes:
    if "mtype" not in obj:
        obj = {"mtype": MTYPE_CTRL_JSON, **obj}
    return json.dumps(obj, separators=(",", ":")).encode("utf-8")


def _json_prefix_end(data: bytes) -> int | None:
    if not data.startswith(b"{"):
        return None

    depth = 0
    in_str = False
    escaped = False
    for idx, byte in enumerate(data):
        if in_str:
            if escaped:
                escaped = False
            elif byte == 0x5C:  # backslash
                escaped = True
            elif byte == 0x22:  # double quote
                in_str = False
            continue
        if byte == 0x22:
            in_str = True
        elif byte == 0x7B:  # '{'
            depth += 1
        elif byte == 0x7D:  # '}'
            depth -= 1
            if depth == 0:
                return idx + 1
    return None


def _split_json_and_binary(data: bytes) -> tuple[dict[str, Any] | None, bytes]:
    """Split a control frame into its leading JSON object and trailing binary chunk."""
    json_end = _json_prefix_end(data)
    if json_end is None:
        return None, data

    try:
        payload = json.loads(data[:json_end].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, data

    binary_start = json_end
    if data[binary_start : binary_start + 2] == b"\n\n":
        binary_start += 2
    elif data[binary_start : binary_start + 4] == b"\r\n\r\n":
        binary_start += 4

    if not isinstance(payload, dict):
        return None, data[binary_start:]
    return payload, data[binary_start:]


def _parse_ability_reply(reply_body: Any) -> TunnelCapability:
    """Extract supported storages and download flag from a ``cmdtype=7`` reply."""
    storages: list[str] = []
    allow_download: bool | None = None

    def _collect_storages(mapping: dict[str, Any]) -> None:
        nonlocal allow_download
        if allow_download is None and isinstance(mapping.get("allow_internal_model_download"), bool):
            allow_download = mapping["allow_internal_model_download"]
        for key in ("storage", "upload_storage", "storage_list", "storages"):
            val = mapping.get(key)
            if isinstance(val, list):
                for item in val:
                    norm = str(item).strip().lower()
                    if norm and norm not in storages:
                        storages.append(norm)

    if isinstance(reply_body, list):
        for item in reply_body:
            norm = str(item).strip().lower()
            if norm and norm not in storages:
                storages.append(norm)
    elif isinstance(reply_body, dict):
        _collect_storages(reply_body)
        nested = reply_body.get("ability")
        if isinstance(nested, dict):
            _collect_storages(nested)

    return TunnelCapability(
        supported=True,
        storages=tuple(storages),
        allow_internal_model_download=allow_download,
    )


def _is_valid_literal_3mf_basename(name: str) -> bool:
    """Validate an untrimmed literal ``.3mf`` basename for explicit printer paths."""
    if not name or len(name) > MAX_FILENAME_LENGTH:
        return False
    if name.startswith(".") or "/" in name or "\\" in name:
        return False
    if any(ch < " " or ch == "\x7f" for ch in name):
        return False
    return name.lower().endswith(".3mf")


def _sanitize_candidate_filename(name: str | None) -> str | None:
    """Validate an inferred bare ``.3mf`` filename before placing it on the wire."""
    if not isinstance(name, str):
        return None
    cleaned = name.strip()
    if not _is_valid_literal_3mf_basename(cleaned):
        return None
    return cleaned


def _sanitize_internal_path(path: str | None) -> str | None:
    """Validate an internal printer ``.3mf`` path (e.g. ``/userdata/model/history/...``)."""
    if not isinstance(path, str) or "\\" in path:
        return None
    if any(ch < " " or ch == "\x7f" for ch in path):
        return None
    if not path.startswith("/userdata/") or path.endswith("/"):
        return None
    raw_segments = path.split("/")
    if not raw_segments[-1]:
        return None
    segments = [seg for seg in raw_segments if seg]
    if not segments or any(seg in (".", "..") for seg in segments):
        return None
    basename = segments[-1]
    if not _is_valid_literal_3mf_basename(basename):
        return None
    return "/" + "/".join(segments)


def sanitize_internal_path(path: str | None) -> str | None:
    """Public wrapper around :func:`_sanitize_internal_path` for route/media callers."""
    return _sanitize_internal_path(path)


def is_internal_storage_path(path: str | None) -> bool:
    """Return True when *path* targets the printer's internal ``/userdata`` tree."""
    return isinstance(path, str) and (path == "/userdata" or path.startswith("/userdata/"))


def _verify_zip_members_crc(
    zf: zipfile.ZipFile,
    *,
    cancel_event: CancelEvent | None = None,
    deadline: float | None = None,
    chunk_size: int = 65536,
) -> None:
    """Stream every ZIP member in bounded chunks to verify CRCs before publication."""
    for info in zf.infolist():
        if info.is_dir():
            continue
        if cancel_event is not None and cancel_event.is_set():
            raise TunnelCancelled("Tunnel download cancelled")
        if deadline is not None and time.monotonic() >= deadline:
            raise TimeoutError("Tunnel download verification timed out")
        with zf.open(info, "r") as member:
            while member.read(chunk_size):
                if cancel_event is not None and cancel_event.is_set():
                    raise TunnelCancelled("Tunnel download cancelled")
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError("Tunnel download verification timed out")


def _normalize_match_name(name: str) -> str:
    return name.strip().lower().replace(" ", "_")


def _build_direct_paths(filenames: Iterable[str], remote_paths: Iterable[str] | None = None) -> tuple[list[str], bool]:
    """Build ordered, deduplicated direct internal paths and whether paths are explicit.

    When *remote_paths* contains validated explicit paths (e.g. from a
    ``file:///userdata/...`` dispatch), ONLY those explicit paths are returned
    and ``explicit=True`` so callers never substitute a same-named history copy
    from ``/userdata/model/history/``.
    """
    explicit_out: list[str] = []
    seen: set[str] = set()

    for raw_path in remote_paths or ():
        safe_path = _sanitize_internal_path(raw_path)
        if safe_path and safe_path not in seen:
            seen.add(safe_path)
            explicit_out.append(safe_path)

    if explicit_out:
        return explicit_out, True

    inferred_out: list[str] = []
    for raw_name in filenames:
        safe_name = _sanitize_candidate_filename(raw_name)
        if safe_name:
            candidate = f"{INTERNAL_MODEL_HISTORY_DIR}/{safe_name}"
            if candidate not in seen:
                seen.add(candidate)
                inferred_out.append(candidate)

    return inferred_out, False


def _match_listed_model(files: list[TunnelRemoteFile], filenames: list[str]) -> TunnelRemoteFile | None:
    """Find the best unambiguous matching remote model entry for *filenames*."""
    safe_names = [n for n in (_sanitize_candidate_filename(f) for f in filenames) if n]
    if not safe_names:
        return None

    # Exact basename match first, requiring a single distinct remote path.
    for want in safe_names:
        exact_by_path: dict[str, TunnelRemoteFile] = {}
        for item in files:
            if item.name == want:
                exact_by_path[item.path] = item
        if len(exact_by_path) == 1:
            return next(iter(exact_by_path.values()))
        if len(exact_by_path) > 1:
            return None

    # Case-insensitive and space/underscore normalized match second, only when
    # all matching entries resolve to a single distinct remote path.
    want_normalized = [_normalize_match_name(n) for n in safe_names]
    for target in want_normalized:
        by_path: dict[str, TunnelRemoteFile] = {}
        for item in files:
            if _normalize_match_name(item.name) == target:
                by_path[item.path] = item
        if len(by_path) == 1:
            return next(iter(by_path.values()))

    return None


def _merge_and_cache_capability(ip_address: str, cap: TunnelCapability) -> TunnelCapability:
    """Cache *cap*, preserving unexpired empirical proof without renewing its timestamp."""
    now = time.monotonic()
    with _capability_lock:
        entry = _capability_cache.get(ip_address)
        prior_cap: TunnelCapability | None = None
        prior_proof_at: float | None = None
        if entry is not None:
            checked_at, cached_cap, proof_at = entry
            if now - checked_at < TUNNEL_CAPABILITY_TTL_SECONDS:
                prior_cap = cached_cap
                prior_proof_at = proof_at

        proof_ts: float | None = None
        if (
            cap.allow_internal_model_download is None
            and prior_cap is not None
            and prior_cap.allow_internal_model_download is not None
            and prior_proof_at is not None
            and now - prior_proof_at < TUNNEL_CAPABILITY_TTL_SECONDS
        ):
            cap = TunnelCapability(
                supported=cap.supported,
                storages=cap.storages,
                allow_internal_model_download=prior_cap.allow_internal_model_download,
            )
            proof_ts = prior_proof_at

        _capability_cache[ip_address] = (now, cap, proof_ts)
        _transient_backoff.pop(ip_address, None)
        return cap


def _create_tls_context() -> ssl.SSLContext:
    # Matches Printbuddy's other Bambu LAN clients (bambu_mqtt.py :8883,
    # bambu_ftp.py :990, camera.py :322): Bambu printers serve per-model
    # self-signed device certificates whose CN is the serial number rather than
    # the LAN IP, and Printbuddy does not store enrolled printer CA chains.
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


class BambuTunnelClient:
    """Synchronous client for one Bambu TCP port 6000 media session."""

    def __init__(
        self,
        ip_address: str,
        access_code: str,
        *,
        port: int = TUNNEL_PORT,
        connect_timeout: float = 5.0,
        command_timeout: float = 20.0,
    ) -> None:
        self.ip_address = ip_address
        self.access_code = access_code
        self.port = port
        self.connect_timeout = connect_timeout
        self.command_timeout = command_timeout
        self._ssl: ssl.SSLSocket | None = None
        self._frame_seq = secrets.randbelow(0x7FFFFFFF) + 1
        self._cmd_seq = 1

    def __enter__(self) -> BambuTunnelClient:
        self.connect()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _next_frame_seq(self) -> int:
        seq = self._frame_seq
        self._frame_seq = (self._frame_seq + 1) & 0xFFFFFFFF
        return seq

    def _next_cmd_seq(self) -> int:
        seq = self._cmd_seq
        self._cmd_seq += 1
        return seq

    def connect(self, cancel_event: CancelEvent | None = None) -> None:
        """Open TLS connection on port 6000 and complete login + control setup."""
        if self._ssl is not None:
            return
        if not self.ip_address or not self.access_code:
            raise TunnelError("Printer IP address and access code are required")
        if cancel_event is not None and cancel_event.is_set():
            raise TunnelCancelled("Tunnel operation cancelled")

        raw = socket.create_connection((self.ip_address, self.port), timeout=self.connect_timeout)
        try:
            ctx = _create_tls_context()
            self._ssl = ctx.wrap_socket(raw, server_hostname=self.ip_address)
            self._ssl.settimeout(self.command_timeout)
            self._handshake(cancel_event=cancel_event)
        except Exception:
            self.close()
            try:
                raw.close()
            except OSError:
                pass
            raise

    def close(self) -> None:
        sock = self._ssl
        self._ssl = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _send_frame(self, magic: int, payload: bytes) -> None:
        if self._ssl is None:
            raise TunnelError("Tunnel session is not connected")
        header = _build_frame_header(len(payload), magic, self._next_frame_seq())
        self._ssl.sendall(header)
        if payload:
            self._ssl.sendall(payload)

    def _read_exact(
        self,
        length: int,
        *,
        deadline: float,
        cancel_event: CancelEvent | None = None,
    ) -> bytes:
        """Read exactly *length* bytes before *deadline*, preserving partial data across poll slices."""
        if self._ssl is None:
            raise TunnelError("Tunnel session is not connected")

        buf = bytearray()
        while len(buf) < length:
            if cancel_event is not None and cancel_event.is_set():
                raise TunnelCancelled("Tunnel operation cancelled")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Tunnel read deadline exceeded")

            slice_timeout = min(remaining, _POLL_SLICE_SECONDS) if cancel_event is not None else remaining
            self._ssl.settimeout(max(0.05, slice_timeout))
            try:
                chunk = self._ssl.recv(length - len(buf))
            except TimeoutError:
                if cancel_event is not None and cancel_event.is_set():
                    raise TunnelCancelled("Tunnel operation cancelled") from None
                if time.monotonic() >= deadline:
                    raise TimeoutError("Tunnel read deadline exceeded") from None
                continue
            if not chunk:
                raise TunnelError("Tunnel connection closed by printer")
            buf.extend(chunk)
        return bytes(buf)

    def _read_frame(
        self,
        *,
        deadline: float,
        cancel_event: CancelEvent | None = None,
    ) -> tuple[int, int, bytes]:
        """Read one framed message under a single absolute *deadline*."""
        header = self._read_exact(16, deadline=deadline, cancel_event=cancel_event)
        payload_len, magic, seq, _reserved = struct.unpack("<IIII", header)
        if payload_len > MAX_FRAME_PAYLOAD_BYTES:
            raise TunnelError(f"Tunnel frame payload too large ({payload_len} bytes)")
        payload = self._read_exact(payload_len, deadline=deadline, cancel_event=cancel_event) if payload_len else b""
        return magic, seq, payload

    def _handshake(self, cancel_event: CancelEvent | None = None) -> None:
        self._send_frame(MAGIC_LOGIN, _build_login_payload("bblp", self.access_code))
        try:
            self._read_frame(
                deadline=time.monotonic() + min(3.0, self.command_timeout),
                cancel_event=cancel_event,
            )
        except TunnelCancelled:
            raise
        except Exception as exc:
            raise TunnelError(f"Tunnel login failed: {exc}") from exc

        pid = f"{self._frame_seq & 0xFFFFFFFF:08x}"
        self._send_frame(MAGIC_CTRL, _build_ctrl_setup_json(pid))
        try:
            _magic, _seq, payload = self._read_frame(
                deadline=time.monotonic() + min(5.0, self.command_timeout),
                cancel_event=cancel_event,
            )
        except TunnelCancelled:
            raise
        except Exception as exc:
            raise TunnelError(f"Tunnel setup failed: {exc}") from exc

        reply, _binary = _split_json_and_binary(payload)
        if not reply or int(reply.get("result", -1)) != RESULT_OK:
            raise TunnelError(f"Tunnel setup rejected: {reply!r}")

    def _send_ctrl_request(self, cmdtype: int, req: dict[str, Any], cancel_event: CancelEvent | None = None) -> int:
        self.connect(cancel_event=cancel_event)
        sequence = self._next_cmd_seq()
        self._send_frame(
            MAGIC_CTRL,
            _wrap_ctrl_json({"cmdtype": cmdtype, "sequence": sequence, "req": req}),
        )
        return sequence

    def _read_matching_reply(
        self,
        cmdtype: int,
        sequence: int,
        *,
        deadline: float,
        cancel_event: CancelEvent | None = None,
    ) -> tuple[dict[str, Any], bytes]:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise TunnelCancelled("Tunnel operation cancelled")
            if time.monotonic() >= deadline:
                raise TunnelError(f"Timed out waiting for tunnel cmdtype={cmdtype} seq={sequence}")
            try:
                _magic, _seq, payload = self._read_frame(deadline=deadline, cancel_event=cancel_event)
            except TimeoutError:
                raise TunnelError(f"Timed out waiting for tunnel cmdtype={cmdtype} seq={sequence}") from None

            reply, binary = _split_json_and_binary(payload)
            if not reply:
                continue
            try:
                reply_seq = int(reply.get("sequence", -1))
                reply_cmd = int(reply.get("cmdtype", cmdtype))
            except (TypeError, ValueError):
                continue
            if reply_seq != sequence or reply_cmd != cmdtype:
                continue
            return reply, binary

    def query_media_ability(
        self,
        cancel_event: CancelEvent | None = None,
        *,
        deadline: float | None = None,
    ) -> TunnelCapability:
        """Query ``cmdtype=7`` (REQUEST_MEDIA_ABILITY) to detect storage & download support."""
        sequence = self._send_ctrl_request(
            CMD_MEDIA_ABILITY, {"peer": "studio", "api_version": 2}, cancel_event=cancel_event
        )
        phase_deadline = time.monotonic() + min(8.0, self.command_timeout)
        if deadline is not None:
            phase_deadline = min(phase_deadline, deadline)
        reply, _binary = self._read_matching_reply(
            CMD_MEDIA_ABILITY,
            sequence,
            deadline=phase_deadline,
            cancel_event=cancel_event,
        )
        if int(reply.get("result", -1)) != RESULT_OK:
            raise TunnelError(f"Tunnel media ability failed: result={reply.get('result')}")
        return _parse_ability_reply(reply.get("reply"))

    def list_internal_models(
        self,
        storages: Iterable[str] | None = None,
        cancel_event: CancelEvent | None = None,
        *,
        deadline: float | None = None,
    ) -> list[TunnelRemoteFile]:
        """List ``.3mf`` models on internal storage via ``cmdtype=1`` (LIST_INFO)."""
        candidates: list[str] = ["emmc"]
        if storages:
            for storage in storages:
                norm = storage.lower()
                if norm in INTERNAL_STORAGES and norm not in candidates:
                    candidates.append(norm)
        elif "internal" not in candidates:
            candidates.append("internal")

        last_error: TunnelError | None = None
        any_succeeded = False
        for storage in candidates:
            if cancel_event is not None and cancel_event.is_set():
                raise TunnelCancelled("Tunnel operation cancelled")
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("Tunnel listing timed out")
            req = {
                "type": "model",
                "api_version": 2,
                "notify": "DETAIL",
                "storage": storage,
            }
            phase_deadline = time.monotonic() + min(15.0, self.command_timeout)
            if deadline is not None:
                phase_deadline = min(phase_deadline, deadline)
            try:
                sequence = self._send_ctrl_request(CMD_LIST_INFO, req, cancel_event=cancel_event)
                reply, _binary = self._read_matching_reply(
                    CMD_LIST_INFO,
                    sequence,
                    deadline=phase_deadline,
                    cancel_event=cancel_event,
                )
            except TunnelCancelled:
                raise
            except TunnelError as exc:
                last_error = exc
                continue

            if int(reply.get("result", -1)) != RESULT_OK:
                continue
            raw_files = (reply.get("reply") or {}).get("file_lists")
            if not isinstance(raw_files, list):
                continue
            any_succeeded = True

            results: list[TunnelRemoteFile] = []
            for item in raw_files:
                if not isinstance(item, dict):
                    continue
                path = str(item.get("path") or "")
                raw_name = str(item.get("name") or item.get("file") or item.get("filename") or "")
                basename = raw_name or path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
                if not basename.lower().endswith(".3mf"):
                    continue
                safe_path = _sanitize_internal_path(path or f"{INTERNAL_MODEL_HISTORY_DIR}/{basename}")
                if not safe_path:
                    continue
                try:
                    size = int(item.get("size") or 0)
                except (TypeError, ValueError):
                    size = 0
                raw_time = item.get("time")
                mtime: int | None = None
                if raw_time is not None and not isinstance(raw_time, bool):
                    try:
                        parsed_time = int(raw_time)
                    except (TypeError, ValueError):
                        parsed_time = 0
                    if parsed_time > 0:
                        mtime = parsed_time
                results.append(
                    TunnelRemoteFile(
                        name=basename,
                        path=safe_path,
                        size=max(0, size),
                        storage=str(item.get("storage") or storage),
                        mtime=mtime,
                    )
                )
            if results:
                return results
        if last_error is not None and not any_succeeded:
            raise last_error
        return []

    def download_to_staging(
        self,
        remote_path: str,
        staging_dir: Path,
        *,
        cancel_event: CancelEvent | None = None,
        transfer_timeout: float = 90.0,
        max_bytes: int | None = None,
        min_free_bytes: int | None = None,
    ) -> tuple[Path, int]:
        """Download *remote_path* into a new staging file inside *staging_dir*.

        Returning the staging path lets the async caller decide whether to
        publish it to the final destination (preventing a cancelled/timed-out
        worker from publishing a file after its caller moved on).
        """
        safe_remote = _sanitize_internal_path(remote_path)
        if not safe_remote:
            raise TunnelError(f"Refusing unsafe internal remote path: {remote_path!r}")
        if cancel_event is not None and cancel_event.is_set():
            raise TunnelCancelled("Tunnel download cancelled")
        if max_bytes is not None and max_bytes <= 0:
            raise TunnelDownloadLimitExceededError(f"Tunnel download exceeded {max_bytes} bytes for {safe_remote}")

        staging_dir.mkdir(parents=True, exist_ok=True)
        if min_free_bytes is not None and shutil.disk_usage(staging_dir).free < min_free_bytes:
            raise TunnelInsufficientSpaceError(f"Insufficient free space to stage {safe_remote}")

        sequence = self._send_ctrl_request(
            CMD_FILE_DOWNLOAD, {"path": safe_remote, "offset": 0}, cancel_event=cancel_event
        )

        fd, tmp_name = tempfile.mkstemp(prefix=".tunnel_", suffix=".tmp", dir=str(staging_dir))
        tmp_path = Path(tmp_name)
        md5 = hashlib.md5(usedforsecurity=False)
        bytes_written = 0
        expected_total = 0
        expected_md5 = ""
        next_free_check = 0

        try:
            with os.fdopen(fd, "wb") as fh:
                deadline = time.monotonic() + transfer_timeout
                while True:
                    reply, chunk = self._read_matching_reply(
                        CMD_FILE_DOWNLOAD,
                        sequence,
                        deadline=deadline,
                        cancel_event=cancel_event,
                    )
                    response = reply.get("reply") or {}
                    if isinstance(response, dict):
                        total_val = response.get("total")
                        if total_val:
                            try:
                                expected_total = int(total_val)
                            except (TypeError, ValueError):
                                pass
                            if max_bytes is not None and expected_total > max_bytes:
                                raise TunnelDownloadLimitExceededError(
                                    f"Tunnel download size {expected_total} exceeds {max_bytes}-byte limit "
                                    f"for {safe_remote}"
                                )
                            if expected_total > MAX_DOWNLOAD_BYTES:
                                raise TunnelError(
                                    f"Tunnel download size {expected_total} exceeds limit for {safe_remote}"
                                )
                            if (
                                min_free_bytes is not None
                                and expected_total > 0
                                and shutil.disk_usage(staging_dir).free < min_free_bytes + expected_total
                            ):
                                raise TunnelInsufficientSpaceError(
                                    f"Insufficient free space for {expected_total}-byte download {safe_remote}"
                                )

                    if chunk and not (isinstance(response, dict) and response.get("mem_dl_param_size")):
                        if cancel_event is not None and cancel_event.is_set():
                            raise TunnelCancelled("Tunnel download cancelled")
                        next_written = bytes_written + len(chunk)
                        if max_bytes is not None and next_written > max_bytes:
                            raise TunnelDownloadLimitExceededError(
                                f"Tunnel download exceeded {max_bytes} bytes for {safe_remote}"
                            )
                        if next_written > MAX_DOWNLOAD_BYTES:
                            raise TunnelError(f"Tunnel download exceeded {MAX_DOWNLOAD_BYTES} bytes for {safe_remote}")
                        if min_free_bytes is not None and bytes_written >= next_free_check:
                            next_free_check = bytes_written + _FREE_CHECK_INTERVAL_BYTES
                            if shutil.disk_usage(staging_dir).free < min_free_bytes + _FREE_CHECK_INTERVAL_BYTES:
                                raise TunnelInsufficientSpaceError(
                                    f"Insufficient free space during download of {safe_remote}"
                                )
                        fh.write(chunk)
                        md5.update(chunk)
                        bytes_written = next_written

                    result = int(reply.get("result", -1))
                    if result == RESULT_CONTINUE:
                        continue
                    if result == RESULT_UNSUPPORTED:
                        raise TunnelDownloadUnsupportedError(
                            f"Printer denied internal download for {safe_remote} (result=2)"
                        )
                    if result == RESULT_NOT_FOUND:
                        raise TunnelFileNotFoundError(f"File not found on internal storage: {safe_remote}")
                    if result != RESULT_OK:
                        raise TunnelError(f"Tunnel download failed for {safe_remote}: result={result}")

                    if isinstance(response, dict):
                        expected_md5 = str(response.get("file_md5") or "").strip().lower()
                    fh.flush()
                    break

            if bytes_written == 0:
                raise TunnelError(f"Tunnel download returned 0 bytes for {safe_remote}")
            if expected_total > 0 and bytes_written != expected_total:
                raise TunnelError(
                    f"Tunnel download size mismatch for {safe_remote}: {bytes_written} != {expected_total}"
                )
            if expected_md5 and md5.hexdigest().lower() != expected_md5:
                raise TunnelError(
                    f"Tunnel download MD5 mismatch for {safe_remote}: {md5.hexdigest().lower()} != {expected_md5}"
                )
            try:
                with zipfile.ZipFile(tmp_path, "r") as zf:
                    _verify_zip_members_crc(zf, cancel_event=cancel_event, deadline=deadline)
            except (TunnelCancelled, TimeoutError):
                raise
            except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, OSError) as exc:
                raise TunnelError(f"Tunnel download is not a valid 3MF/ZIP archive for {safe_remote}: {exc}") from exc

            return tmp_path, bytes_written
        except Exception:
            with suppress(OSError):
                tmp_path.unlink(missing_ok=True)
            raise

    def download_file(
        self,
        remote_path: str,
        local_path: Path,
        *,
        cancel_event: CancelEvent | None = None,
        transfer_timeout: float = 90.0,
    ) -> int:
        """Download *remote_path* over TCP 6000 and atomically write *local_path*."""
        tmp_path, bytes_written = self.download_to_staging(
            remote_path,
            local_path.parent,
            cancel_event=cancel_event,
            transfer_timeout=transfer_timeout,
        )
        try:
            os.replace(tmp_path, local_path)
        except Exception:
            with suppress(OSError):
                tmp_path.unlink(missing_ok=True)
            raise
        return bytes_written


def _cleanup_abandoned_download(worker: asyncio.Future[tuple[str, Path] | None]) -> None:
    """Discard any staged file produced after the caller stopped waiting."""
    if worker.cancelled():
        return
    try:
        outcome = worker.result()
    except Exception:
        return
    if outcome is not None:
        _remote_path, staged_path = outcome
        with suppress(OSError):
            staged_path.unlink(missing_ok=True)


def _handle_probe_connect_error(ip_address: str, exc: Exception) -> None:
    """Distinguish permanent refusal (port closed) from transient timeouts."""
    if isinstance(exc, ConnectionRefusedError):
        logger.debug("TCP 6000 refused on %s: %s", ip_address, exc)
        set_cached_tunnel_capability(ip_address, TunnelCapability(supported=False))
    else:
        logger.debug("TCP 6000 transient probe failure on %s: %s", ip_address, exc)
        _record_transient_backoff(ip_address)


async def download_internal_3mf_async(
    ip_address: str,
    access_code: str,
    filenames: list[str],
    local_path: Path,
    *,
    remote_paths: list[str] | None = None,
    printer_model: str | None = None,
    connect_timeout: float = 5.0,
    command_timeout: float = 20.0,
    timeout: float = 90.0,
    raise_on_transient: bool = False,
    cancel_event: CancelEvent | None = None,
    max_bytes: int | None = None,
    min_free_bytes: int | None = None,
) -> str | None:
    """Download a 3MF from printer internal storage over TCP port 6000.

    Returns the remote path that served the file (e.g.
    ``/userdata/model/history/Model.gcode.3mf``), or ``None`` if the printer
    does not support internal tunnel downloads or the file was not found.

    When *raise_on_transient* is ``False`` (the default), transport/timeout/
    backoff failures also return ``None`` so archive callers fall back cleanly.
    When ``True`` (used by the cover endpoint), transient failures raise
    :class:`TunnelTransientError` so callers can return a retryable 503 without
    negative-caching a definitive 404.
    """
    if not supports_tunnel_media(printer_model):
        return None
    if not ip_address or not access_code:
        return None
    if cancel_event is not None and cancel_event.is_set():
        raise TunnelCancelled("TCP 6000 internal 3MF download cancelled")

    direct_paths, explicit_only = _build_direct_paths(filenames, remote_paths)
    if not direct_paths:
        return None

    cached = get_cached_tunnel_capability(ip_address)
    if cached is not None and not cached.can_download_internal_models:
        return None
    if _in_transient_backoff(ip_address):
        if raise_on_transient:
            raise TunnelTransientError(f"TCP 6000 on {ip_address} is in transient backoff")
        return None

    loop = asyncio.get_running_loop()
    lock = _tunnel_lock(loop, ip_address)
    internal_cancel = threading.Event()
    cancel = _CombinedCancelEvent(internal_cancel, cancel_event)
    staging_dir = local_path.parent
    overall_deadline = time.monotonic() + timeout

    def _run(deadline: float) -> tuple[str, Path] | None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if raise_on_transient:
                raise TunnelTransientError(f"TCP 6000 internal 3MF download timed out on {ip_address}")
            return None
        client = BambuTunnelClient(
            ip_address,
            access_code,
            connect_timeout=min(connect_timeout, remaining),
            command_timeout=min(command_timeout, remaining),
        )
        try:
            try:
                client.connect(cancel_event=cancel)
                live_cap = client.query_media_ability(cancel_event=cancel, deadline=deadline)
            except TunnelCancelled:
                return None
            except Exception as exc:
                _handle_probe_connect_error(ip_address, exc)
                if raise_on_transient and not isinstance(exc, ConnectionRefusedError):
                    raise TunnelTransientError(f"TCP 6000 probe failed on {ip_address}: {exc}") from exc
                return None

            live_allow = live_cap.allow_internal_model_download
            cap = _merge_and_cache_capability(ip_address, live_cap)
            if not cap.can_download_internal_models:
                logger.debug(
                    "TCP 6000 on %s does not allow internal model download (storages=%s, allow=%s)",
                    ip_address,
                    cap.storages,
                    cap.allow_internal_model_download,
                )
                return None

            tried: set[str] = set()
            for candidate_path in direct_paths:
                if cancel.is_set():
                    return None
                phase_budget = deadline - time.monotonic()
                if phase_budget <= 0:
                    if raise_on_transient:
                        raise TunnelTransientError(f"TCP 6000 download timed out on {ip_address}")
                    return None
                tried.add(candidate_path)
                try:
                    staged_path, nbytes = client.download_to_staging(
                        candidate_path,
                        staging_dir,
                        cancel_event=cancel,
                        transfer_timeout=phase_budget,
                        max_bytes=max_bytes,
                        min_free_bytes=min_free_bytes,
                    )
                    if live_allow is None:
                        set_cached_tunnel_capability(
                            ip_address,
                            TunnelCapability(
                                supported=True,
                                storages=cap.storages,
                                allow_internal_model_download=True,
                            ),
                            proof_timestamp=time.monotonic(),
                        )
                    logger.info(
                        "Downloaded %s (%s bytes) from %s internal storage over TCP 6000",
                        candidate_path,
                        nbytes,
                        ip_address,
                    )
                    return candidate_path, staged_path
                except TunnelDownloadUnsupportedError as exc:
                    logger.info("TCP 6000 internal download unsupported on %s: %s", ip_address, exc)
                    set_cached_tunnel_capability(
                        ip_address,
                        TunnelCapability(
                            supported=True,
                            storages=cap.storages,
                            allow_internal_model_download=False,
                        ),
                    )
                    return None
                except TunnelFileNotFoundError:
                    logger.debug("TCP 6000 direct path miss on %s: %s", ip_address, candidate_path)
                    continue
                except (TunnelDownloadLimitExceededError, TunnelInsufficientSpaceError):
                    raise
                except TunnelCancelled:
                    return None
                except Exception as exc:
                    logger.debug("TCP 6000 download failed for %s on %s: %s", candidate_path, ip_address, exc)
                    if raise_on_transient:
                        raise TunnelTransientError(
                            f"TCP 6000 download failed for {candidate_path} on {ip_address}: {exc}"
                        ) from exc
                    return None

            # Never substitute a different history file when the caller supplied
            # an explicit dispatch path (e.g. file:///userdata/project.3mf).
            if explicit_only or cancel.is_set():
                return None

            # Direct path missed: list internal models on the same connection in
            # case the filename differs by case or space/underscore normalization.
            try:
                listed = client.list_internal_models(cap.storages, cancel_event=cancel, deadline=deadline)
            except TunnelCancelled:
                return None
            except Exception as exc:
                logger.debug("TCP 6000 internal listing failed on %s: %s", ip_address, exc)
                if raise_on_transient:
                    raise TunnelTransientError(f"TCP 6000 internal listing failed on {ip_address}: {exc}") from exc
                return None

            untried_listed = [item for item in listed if item.path not in tried]
            match = _match_listed_model(untried_listed, filenames)
            if match is None or cancel.is_set():
                return None

            phase_budget = deadline - time.monotonic()
            if phase_budget <= 0:
                if raise_on_transient:
                    raise TunnelTransientError(f"TCP 6000 download timed out on {ip_address}")
                return None
            try:
                staged_path, nbytes = client.download_to_staging(
                    match.path,
                    staging_dir,
                    cancel_event=cancel,
                    transfer_timeout=phase_budget,
                    max_bytes=max_bytes,
                    min_free_bytes=min_free_bytes,
                )
                if live_allow is None:
                    set_cached_tunnel_capability(
                        ip_address,
                        TunnelCapability(
                            supported=True,
                            storages=cap.storages,
                            allow_internal_model_download=True,
                        ),
                        proof_timestamp=time.monotonic(),
                    )
                logger.info(
                    "Downloaded %s (%s bytes) from %s internal storage over TCP 6000 (matched via listing)",
                    match.path,
                    nbytes,
                    ip_address,
                )
                return match.path, staged_path
            except TunnelDownloadUnsupportedError as exc:
                logger.info("TCP 6000 internal download unsupported on %s: %s", ip_address, exc)
                set_cached_tunnel_capability(
                    ip_address,
                    TunnelCapability(
                        supported=True,
                        storages=cap.storages,
                        allow_internal_model_download=False,
                    ),
                )
                return None
            except (TunnelDownloadLimitExceededError, TunnelInsufficientSpaceError):
                raise
            except (TunnelFileNotFoundError, TunnelCancelled):
                return None
            except Exception as exc:
                logger.debug("TCP 6000 download failed for %s on %s: %s", match.path, ip_address, exc)
                if raise_on_transient:
                    raise TunnelTransientError(
                        f"TCP 6000 download failed for {match.path} on {ip_address}: {exc}"
                    ) from exc
                return None
        finally:
            client.close()

    lock_budget = overall_deadline - time.monotonic()
    if lock_budget <= 0:
        if raise_on_transient:
            raise TunnelTransientError(f"TCP 6000 internal 3MF download timed out before lock on {ip_address}")
        return None
    try:
        async with asyncio.timeout(lock_budget):
            await lock.acquire()
    except TimeoutError as exc:
        logger.warning("TCP 6000 internal 3MF download timed out waiting for lock on %s", ip_address)
        if raise_on_transient:
            raise TunnelTransientError(f"TCP 6000 timed out waiting for lock on {ip_address}") from exc
        return None

    # Recheck cached capability and transient backoff under the lock so queued
    # callers do not repeat a refusal or transient failure recorded by the owner.
    cached_under_lock = get_cached_tunnel_capability(ip_address)
    if cached_under_lock is not None and not cached_under_lock.can_download_internal_models:
        lock.release()
        return None
    if _in_transient_backoff(ip_address):
        lock.release()
        if raise_on_transient:
            raise TunnelTransientError(f"TCP 6000 on {ip_address} is in transient backoff")
        return None
    if cancel_event is not None and cancel_event.is_set():
        lock.release()
        raise TunnelCancelled("TCP 6000 internal 3MF download cancelled")

    remaining_budget = overall_deadline - time.monotonic()
    if remaining_budget <= 0:
        lock.release()
        if raise_on_transient:
            raise TunnelTransientError(f"TCP 6000 internal 3MF download timed out on {ip_address}")
        return None

    try:
        worker = loop.run_in_executor(_tunnel_executor, _run, overall_deadline)
    except BaseException:
        lock.release()
        raise

    # Lock ownership belongs to the worker lifecycle so cancellation or timeout
    # never allows a second session onto the same printer before the first closes.
    worker.add_done_callback(lambda _fut: lock.release())

    try:
        async with asyncio.timeout(remaining_budget):
            outcome = await asyncio.shield(worker)
    except asyncio.CancelledError:
        internal_cancel.set()
        worker.add_done_callback(_cleanup_abandoned_download)
        raise
    except TimeoutError as exc:
        logger.warning("TCP 6000 internal 3MF download timed out after %ss for %s", timeout, ip_address)
        internal_cancel.set()
        worker.add_done_callback(_cleanup_abandoned_download)
        if raise_on_transient:
            raise TunnelTransientError(f"TCP 6000 download timed out after {timeout}s on {ip_address}") from exc
        return None

    if outcome is None:
        if cancel_event is not None and cancel_event.is_set():
            raise TunnelCancelled("TCP 6000 internal 3MF download cancelled")
        return None

    remote_path, staged_path = outcome
    if cancel_event is not None and cancel_event.is_set():
        with suppress(OSError):
            staged_path.unlink(missing_ok=True)
        raise TunnelCancelled("TCP 6000 internal 3MF download cancelled")
    if time.monotonic() >= overall_deadline:
        logger.warning("TCP 6000 internal 3MF download finished past deadline (%ss) for %s", timeout, ip_address)
        with suppress(OSError):
            staged_path.unlink(missing_ok=True)
        if raise_on_transient:
            raise TunnelTransientError(f"TCP 6000 download timed out after {timeout}s on {ip_address}")
        return None
    try:
        os.replace(staged_path, local_path)
    except OSError as exc:
        logger.debug("Failed to publish staged TCP 6000 file %s -> %s: %s", staged_path, local_path, exc)
        with suppress(OSError):
            staged_path.unlink(missing_ok=True)
        if raise_on_transient:
            raise TunnelTransientError(f"Failed to publish staged TCP 6000 file: {exc}") from exc
        return None
    return remote_path


_T = TypeVar("_T")


class _ContinueType:
    pass


_CONTINUE = _ContinueType()


def _drain_worker_exception(worker: asyncio.Future[Any]) -> None:
    """Consume any exception on an abandoned executor worker so asyncio does not warn."""
    if not worker.cancelled():
        worker.exception()


def _is_timeout_error(exc: BaseException) -> bool:
    return isinstance(exc, TimeoutError) or "timed out" in str(exc).lower()


async def _run_serialized_tunnel_call(
    ip_address: str,
    timeout: float,
    worker_fn: Callable[[float, threading.Event, TunnelCapability | None], _T],
    *,
    check_cached: Callable[[TunnelCapability], _T | _ContinueType],
    on_backoff: _T,
    on_timeout: _T,
    record_backoff_on_timeout: bool = False,
    reject_past_deadline: bool = False,
) -> _T:
    """Run a blocking tunnel operation serialized by the per-IP lock.

    Checks the capability cache and transient backoff both before and under the
    lock so queued callers never repeat a refusal or transient failure recorded
    by the active owner. Lock ownership stays with the executor worker until it
    finishes so timeout/cancellation cannot open a second concurrent socket.
    """
    cached = get_cached_tunnel_capability(ip_address)
    if cached is not None:
        short = check_cached(cached)
        if not isinstance(short, _ContinueType):
            return short
    if _in_transient_backoff(ip_address):
        return on_backoff

    loop = asyncio.get_running_loop()
    lock = _tunnel_lock(loop, ip_address)
    cancel = threading.Event()
    overall_deadline = time.monotonic() + timeout

    lock_budget = overall_deadline - time.monotonic()
    if lock_budget <= 0:
        return on_timeout
    try:
        async with asyncio.timeout(lock_budget):
            await lock.acquire()
    except TimeoutError:
        return on_timeout

    cached_under_lock = get_cached_tunnel_capability(ip_address)
    if cached_under_lock is not None:
        short = check_cached(cached_under_lock)
        if not isinstance(short, _ContinueType):
            lock.release()
            return short
    if _in_transient_backoff(ip_address):
        lock.release()
        return on_backoff

    remaining_budget = overall_deadline - time.monotonic()
    if remaining_budget <= 0:
        lock.release()
        return on_timeout

    try:
        worker = loop.run_in_executor(_tunnel_executor, worker_fn, overall_deadline, cancel, cached_under_lock)
    except BaseException:
        lock.release()
        raise

    worker.add_done_callback(lambda _fut: lock.release())

    try:
        async with asyncio.timeout(remaining_budget):
            result = await asyncio.shield(worker)
    except asyncio.CancelledError:
        cancel.set()
        worker.add_done_callback(_drain_worker_exception)
        raise
    except TimeoutError:
        cancel.set()
        if record_backoff_on_timeout:
            _record_transient_backoff(ip_address)
        worker.add_done_callback(_drain_worker_exception)
        return on_timeout

    if reject_past_deadline and time.monotonic() >= overall_deadline:
        return on_timeout
    return result


async def find_internal_3mf_async(
    ip_address: str,
    access_code: str,
    filenames: list[str],
    *,
    remote_paths: list[str] | None = None,
    printer_model: str | None = None,
    connect_timeout: float = 5.0,
    command_timeout: float = 10.0,
    timeout: float = 15.0,
) -> str | None:
    """Check without transferring data whether *filenames* is downloadable over TCP 6000.

    Used by the connection diagnostic. Intentionally stricter than
    :func:`download_internal_3mf_async` when ``allow_internal_model_download``
    is omitted by firmware: older H2C/P2S firmware answers ``LIST_INFO``
    successfully while rejecting ``FILE_DOWNLOAD`` with ``result=2``, so a
    read-only diagnostic only reports reachable once firmware either explicitly
    advertises ``allow_internal_model_download: true`` or a real download has
    already succeeded on this IP (which records ``True`` in the capability cache).
    """
    if not supports_tunnel_media(printer_model) or not ip_address or not access_code:
        return None

    direct_paths, explicit_only = _build_direct_paths(filenames, remote_paths)
    if not direct_paths:
        return None

    def _probe(deadline: float, cancel: threading.Event, _cached: TunnelCapability | None) -> str | None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        client = BambuTunnelClient(
            ip_address,
            access_code,
            connect_timeout=min(connect_timeout, remaining),
            command_timeout=min(command_timeout, remaining),
        )
        try:
            try:
                client.connect(cancel_event=cancel)
                cap = client.query_media_ability(cancel_event=cancel, deadline=deadline)
            except TunnelCancelled:
                return None
            except Exception as exc:
                _handle_probe_connect_error(ip_address, exc)
                return None

            cap = _merge_and_cache_capability(ip_address, cap)
            if not (cap.supported and cap.has_internal_storage and cap.allow_internal_model_download is True):
                return None

            listed = client.list_internal_models(cap.storages, cancel_event=cancel, deadline=deadline)
            listed_by_path = {item.path: item.path for item in listed}
            for candidate in direct_paths:
                if candidate in listed_by_path:
                    return candidate
            if explicit_only:
                return None
            match = _match_listed_model(listed, filenames)
            return match.path if match is not None else None
        except TunnelCancelled:
            return None
        except Exception as exc:
            logger.debug("TCP 6000 diagnostic listing failed on %s: %s", ip_address, exc)
            return None
        finally:
            client.close()

    # Only skip on conclusive negatives so an omitted flag can be refreshed
    # on subsequent diagnostic runs if firmware later advertises True.
    return await _run_serialized_tunnel_call(
        ip_address,
        timeout,
        _probe,
        check_cached=lambda cap: None if not cap.can_download_internal_models else _CONTINUE,
        on_backoff=None,
        on_timeout=None,
        reject_past_deadline=True,
    )


async def probe_tunnel_capability_async(
    ip_address: str,
    access_code: str,
    *,
    printer_model: str | None = None,
    connect_timeout: float = 5.0,
    command_timeout: float = 8.0,
    timeout: float = 10.0,
) -> TunnelCapability | None:
    """Return cached or freshly probed TCP 6000 media capability, or ``None``.

    Returns ``None`` immediately for models without a TCP 6000 media tunnel
    (never probing A1/P1 camera ports or Gen-1 X1 models), missing credentials,
    active transient backoff, or transient probe failures/timeouts.
    """
    if not supports_tunnel_media(printer_model) or not ip_address or not access_code:
        return None

    def _probe(deadline: float, cancel: threading.Event, _cached: TunnelCapability | None) -> TunnelCapability | None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _record_transient_backoff(ip_address)
            return None
        client = BambuTunnelClient(
            ip_address,
            access_code,
            connect_timeout=min(connect_timeout, remaining),
            command_timeout=min(command_timeout, remaining),
        )
        try:
            client.connect(cancel_event=cancel)
            cap = client.query_media_ability(cancel_event=cancel, deadline=deadline)
            return _merge_and_cache_capability(ip_address, cap)
        except TunnelCancelled:
            return None
        except Exception as exc:
            _handle_probe_connect_error(ip_address, exc)
            return None
        finally:
            client.close()

    return await _run_serialized_tunnel_call(
        ip_address,
        timeout,
        _probe,
        check_cached=lambda cap: cap,
        on_backoff=None,
        on_timeout=None,
        record_backoff_on_timeout=True,
    )


async def list_internal_models_async(
    ip_address: str,
    access_code: str,
    *,
    printer_model: str | None = None,
    connect_timeout: float = 5.0,
    command_timeout: float = 15.0,
    timeout: float = 20.0,
) -> TunnelModelListResult:
    """List ``.3mf`` models on internal printer storage over TCP port 6000.

    Reuses the per-IP tunnel lock, capability cache, and transient backoff.
    Matches :func:`find_internal_3mf_async` by requiring
    ``allow_internal_model_download is True`` so firmware that refuses
    ``FILE_DOWNLOAD`` is reported unavailable instead of listing un-readable
    files.
    """
    unavailable = TunnelModelListResult(files=[], available=False)
    timed_out = TunnelModelListResult(files=[], available=False, timed_out=True)
    if not supports_tunnel_media(printer_model) or not ip_address or not access_code:
        return unavailable

    def _list(deadline: float, cancel: threading.Event, initial_cap: TunnelCapability | None) -> TunnelModelListResult:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return timed_out
        client = BambuTunnelClient(
            ip_address,
            access_code,
            connect_timeout=min(connect_timeout, remaining),
            command_timeout=min(command_timeout, remaining),
        )
        try:
            try:
                client.connect(cancel_event=cancel)
                if (
                    initial_cap is not None
                    and initial_cap.supported
                    and initial_cap.has_internal_storage
                    and initial_cap.allow_internal_model_download is True
                ):
                    cap = initial_cap
                else:
                    live_cap = client.query_media_ability(cancel_event=cancel, deadline=deadline)
                    cap = _merge_and_cache_capability(ip_address, live_cap)
            except TunnelCancelled:
                return timed_out
            except Exception as exc:
                _handle_probe_connect_error(ip_address, exc)
                return TunnelModelListResult(files=[], available=False, timed_out=_is_timeout_error(exc))

            if not (cap.supported and cap.has_internal_storage and cap.allow_internal_model_download is True):
                return unavailable

            listed = client.list_internal_models(cap.storages, cancel_event=cancel, deadline=deadline)
            return TunnelModelListResult(files=listed, available=True)
        except TunnelCancelled:
            return timed_out
        except Exception as exc:
            logger.debug("TCP 6000 internal model listing failed on %s: %s", ip_address, exc)
            return TunnelModelListResult(files=[], available=False, timed_out=_is_timeout_error(exc))
        finally:
            client.close()

    return await _run_serialized_tunnel_call(
        ip_address,
        timeout,
        _list,
        check_cached=lambda cap: unavailable if not cap.can_download_internal_models else _CONTINUE,
        on_backoff=unavailable,
        on_timeout=timed_out,
    )
