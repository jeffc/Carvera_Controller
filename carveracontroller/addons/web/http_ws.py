"""Zero-dependency asyncio HTTP/1.1 + RFC 6455 WebSocket server.

Implements static file serving with canonical path-traversal guards, JSON/binary
API routing, streaming multipart/form-data file uploads (to avoid buffering
large G-code files in memory), and full RFC 6455 WebSockets with backpressure
coalescing for live telemetry ticks.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import mimetypes
import os
import re
import struct
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from typing import Any
from urllib.parse import parse_qs, unquote

logger = logging.getLogger(__name__)

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_DEFAULT_MAX_BODY = 16 * 1024 * 1024  # 16 MB for normal JSON/API bodies
_DEFAULT_MAX_UPLOAD = 200 * 1024 * 1024  # 200 MB for streaming multipart uploads
_BOUNDARY_RE = re.compile(r'boundary=(?:"([^"]+)"|([^;\s]+))', re.IGNORECASE)
_NAME_RE = re.compile(r'name="([^"]+)"')
_FILENAME_RE = re.compile(r'filename="([^"]*)"')

_EXTRA_MIME_TYPES = {
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
}

_STATUS_REASONS = {
    101: "Switching Protocols",
    200: "OK",
    201: "Created",
    204: "No Content",
    302: "Found",
    304: "Not Modified",
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    409: "Conflict",
    413: "Payload Too Large",
    500: "Internal Server Error",
    503: "Service Unavailable",
}


@dataclass
class UploadedFile:
    """Metadata and temporary disk path for a streamed multipart upload."""

    field_name: str
    filename: str
    temp_path: str
    size: int
    content_type: str = "application/octet-stream"


@dataclass
class HttpRequest:
    """Parsed HTTP request passed to route handlers."""

    method: str
    path: str
    raw_target: str
    query: dict[str, list[str]]
    headers: dict[str, str]
    cookies: dict[str, str]
    body: bytes = b""
    client_addr: tuple[str, int] | None = None
    form_fields: dict[str, str] = field(default_factory=dict)
    uploaded_files: dict[str, UploadedFile] = field(default_factory=dict)
    path_params: dict[str, str] = field(default_factory=dict)

    def json(self) -> Any:
        """Decode the request body as JSON (returns {} for empty bodies)."""
        if not self.body:
            return {}
        return json.loads(self.body.decode("utf-8"))

    def query_param(self, name: str, default: str = "") -> str:
        """Return the first value for query parameter *name*, or *default*."""
        values = self.query.get(name)
        return values[0] if values else default

    def cleanup_uploads(self) -> None:
        """Remove any temporary files staged during multipart parsing."""
        for uploaded in self.uploaded_files.values():
            try:
                if uploaded.temp_path and os.path.exists(uploaded.temp_path):
                    os.remove(uploaded.temp_path)
            except OSError:
                pass


@dataclass
class HttpResponse:
    """HTTP response object returned by handlers."""

    status: int = 200
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    extra_headers: list[tuple[str, str]] = field(default_factory=list)
    file_path: str | None = None
    content_type: str | None = None


def json_response(data: Any, status: int = 200, headers: dict[str, str] | None = None) -> HttpResponse:
    """Build a UTF-8 JSON HttpResponse."""
    payload = json.dumps(data, separators=(",", ":")).encode("utf-8")
    resp_headers = {"Cache-Control": "no-store"}
    if headers:
        resp_headers.update(headers)
    return HttpResponse(
        status=status,
        body=payload,
        headers=resp_headers,
        content_type="application/json; charset=utf-8",
    )


def text_response(text: str, status: int = 200, content_type: str = "text/plain; charset=utf-8") -> HttpResponse:
    """Build a UTF-8 plain text HttpResponse."""
    return HttpResponse(status=status, body=text.encode("utf-8"), content_type=content_type)


def redirect_response(location: str, extra_headers: list[tuple[str, str]] | None = None) -> HttpResponse:
    """Build an HTTP 302 redirect response."""
    return HttpResponse(
        status=302,
        headers={"Location": location, "Cache-Control": "no-store"},
        extra_headers=extra_headers or [],
    )


def safe_join_under_root(root_dir: str, rel_path: str) -> str | None:
    """Resolve *rel_path* strictly beneath *root_dir*, returning None on escape attempts."""
    if not root_dir:
        return None
    root_real = os.path.realpath(root_dir)
    if not os.path.isdir(root_real):
        return None

    # Normalize URL separators and reject null bytes or leading slashes
    cleaned = unquote(rel_path or "").replace("\\", "/").lstrip("/")
    if "\x00" in cleaned:
        return None

    candidate = os.path.realpath(os.path.join(root_real, cleaned))
    try:
        common = os.path.commonpath([root_real, candidate])
    except ValueError:
        return None
    if common != root_real:
        return None
    return candidate


def guess_mime_type(path: str) -> str:
    """Return a clean MIME type string for *path*."""
    ext = os.path.splitext(path)[1].lower()
    if ext in _EXTRA_MIME_TYPES:
        return _EXTRA_MIME_TYPES[ext]
    guessed, _enc = mimetypes.guess_type(path)
    return guessed or "application/octet-stream"


def static_file_response(
    root_dir: str,
    rel_path: str,
    *,
    download_name: str | None = None,
    cache_control: str = "no-cache",
) -> HttpResponse:
    """Serve a file safely from *root_dir*, returning 403/404 if invalid or missing."""
    resolved = safe_join_under_root(root_dir, rel_path)
    if resolved is None:
        return json_response({"error": "Forbidden"}, status=403)
    if not os.path.isfile(resolved):
        return json_response({"error": "Not found"}, status=404)

    headers = {"Cache-Control": cache_control}
    if download_name:
        safe_name = os.path.basename(download_name).replace('"', "_")
        headers["Content-Disposition"] = f'attachment; filename="{safe_name}"'

    return HttpResponse(
        status=200,
        file_path=resolved,
        headers=headers,
        content_type=guess_mime_type(resolved),
    )


def _encode_ws_frame(opcode: int, payload: bytes) -> bytes:
    """Encode an unmasked server-to-client RFC 6455 WebSocket frame."""
    header = bytearray([0x80 | (opcode & 0x0F)])
    length = len(payload)
    if length < 126:
        header.append(length)
    elif length <= 0xFFFF:
        header.append(126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", length))
    return bytes(header) + payload


class WebSocketClient:
    """Represents a single connected WebSocket client with bounded outbound queue."""

    def __init__(
        self,
        client_id: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        self.client_id = client_id
        self._reader = reader
        self._writer = writer
        self._loop = loop
        self.closed = False
        self.diagnose_subscribed = False
        self.remote_addr = writer.get_extra_info("peername")
        self._send_queue: asyncio.Queue[tuple[str | None, int, bytes] | None] = asyncio.Queue(maxsize=64)
        # Stores the most recent coalesced payload by key so rapid state ticks
        # never accumulate lag on a slow Wi-Fi mobile client.
        self._coalesced: dict[str, tuple[int, bytes]] = {}
        self._coalesced_scheduled: set[str] = set()
        self._writer_task: asyncio.Task[None] | None = None

    def start_writer(self) -> None:
        """Start the background asyncio frame writer task."""
        self._writer_task = self._loop.create_task(self._write_loop())

    async def _write_loop(self) -> None:
        try:
            while not self.closed:
                item = await self._send_queue.get()
                if item is None:
                    break
                coalesce_key, opcode, payload = item
                if coalesce_key is not None:
                    self._coalesced_scheduled.discard(coalesce_key)
                    latest = self._coalesced.pop(coalesce_key, None)
                    if latest is not None:
                        opcode, payload = latest
                frame = _encode_ws_frame(opcode, payload)
                self._writer.write(frame)
                await self._writer.drain()
        except (ConnectionError, asyncio.CancelledError, OSError):
            pass
        finally:
            self.closed = True

    def send_text(self, text: str, *, coalesce_key: str | None = None) -> None:
        """Queue a text WebSocket frame (thread-safe)."""
        if self.closed:
            return
        payload = text.encode("utf-8")
        self._loop.call_soon_threadsafe(self._enqueue_frame, coalesce_key, 0x1, payload)

    def send_pong(self, payload: bytes) -> None:
        """Queue a WebSocket pong frame in response to ping."""
        if self.closed:
            return
        self._enqueue_frame(None, 0xA, payload[:125])

    def _enqueue_frame(self, coalesce_key: str | None, opcode: int, payload: bytes) -> None:
        if self.closed:
            return
        if coalesce_key is not None:
            self._coalesced[coalesce_key] = (opcode, payload)
            if coalesce_key in self._coalesced_scheduled:
                return
            self._coalesced_scheduled.add(coalesce_key)
        try:
            self._send_queue.put_nowait((coalesce_key, opcode, payload))
        except asyncio.QueueFull:
            # Drop oldest uncoalesced entry only if overloaded, or mark client stalled
            if coalesce_key is not None:
                self._coalesced_scheduled.discard(coalesce_key)
            logger.debug("WebSocket send queue full for client %s; dropping frame", self.client_id)

    async def close(self, code: int = 1000, reason: str = "") -> None:
        """Send a close frame and tear down the underlying transport."""
        if self.closed:
            return
        self.closed = True
        try:
            payload = struct.pack("!H", code) + reason.encode("utf-8")[:123]
            self._writer.write(_encode_ws_frame(0x8, payload))
            await asyncio.wait_for(self._writer.drain(), timeout=0.5)
        except Exception:
            pass
        try:
            self._send_queue.put_nowait(None)
        except asyncio.QueueFull:
            pass
        if self._writer_task is not None and not self._writer_task.done():
            self._writer_task.cancel()
        try:
            self._writer.close()
        except Exception:
            pass

    async def read_message(self) -> tuple[int, bytes] | None:
        """Read one complete (possibly fragmented) client WebSocket message.

        Returns (opcode, payload) for text/binary messages, or None on EOF/close.
        Automatically responds to ping frames.
        """
        fragments: list[bytes] = []
        msg_opcode: int | None = None
        total_len = 0

        while not self.closed:
            hdr = await self._read_exact(2)
            if hdr is None:
                return None
            b0, b1 = hdr[0], hdr[1]
            fin = bool(b0 & 0x80)
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            length = b1 & 0x7F

            if length == 126:
                ext = await self._read_exact(2)
                if ext is None:
                    return None
                length = struct.unpack("!H", ext)[0]
            elif length == 127:
                ext = await self._read_exact(8)
                if ext is None:
                    return None
                length = struct.unpack("!Q", ext)[0]

            if length > _DEFAULT_MAX_BODY:
                await self.close(1009, "Message too big")
                return None
            # Also enforce cumulative fragmented message size limit on data frames
            if opcode in (0x0, 0x1, 0x2):
                next_total = length if opcode in (0x1, 0x2) else total_len + length
                if next_total > _DEFAULT_MAX_BODY:
                    await self.close(1009, "Fragmented message too big")
                    return None

            # RFC 6455 requires client-to-server frames to be masked
            if not masked:
                await self.close(1002, "Client frame must be masked")
                return None
            mask_key = await self._read_exact(4)
            if mask_key is None:
                return None
            payload = await self._read_exact(length) if length > 0 else b""
            if payload is None:
                return None

            unmasked = bytes(payload[i] ^ mask_key[i & 3] for i in range(len(payload)))

            # Control frames may appear interleaved between data fragments
            if opcode == 0x8:
                return None
            if opcode == 0x9:
                self.send_pong(unmasked)
                continue
            if opcode == 0xA:
                continue

            if opcode in (0x1, 0x2):
                msg_opcode = opcode
                fragments = [unmasked]
                total_len = len(unmasked)
            elif opcode == 0x0:
                if msg_opcode is None:
                    await self.close(1002, "Unexpected continuation frame")
                    return None
                fragments.append(unmasked)
                total_len += len(unmasked)
            else:
                await self.close(1003, "Unsupported opcode")
                return None

            if fin and msg_opcode is not None:
                return msg_opcode, b"".join(fragments)
        return None

    async def _read_exact(self, n: int) -> bytes | None:
        if n == 0:
            return b""
        try:
            return await self._reader.readexactly(n)
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            return None


HttpHandler = Callable[[HttpRequest], Awaitable[HttpResponse] | HttpResponse]


class HttpWsServer:
    """Lightweight asyncio HTTP/1.1 + WebSocket server supporting path params & uploads."""

    def __init__(
        self,
        host: str,
        port: int,
        *,
        on_ws_connect: Callable[[WebSocketClient], Awaitable[None] | None] | None = None,
        on_ws_message: Callable[[WebSocketClient, str], Awaitable[None] | None] | None = None,
        on_ws_disconnect: Callable[[WebSocketClient], Awaitable[None] | None] | None = None,
        ws_auth_check: Callable[[HttpRequest], HttpResponse | None] | None = None,
        http_middleware: Callable[[HttpRequest, HttpHandler], Awaitable[HttpResponse]] | None = None,
        max_upload_bytes: int = _DEFAULT_MAX_UPLOAD,
    ) -> None:
        self.host = host
        self.port = port
        self.bound_port: int = port
        self._routes: list[tuple[str, str, re.Pattern[str] | None, HttpHandler]] = []
        self._prefix_routes: list[tuple[str, str, HttpHandler]] = []
        self._on_ws_connect = on_ws_connect
        self._on_ws_message = on_ws_message
        self._on_ws_disconnect = on_ws_disconnect
        self._ws_auth_check = ws_auth_check
        self._http_middleware = http_middleware
        self._max_upload_bytes = max_upload_bytes

        self._server: asyncio.AbstractServer | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ws_clients: dict[str, WebSocketClient] = {}
        self._ws_seq = 0
        self._connection_tasks: set[asyncio.Task[None]] = set()

    def add_route(self, method: str, pattern: str, handler: HttpHandler) -> None:
        """Register an exact or regex-parameterized route (e.g. '/api/files/{name}')."""
        method_u = method.upper()
        if "{" in pattern:
            regex_str = re.sub(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", r"(?P<\1>[^/]+)", pattern)
            compiled = re.compile(f"^{regex_str}$")
            self._routes.append((method_u, pattern, compiled, handler))
        else:
            self._routes.append((method_u, pattern, None, handler))

    def add_prefix_route(self, method: str, prefix: str, handler: HttpHandler) -> None:
        """Register a prefix route (e.g. '/assets/probing/')."""
        self._prefix_routes.append((method.upper(), prefix, handler))

    @property
    def ws_clients(self) -> list[WebSocketClient]:
        """Return a snapshot list of active WebSocket clients."""
        return [c for c in self._ws_clients.values() if not c.closed]

    async def start(self) -> int:
        """Start listening on host:port and return the actual bound port."""
        self._loop = asyncio.get_running_loop()
        self._server = await asyncio.start_server(
            self._handle_connection,
            host=self.host,
            port=self.port,
            reuse_address=True,
        )
        sockets = self._server.sockets
        if sockets:
            self.bound_port = sockets[0].getsockname()[1]
        return self.bound_port

    async def stop(self) -> None:
        """Close all WebSocket clients, stop listening, and wait for open handlers."""
        if self._server is not None:
            self._server.close()
            try:
                await asyncio.wait_for(self._server.wait_closed(), timeout=2.0)
            except Exception:
                pass
            self._server = None

        clients = list(self._ws_clients.values())
        self._ws_clients.clear()
        for client in clients:
            await client.close(1001, "Server stopping")

        for task in list(self._connection_tasks):
            if not task.done():
                task.cancel()
        if self._connection_tasks:
            await asyncio.gather(*self._connection_tasks, return_exceptions=True)
        self._connection_tasks.clear()

    def broadcast_text(
        self,
        text: str,
        *,
        coalesce_key: str | None = None,
        predicate: Callable[[WebSocketClient], bool] | None = None,
    ) -> None:
        """Broadcast a text frame to matching connected WebSocket clients (thread-safe)."""
        for client in list(self._ws_clients.values()):
            if client.closed:
                continue
            if predicate is not None and not predicate(client):
                continue
            client.send_text(text, coalesce_key=coalesce_key)

    async def _handle_connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._connection_tasks.add(task)
        try:
            await self._process_connection(reader, writer)
        finally:
            if task is not None:
                self._connection_tasks.discard(task)
            try:
                writer.close()
            except Exception:
                pass

    async def _process_connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        client_addr = (peer[0], peer[1]) if isinstance(peer, tuple) and len(peer) >= 2 else None

        while True:
            req_line_raw = await self._read_line(reader)
            if req_line_raw is None:
                return
            req_line = req_line_raw.decode("latin-1").strip("\r\n")
            if not req_line:
                continue

            parts = req_line.split(" ", 2)
            if len(parts) != 3:
                await self._write_response(writer, json_response({"error": "Malformed request line"}, status=400))
                return
            method, raw_target, _version = parts
            method = method.upper()

            headers: dict[str, str] = {}
            while True:
                hline_raw = await self._read_line(reader)
                if hline_raw is None:
                    return
                hline = hline_raw.decode("latin-1").strip("\r\n")
                if not hline:
                    break
                if ":" in hline:
                    k, v = hline.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            # Parse path, query string, and cookies
            if "?" in raw_target:
                raw_path, raw_qs = raw_target.split("?", 1)
                query = parse_qs(raw_qs, keep_blank_values=True)
            else:
                raw_path = raw_target
                query = {}
            path = unquote(raw_path)

            cookies: dict[str, str] = {}
            if "cookie" in headers:
                jar = SimpleCookie()
                try:
                    jar.load(headers["cookie"])
                    for k, morsel in jar.items():
                        cookies[k] = morsel.value
                except Exception:
                    pass

            # Check for RFC 6455 WebSocket upgrade
            if method == "GET" and headers.get("upgrade", "").lower() == "websocket":
                req = HttpRequest(
                    method=method,
                    path=path,
                    raw_target=raw_target,
                    query=query,
                    headers=headers,
                    cookies=cookies,
                    client_addr=client_addr,
                )
                await self._handle_websocket_upgrade(req, reader, writer)
                return

            content_type = headers.get("content-type", "")
            content_len = 0
            if "content-length" in headers:
                try:
                    content_len = int(headers["content-length"])
                except ValueError:
                    await self._write_response(writer, json_response({"error": "Invalid Content-Length"}, status=400))
                    return

            form_fields: dict[str, str] = {}
            uploaded_files: dict[str, UploadedFile] = {}
            body = b""

            if "multipart/form-data" in content_type.lower() and content_len > 0:
                if content_len > self._max_upload_bytes:
                    await self._write_response(writer, json_response({"error": "Upload too large"}, status=413))
                    return
                try:
                    form_fields, uploaded_files = await self._parse_multipart_stream(
                        reader, content_type, content_len
                    )
                except ValueError as exc:
                    await self._write_response(writer, json_response({"error": str(exc)}, status=400))
                    return
            elif content_len > 0:
                if content_len > _DEFAULT_MAX_BODY:
                    await self._write_response(writer, json_response({"error": "Payload too large"}, status=413))
                    return
                try:
                    body = await reader.readexactly(content_len)
                except asyncio.IncompleteReadError:
                    return

            req = HttpRequest(
                method=method,
                path=path,
                raw_target=raw_target,
                query=query,
                headers=headers,
                cookies=cookies,
                body=body,
                client_addr=client_addr,
                form_fields=form_fields,
                uploaded_files=uploaded_files,
            )

            try:
                response = await self._dispatch_http(req)
            except Exception as exc:
                logger.exception("Unhandled error handling %s %s", method, path)
                response = json_response({"error": str(exc)}, status=500)
            finally:
                req.cleanup_uploads()

            conn_hdr = headers.get("connection", "").lower()
            close_conn = conn_hdr == "close" or (_version == "HTTP/1.0" and conn_hdr != "keep-alive")
            await self._write_response(writer, response, close_conn=close_conn)
            if close_conn:
                return

    async def _read_line(self, reader: asyncio.StreamReader) -> bytes | None:
        try:
            line = await reader.readline()
            return line if line else None
        except (ConnectionError, OSError, asyncio.IncompleteReadError, ValueError):
            return None

    async def _parse_multipart_stream(
        self,
        reader: asyncio.StreamReader,
        content_type: str,
        content_len: int,
    ) -> tuple[dict[str, str], dict[str, UploadedFile]]:
        """Stream multipart/form-data to temporary files without holding payloads in RAM."""
        match = _BOUNDARY_RE.search(content_type)
        if not match:
            raise ValueError("Missing multipart boundary")
        boundary = (match.group(1) or match.group(2)).encode("latin-1")
        delim = b"\r\n--" + boundary
        first_delim = b"--" + boundary

        form_fields: dict[str, str] = {}
        uploaded_files: dict[str, UploadedFile] = {}
        remaining = content_len

        async def _read_chunk() -> bytes:
            nonlocal remaining
            if remaining <= 0:
                return b""
            to_read = min(65536, remaining)
            data = await reader.read(to_read)
            if not data:
                raise ValueError("Unexpected EOF during multipart upload")
            remaining -= len(data)
            return data

        buf = b""
        # Advance to initial boundary
        while first_delim not in buf:
            chunk = await _read_chunk()
            if not chunk:
                raise ValueError("Multipart start boundary not found")
            buf += chunk
            if len(buf) > 256 * 1024 and first_delim not in buf:
                raise ValueError("Invalid multipart preamble")

        idx = buf.index(first_delim)
        buf = buf[idx + len(first_delim) :]

        try:
            while True:
                # Need at least 2 bytes to check "--" (final boundary) or "\r\n"
                while len(buf) < 2:
                    chunk = await _read_chunk()
                    if not chunk:
                        break
                    buf += chunk
                if buf.startswith(b"--"):
                    break
                if buf.startswith(b"\r\n"):
                    buf = buf[2:]
                elif buf.startswith(b"\n"):
                    buf = buf[1:]

                # Read part headers up to \r\n\r\n
                while b"\r\n\r\n" not in buf:
                    chunk = await _read_chunk()
                    if not chunk:
                        raise ValueError("Incomplete multipart part headers")
                    buf += chunk
                    if len(buf) > 65536 and b"\r\n\r\n" not in buf:
                        raise ValueError("Multipart headers too large")

                hdr_end = buf.index(b"\r\n\r\n")
                raw_hdrs = buf[:hdr_end].decode("utf-8", errors="replace")
                buf = buf[hdr_end + 4 :]

                disposition = ""
                part_ct = "application/octet-stream"
                for line in raw_hdrs.split("\r\n"):
                    if ":" in line:
                        k, v = line.split(":", 1)
                        kl = k.strip().lower()
                        if kl == "content-disposition":
                            disposition = v.strip()
                        elif kl == "content-type":
                            part_ct = v.strip()

                name_m = _NAME_RE.search(disposition)
                field_name = name_m.group(1) if name_m else "file"
                file_m = _FILENAME_RE.search(disposition)

                if file_m is not None:
                    filename = file_m.group(1)
                    fd, tmp_path = tempfile.mkstemp(prefix="carvera_upload_")
                    os.close(fd)
                    size = 0
                    with open(tmp_path, "wb") as out_f:
                        while True:
                            pos = buf.find(delim)
                            if pos != -1:
                                out_f.write(buf[:pos])
                                size += pos
                                # Strip leading \r\n so next loop starts right after "--boundary"
                                buf = buf[pos + len(delim) :]
                                break
                            # Keep tail bytes that could match a split boundary across chunks
                            keep = len(delim) - 1
                            if len(buf) > keep:
                                flush_len = len(buf) - keep
                                out_f.write(buf[:flush_len])
                                size += flush_len
                                buf = buf[flush_len:]
                            chunk = await _read_chunk()
                            if not chunk:
                                raise ValueError("Missing closing multipart boundary")
                            buf += chunk
                    uploaded_files[field_name] = UploadedFile(
                        field_name=field_name,
                        filename=filename,
                        temp_path=tmp_path,
                        size=size,
                        content_type=part_ct,
                    )
                else:
                    # Small text form field buffered up to 256 KB
                    field_chunks = bytearray()
                    while True:
                        pos = buf.find(delim)
                        if pos != -1:
                            field_chunks.extend(buf[:pos])
                            buf = buf[pos + len(delim) :]
                            break
                        keep = len(delim) - 1
                        if len(buf) > keep:
                            flush_len = len(buf) - keep
                            field_chunks.extend(buf[:flush_len])
                            buf = buf[flush_len:]
                        if len(field_chunks) > 256 * 1024:
                            raise ValueError("Form field too large")
                        chunk = await _read_chunk()
                        if not chunk:
                            raise ValueError("Missing closing multipart boundary")
                        buf += chunk
                    form_fields[field_name] = field_chunks.decode("utf-8", errors="replace")
        except Exception:
            for uploaded in uploaded_files.values():
                try:
                    os.remove(uploaded.temp_path)
                except OSError:
                    pass
            raise

        return form_fields, uploaded_files

    async def _dispatch_http(self, req: HttpRequest) -> HttpResponse:
        matched_handler: HttpHandler | None = None
        path_params: dict[str, str] = {}

        for method, pattern, compiled, handler in self._routes:
            if method != req.method:
                continue
            if compiled is None:
                if req.path == pattern:
                    matched_handler = handler
                    break
            else:
                m = compiled.match(req.path)
                if m:
                    path_params = m.groupdict()
                    matched_handler = handler
                    break

        if matched_handler is None:
            for method, prefix, handler in self._prefix_routes:
                if method == req.method and req.path.startswith(prefix):
                    matched_handler = handler
                    break

        if matched_handler is None:
            async def _not_found(_req: HttpRequest) -> HttpResponse:
                return json_response({"error": "Not found"}, status=404)

            handler_to_call: HttpHandler = _not_found
        else:
            if path_params:
                req.path_params = path_params
            handler_to_call = matched_handler

        async def _call(r: HttpRequest) -> HttpResponse:
            res = handler_to_call(r)
            if asyncio.iscoroutine(res) or isinstance(res, Awaitable):
                return await res
            return res

        if self._http_middleware is not None:
            return await self._http_middleware(req, _call)
        return await _call(req)

    async def _write_response(
        self,
        writer: asyncio.StreamWriter,
        resp: HttpResponse,
        *,
        close_conn: bool = False,
    ) -> None:
        reason = _STATUS_REASONS.get(resp.status, "OK")
        headers = dict(resp.headers)
        if resp.content_type and "Content-Type" not in headers:
            headers["Content-Type"] = resp.content_type

        if resp.file_path is not None:
            file_size = os.path.getsize(resp.file_path)
            headers["Content-Length"] = str(file_size)
        else:
            headers["Content-Length"] = str(len(resp.body))

        headers["Connection"] = "close" if close_conn else "keep-alive"

        head_lines = [f"HTTP/1.1 {resp.status} {reason}"]
        for k, v in headers.items():
            head_lines.append(f"{k}: {v}")
        for k, v in resp.extra_headers:
            head_lines.append(f"{k}: {v}")
        head_bytes = ("\r\n".join(head_lines) + "\r\n\r\n").encode("latin-1")

        try:
            writer.write(head_bytes)
            if resp.file_path is not None:
                with open(resp.file_path, "rb") as f:
                    while True:
                        chunk = f.read(65536)
                        if not chunk:
                            break
                        writer.write(chunk)
                        await writer.drain()
            elif resp.body:
                writer.write(resp.body)
            await writer.drain()
        except (ConnectionError, OSError):
            pass

    async def _handle_websocket_upgrade(
        self,
        req: HttpRequest,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        if self._ws_auth_check is not None:
            deny_resp = self._ws_auth_check(req)
            if deny_resp is not None:
                await self._write_response(writer, deny_resp, close_conn=True)
                return

        ws_key = req.headers.get("sec-websocket-key", "")
        if not ws_key:
            await self._write_response(writer, json_response({"error": "Missing Sec-WebSocket-Key"}, status=400))
            return

        accept_raw = hashlib.sha1((ws_key + _WS_GUID).encode("latin-1")).digest()
        accept_b64 = base64.b64encode(accept_raw).decode("latin-1")

        handshake = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept_b64}\r\n"
            "\r\n"
        ).encode("latin-1")

        writer.write(handshake)
        await writer.drain()

        assert self._loop is not None
        self._ws_seq += 1
        client_id = f"ws-{self._ws_seq}"
        client = WebSocketClient(client_id, reader, writer, self._loop)
        self._ws_clients[client_id] = client
        client.start_writer()

        try:
            if self._on_ws_connect is not None:
                res = self._on_ws_connect(client)
                if isinstance(res, Awaitable):
                    await res

            while not client.closed:
                msg = await client.read_message()
                if msg is None:
                    break
                opcode, payload = msg
                if opcode == 0x1 and self._on_ws_message is not None:
                    text = payload.decode("utf-8", errors="replace")
                    res = self._on_ws_message(client, text)
                    if isinstance(res, Awaitable):
                        await res
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("WebSocket loop error for %s", client_id)
        finally:
            self._ws_clients.pop(client_id, None)
            await client.close(1000, "")
            if self._on_ws_disconnect is not None:
                try:
                    res = self._on_ws_disconnect(client)
                    if isinstance(res, Awaitable):
                        await res
                except Exception:
                    logger.exception("Error in on_ws_disconnect for %s", client_id)
