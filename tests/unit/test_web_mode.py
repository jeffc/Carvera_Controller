"""Unit & integration tests for Web Mode (pendant-style embedded HTTP + WS addon)."""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import shutil
import socket
import struct
import tempfile
import threading
import time
import unittest
from typing import Any
from urllib.parse import parse_qs, urlparse

from carveracontroller.addons.probing.operations.ConfigUtils import ConfigUtils
from carveracontroller.addons.web.qr import generate_qr_matrix, qr_matrix_to_luminance_bytes
from carveracontroller.addons.web.server import WebConfig, WebService, get_lan_urls
from carveracontroller.addons.web.session import (
    SessionConflictError,
    SessionError,
    SessionForbiddenError,
    WebSessionAdapter,
    pack_gcode_geometry_binary,
)


class _NoRedirectHandler(http.client.HTTPConnection):
    """Helper HTTP client returning status, headers dict, and decoded body."""


def _http_request(
    host: str,
    port: int,
    method: str,
    path: str,
    *,
    body: bytes | dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    cookie: str = "",
) -> tuple[int, dict[str, str], list[tuple[str, str]], bytes]:
    conn = http.client.HTTPConnection(host, port, timeout=5.0)
    try:
        req_headers = dict(headers or {})
        if cookie:
            req_headers["Cookie"] = cookie
        raw_body: bytes | None = None
        if isinstance(body, dict):
            raw_body = json.dumps(body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        elif body is not None:
            raw_body = body

        conn.request(method, path, body=raw_body, headers=req_headers)
        resp = conn.getresponse()
        data = resp.read()
        hdrs_list = resp.getheaders()
        hdrs_map = {k.lower(): v for k, v in hdrs_list}
        return resp.status, hdrs_map, hdrs_list, data
    finally:
        conn.close()


class _TestWsClient:
    """Minimal pure-stdlib RFC 6455 WebSocket test client supporting masked & fragmented frames."""

    def __init__(self, host: str, port: int, path: str = "/ws", *, cookie: str = "") -> None:
        self.sock = socket.create_connection((host, port), timeout=5.0)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        lines = [
            f"GET {path} HTTP/1.1",
            f"Host: {host}:{port}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
        ]
        if cookie:
            lines.append(f"Cookie: {cookie}")
        req = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")
        self.sock.sendall(req)

        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise AssertionError("Unexpected EOF during WS handshake")
            buf += chunk
        hdr_end = buf.index(b"\r\n\r\n")
        head = buf[:hdr_end].decode("latin-1")
        self._rx_buf = bytearray(buf[hdr_end + 4 :])
        status_line = head.split("\r\n", 1)[0]
        self.handshake_status = int(status_line.split(" ")[1])
        if self.handshake_status == 101:
            expected = base64.b64encode(
                hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("latin-1")).digest()
            ).decode("latin-1")
            if expected not in head:
                raise AssertionError("Invalid Sec-WebSocket-Accept header")

    def close(self) -> None:
        try:
            self.send_frame(0x8, b"", fin=True)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    def send_frame(self, opcode: int, payload: bytes, *, fin: bool = True) -> None:
        b0 = (0x80 if fin else 0x00) | (opcode & 0x0F)
        length = len(payload)
        hdr = bytearray([b0])
        if length < 126:
            hdr.append(0x80 | length)
        elif length <= 0xFFFF:
            hdr.append(0x80 | 126)
            hdr.extend(struct.pack("!H", length))
        else:
            hdr.append(0x80 | 127)
            hdr.extend(struct.pack("!Q", length))
        mask = os.urandom(4)
        hdr.extend(mask)
        masked = bytes(payload[i] ^ mask[i & 3] for i in range(length))
        self.sock.sendall(bytes(hdr) + masked)

    def send_json(self, obj: dict[str, Any]) -> None:
        self.send_frame(0x1, json.dumps(obj).encode("utf-8"), fin=True)

    def _recv_exact(self, n: int) -> bytes:
        while len(self._rx_buf) < n:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise EOFError("WebSocket closed")
            self._rx_buf.extend(chunk)
        out = bytes(self._rx_buf[:n])
        del self._rx_buf[:n]
        return out

    def recv_frame(self, timeout: float = 3.0) -> tuple[int, bytes]:
        self.sock.settimeout(timeout)
        b0, b1 = self._recv_exact(2)
        opcode = b0 & 0x0F
        length = b1 & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._recv_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._recv_exact(8))[0]
        payload = self._recv_exact(length) if length > 0 else b""
        return opcode, payload

    def recv_json(self, predicate=None, timeout: float = 3.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = max(0.1, deadline - time.monotonic())
            opcode, payload = self.recv_frame(timeout=remaining)
            if opcode != 0x1:
                continue
            msg = json.loads(payload.decode("utf-8"))
            if predicate is None or predicate(msg):
                return msg
        raise TimeoutError("Did not receive matching WS JSON message")


class MockSessionAdapter(WebSessionAdapter):
    """In-memory Kivy-free WebSessionAdapter stub for isolated HTTP/WS unit testing."""

    def __init__(self) -> None:
        super().__init__()
        self.lock = threading.Lock()
        self.state: dict[str, Any] = {
            "state": "Idle",
            "connected": True,
            "wx": 10.0,
            "wy": 20.0,
            "wz": -5.0,
            "wa": 0.0,
            "mx": 10.0,
            "my": 20.0,
            "mz": -5.0,
            "ma": 0.0,
            "wcs_name": "G54",
            "jog_mode": "step",
            "jog_speed": 2000,
            "jog_step_xy": "10",
            "jog_step_z": "1",
            "jog_step_a": "90",
            "jog_controls_enabled": True,
            "has_anchor2": True,
            "gcode_version": 1,
            "web": {"local_files_enabled": False},
        }
        self.diag: dict[str, Any] = {"sw_spindle": 0, "st_probe": 0, "st_e_stop": 0}
        self.jogging_allowed = True
        self.cont_starts: list[str] = []
        self.cont_stops = 0
        self.step_calls: list[tuple[str, float | None]] = []
        self.estop_calls = 0
        self.mdi_commands: list[str] = []
        self.uploads: list[dict[str, Any]] = []
        self.previews: list[str] = []
        self.remote_files: dict[str, bytes] = {"/sd/gcodes/job.nc": b"G0 X0 Y0\nG1 X10 F300\n"}
        self.gcode_lines = ["G0 X0 Y0", "G1 X10 Y10 F300", "M30"]

    def get_state_snapshot(self) -> dict[str, Any]:
        with self.lock:
            snap = dict(self.state)
            snap["web"] = {"local_files_enabled": self.is_local_files_enabled()}
            return snap

    def get_diagnose_snapshot(self) -> dict[str, Any]:
        return dict(self.diag)

    def is_jogging_enabled(self) -> bool:
        return self.jogging_allowed

    def _hw_start_continuous_jog(self, direction: str) -> None:
        self.cont_starts.append(direction)

    def _hw_stop_continuous_jog(self) -> None:
        self.cont_stops += 1

    def _hw_step_jog(self, direction: str, speed: float | None = None) -> None:
        self.step_calls.append((direction, speed))

    def set_jog_mode(self, mode: str) -> None:
        self.state["jog_mode"] = mode

    def set_jog_speed(self, speed: int) -> None:
        self.state["jog_speed"] = speed

    def set_jog_steps(self, step_xy: str | None = None, step_z: str | None = None, step_a: str | None = None) -> None:
        if step_xy is not None:
            self.state["jog_step_xy"] = step_xy
        if step_z is not None:
            self.state["jog_step_z"] = step_z
        if step_a is not None:
            self.state["jog_step_a"] = step_a

    def estop(self) -> None:
        self.stop_continuous_jog(force=True)
        self.estop_calls += 1
        self.state["state"] = "Alarm"

    def abort(self) -> None:
        self.state["state"] = "Idle"

    def feed_hold(self, action: str = "toggle") -> None:
        self.state["state"] = "Pause" if self.state["state"] != "Pause" else "Run"

    def unlock(self, move_safe_z: bool = False) -> None:
        self.state["state"] = "Idle"

    def reset_machine(self) -> None:
        self.state["state"] = "Idle"

    def home(self) -> None:
        pass

    def goto_position(self, position: str) -> None:
        pass

    def goto_axis(self, x: float | None = None, y: float | None = None, z: float | None = None) -> None:
        pass

    def wcs_action(self, action: str, **kwargs: Any) -> None:
        pass

    def trigger_control(self, action: str, payload: dict[str, Any]) -> None:
        pass

    def run_macro(self, macro_id: int) -> None:
        pass

    def set_override(self, kind: str, value: float) -> None:
        pass

    def set_peripheral(self, name: str, value: Any, confirmed: bool = False) -> None:
        if name == "laser_mode" and value and not confirmed:
            raise SessionForbiddenError("Confirmation required")

    def tool_action(self, action: str, tool: Any = None) -> None:
        pass

    def send_mdi(self, command: str) -> None:
        self.mdi_commands.append(command)
        self.record_mdi_entries([{"text": command, "kind": "command"}])

    def list_usb_ports(self) -> list[dict[str, Any]]:
        return []

    async def scan_wifi_machines(self) -> list[dict[str, Any]]:
        return []

    def connect_usb(self, device: str) -> None:
        pass

    def connect_wifi(self, address: str) -> None:
        pass

    def reconnect(self) -> bool:
        return True

    def disconnect(self) -> None:
        pass

    def respond_prompt(self, action: str) -> None:
        pass

    async def list_remote_dir(self, path: str) -> dict[str, Any]:
        return {
            "path": path,
            "entries": [
                {"name": os.path.basename(k), "path": k, "is_dir": False, "size": len(v), "date": 0, "is_job": True}
                for k, v in self.remote_files.items()
            ],
        }

    async def select_remote_file(self, remote_path: str) -> dict[str, Any]:
        self.state["selected_remote_filename"] = remote_path
        return {"remote_path": remote_path, "local_path": remote_path}

    async def delete_remote_file(self, remote_path: str) -> dict[str, Any]:
        self.remote_files.pop(remote_path, None)
        return {"deleted": remote_path}

    async def rename_remote_file(self, remote_path: str, new_name: str) -> dict[str, Any]:
        return {"old_path": remote_path, "new_path": f"/sd/gcodes/{new_name}"}

    async def mkdir_remote(self, parent_dir: str, name: str) -> dict[str, Any]:
        return {"created": f"{parent_dir}/{name}"}

    async def upload_file_to_remote(
        self,
        local_source_path: str,
        remote_filename: str,
        target_remote_dir: str,
        *,
        select_after: bool = False,
    ) -> dict[str, Any]:
        with open(local_source_path, "rb") as f:
            data = f.read()
        remote_path = f"{target_remote_dir.rstrip('/')}/{remote_filename}"
        self.remote_files[remote_path] = data
        self.uploads.append(
            {
                "filename": remote_filename,
                "target_dir": target_remote_dir,
                "size": len(data),
                "content": data,
                "select_after": select_after,
            }
        )
        return {"remote_path": remote_path, "local_path": local_source_path, "selected": select_after}

    async def download_remote_file(self, remote_path: str) -> str:
        raise NotImplementedError

    def preview_local_file(self, rel_path: str) -> dict[str, Any]:
        target = self.resolve_jailed_local_file(rel_path)
        self.previews.append(target)
        return {"local_path": target, "name": os.path.basename(target)}

    async def upload_jailed_local_file(
        self, rel_path: str, target_remote_dir: str, *, select_after: bool = False
    ) -> dict[str, Any]:
        target = self.resolve_jailed_local_file(rel_path)
        return await self.upload_file_to_remote(
            target,
            os.path.basename(target),
            target_remote_dir,
            select_after=select_after,
        )

    def cancel_transfer(self) -> None:
        pass

    def update_coord_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        return patch

    def set_work_origin(self) -> None:
        pass

    def set_background_image(self, name: str) -> dict[str, Any]:
        return {"background_image": name}

    def resolve_background_image_file(self, name: str) -> str:
        raise SessionError("Missing")

    def run_job(self, start_line: int | None = None, *, confirmed_resume: bool = False) -> dict[str, Any]:
        return {"started": True, "needs_confirmation": False}

    def pause_resume_job(self) -> None:
        pass

    def stop_job(self) -> None:
        pass

    def get_gcode_lines(self, offset: int = 0, limit: int = 200, search: str = "") -> dict[str, Any]:
        items = [{"line": idx + 1, "text": ln} for idx, ln in enumerate(self.gcode_lines)]
        return {"total": len(items), "total_lines": len(items), "offset": offset, "gcode_version": 1, "lines": items}

    def get_gcode_geometry_binary(self) -> bytes:
        return pack_gcode_geometry_binary(
            positions=[0.0, 0.0, 5.0, 10.0, 20.0, 0.0, 10.0, 30.0, -1.5],
            vertex_types=[2.0, 2.0, 1.0],
            raw_linenumbers=[1.0, 2.0, 3.0],
            raw_tools=[0.0, 1.0, 1.0],
            is_4_axis=False,
            used_tools=[1],
            total_time=12.5,
            gcode_version=1,
        )

    def set_resume_at_line(self, line_number: int | None) -> dict[str, Any]:
        return {"active": line_number is not None, "line": line_number}

    async def get_wcs(self) -> dict[str, Any]:
        return {"active_wcs": "G54", "can_rotate_wcs": True, "rows": []}

    def update_wcs(self, changes: dict[str, Any]) -> None:
        pass

    def activate_wcs(self, wcs_name: str) -> None:
        self.state["wcs_name"] = wcs_name

    def clear_wcs(self, scope: str, wcs_name: str = "") -> None:
        pass


class TestQRCodeGenerator(unittest.TestCase):
    def test_qr_matrix_finder_and_scaling(self) -> None:
        short = generate_qr_matrix("http://192.168.1.50:8080")
        long_url = generate_qr_matrix("http://192.168.1.50:8080/?token=" + "a" * 80)
        self.assertGreaterEqual(len(short), 21)
        self.assertGreater(len(long_url), len(short))
        # Top-left finder pattern 7x7 outer ring is dark (True)
        for c in range(7):
            self.assertTrue(short[0][c])
            self.assertTrue(short[6][c])

        q_size, raw = qr_matrix_to_luminance_bytes(short, quiet_zone=4)
        self.assertEqual(q_size, len(short) + 8)
        self.assertEqual(len(raw), q_size * q_size)
        # Quiet zone border pixel is pure white (255)
        self.assertEqual(raw[0], 255)
        # Top-left module of finder after 4-pixel quiet zone is black (0)
        self.assertEqual(raw[4 * q_size + 4], 0)

    def test_get_lan_urls_includes_token_when_set(self) -> None:
        urls = get_lan_urls("127.0.0.1", 8080, qr_token="tok123")
        self.assertEqual(urls[0]["url"], "http://127.0.0.1:8080")
        self.assertEqual(urls[0]["qr_url"], "http://127.0.0.1:8080/?token=tok123")


class TestWebServiceIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.mkdtemp(prefix="carvera_web_test_")
        self.addCleanup(lambda: shutil.rmtree(self.tmpdir, ignore_errors=True))
        self.prev_config_dir = ConfigUtils.CONFIG_DIR
        ConfigUtils.CONFIG_DIR = os.path.join(self.tmpdir, "probing_cfg")
        os.makedirs(ConfigUtils.CONFIG_DIR, exist_ok=True)
        self.addCleanup(lambda: setattr(ConfigUtils, "CONFIG_DIR", self.prev_config_dir))

        self.session = MockSessionAdapter()
        self.cfg = WebConfig(enabled=True, host="127.0.0.1", port=0, pin="")
        self.service = WebService(self.session, self.cfg)
        self.port = self.service.start()
        self.addCleanup(self.service.stop)

    # ------------------------------------------------------------------
    # Static serving, path traversal, multipart upload, WebSocket framing
    # ------------------------------------------------------------------
    def test_static_serving_and_traversal_blocked(self) -> None:
        st, hdrs, _hl, body = _http_request("127.0.0.1", self.port, "GET", "/")
        self.assertEqual(st, 200)
        self.assertIn("text/html", hdrs.get("content-type", ""))
        self.assertIn(b"Carvera Controller", body)

        st2, hdrs2, _hl2, body2 = _http_request("127.0.0.1", self.port, "GET", "/static/app.js")
        self.assertEqual(st2, 200)
        self.assertIn("javascript", hdrs2.get("content-type", ""))
        self.assertIn(b"WebHubClient", body2)

        st3, _h3, _hl3, _b3 = _http_request("127.0.0.1", self.port, "GET", "/assets/data/icon.png")
        self.assertEqual(st3, 200)

        for bad_path in ("/static/../../main.py", "/static/%2e%2e/%2e%2e/main.py", "/assets/data/../web_config.json"):
            bad_st, _h, _hl, _b = _http_request("127.0.0.1", self.port, "GET", bad_path)
            self.assertEqual(bad_st, 403, f"Expected 403 for {bad_path}, got {bad_st}")

    def test_http10_connection_closes(self) -> None:
        with socket.create_connection(("127.0.0.1", self.port), timeout=3.0) as s:
            s.sendall(b"GET /api/auth/status HTTP/1.0\r\nHost: localhost\r\n\r\n")
            resp = b""
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                resp += chunk
            self.assertIn(b"Connection: close", resp)

    def test_streaming_multipart_upload(self) -> None:
        boundary = "----CarveraTestBoundary123"
        gcode_bytes = b"G90\nG0 X12.5 Y-3.0\nM30\n"
        payload = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="dir"\r\n\r\n/sd/gcodes/sub\r\n'
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="select_after"\r\n\r\n1\r\n'
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="part_a.nc"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode() + gcode_bytes + f"\r\n--{boundary}--\r\n".encode()

        st, _h, _hl, body = _http_request(
            "127.0.0.1",
            self.port,
            "POST",
            "/api/files/remote/upload",
            body=payload,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        self.assertEqual(st, 200)
        res = json.loads(body.decode("utf-8"))
        self.assertEqual(res["remote_path"], "/sd/gcodes/sub/part_a.nc")
        self.assertTrue(res["selected"])
        self.assertEqual(self.session.uploads[-1]["content"], gcode_bytes)

    def test_ws_fragmented_frames_and_ping_pong(self) -> None:
        ws = _TestWsClient("127.0.0.1", self.port)
        self.addCleanup(ws.close)
        hello = ws.recv_json(lambda m: m.get("type") == "hello")
        self.assertIn("client_id", hello)

        # Ping -> Pong
        ws.send_frame(0x9, b"hb", fin=True)
        deadline = time.monotonic() + 2.0
        got_pong = False
        while time.monotonic() < deadline:
            op, data = ws.recv_frame(timeout=1.0)
            if op == 0xA and data == b"hb":
                got_pong = True
                break
        self.assertTrue(got_pong)

        # Fragmented RFC 6455 JSON message across 2 frames -> error on invalid op or jog step
        msg_bytes = json.dumps({"type": "jog_step", "direction": "X5", "speed": 600}).encode("utf-8")
        split = len(msg_bytes) // 2
        ws.send_frame(0x1, msg_bytes[:split], fin=False)
        ws.send_frame(0x0, msg_bytes[split:], fin=True)
        time.sleep(0.15)
        self.assertIn(("X5", 600.0), self.session.step_calls)

    # ------------------------------------------------------------------
    # Authentication: Open LAN vs PIN + QR auto-login + Rotation
    # ------------------------------------------------------------------
    def test_pin_auth_qr_token_and_reconfigure_rotation(self) -> None:
        self.service.reconfigure(WebConfig(enabled=True, host="127.0.0.1", port=self.port, pin="4321"))

        st, _h, _hl, _b = _http_request("127.0.0.1", self.port, "GET", "/api/state")
        self.assertEqual(st, 401)

        ws_fail = _TestWsClient("127.0.0.1", self.port)
        self.assertEqual(ws_fail.handshake_status, 401)
        ws_fail.sock.close()

        st_bad, _h, _hl, _b = _http_request(
            "127.0.0.1", self.port, "POST", "/api/auth/login", body={"pin": "0000"}
        )
        self.assertEqual(st_bad, 401)

        # Login with PIN -> receives HttpOnly session cookie
        st_ok, _h, hdr_list, _b = _http_request(
            "127.0.0.1", self.port, "POST", "/api/auth/login", body={"pin": "4321"}
        )
        self.assertEqual(st_ok, 200)
        set_cookie = [v for k, v in hdr_list if k.lower() == "set-cookie"][0]
        self.assertIn("HttpOnly", set_cookie)
        cookie_pair = set_cookie.split(";", 1)[0]

        st_authed, _h, _hl, _b = _http_request("127.0.0.1", self.port, "GET", "/api/state", cookie=cookie_pair)
        self.assertEqual(st_authed, 200)

        # WS succeeds with cookie
        ws_ok = _TestWsClient("127.0.0.1", self.port, cookie=cookie_pair)
        self.assertEqual(ws_ok.handshake_status, 101)
        ws_ok.close()

        # QR URL one-tap ?token= login issues 302 redirect + cookie
        qr_token = parse_qs(urlparse(self.service.primary_qr_url).query)["token"][0]
        st_qr, qr_h, qr_hl, _b = _http_request("127.0.0.1", self.port, "GET", f"/?token={qr_token}")
        self.assertEqual(st_qr, 302)
        self.assertEqual(qr_h.get("location"), "/")
        qr_cookie = [v for k, v in qr_hl if k.lower() == "set-cookie"][0].split(";", 1)[0]
        st_qr2, _h, _hl, _b = _http_request("127.0.0.1", self.port, "GET", "/api/state", cookie=qr_cookie)
        self.assertEqual(st_qr2, 200)

        # Changing PIN invalidates previously issued cookies
        self.service.reconfigure(WebConfig(enabled=True, host="127.0.0.1", port=self.port, pin="9876"))
        st_rot, _h, _hl, _b = _http_request("127.0.0.1", self.port, "GET", "/api/state", cookie=cookie_pair)
        self.assertEqual(st_rot, 401)

    # ------------------------------------------------------------------
    # Safety: Continuous jog exclusivity, watchdog, disconnect, E-Stop
    # ------------------------------------------------------------------
    def test_continuous_jog_exclusivity_watchdog_disconnect_and_estop(self) -> None:
        ws_a = _TestWsClient("127.0.0.1", self.port)
        ws_b = _TestWsClient("127.0.0.1", self.port)
        self.addCleanup(ws_a.close)
        self.addCleanup(ws_b.close)
        ws_a.recv_json(lambda m: m.get("type") == "hello")
        ws_b.recv_json(lambda m: m.get("type") == "hello")

        # Owner A starts continuous jog; Owner B must be rejected with 409 conflict
        ws_a.send_json({"type": "jog_start", "direction": "X+"})
        time.sleep(0.1)
        self.assertEqual(self.session.cont_starts[-1], "X")

        ws_b.send_json({"type": "jog_start", "direction": "Y"})
        err_msg = ws_b.recv_json(lambda m: m.get("type") == "error")
        self.assertEqual(err_msg.get("code"), 409)

        # Let heartbeat miss > 0.4s -> server watchdog automatically stops jog & broadcasts event
        wd_msg = ws_a.recv_json(lambda m: m.get("type") == "jog_watchdog_stop", timeout=2.0)
        self.assertIn("client_id", wd_msg)
        self.assertGreaterEqual(self.session.cont_stops, 1)

        # Disconnect while holding continuous jog -> immediately stops hardware jog
        stops_before = self.session.cont_stops
        ws_b.send_json({"type": "jog_start", "direction": "Z-"})
        time.sleep(0.08)
        ws_b.close()
        time.sleep(0.15)
        self.assertGreater(self.session.cont_stops, stops_before)

        # E-Stop immediately stops jog & sets Alarm even when jogging is disabled afterward
        ws_a.send_json({"type": "jog_start", "direction": "X-"})
        time.sleep(0.08)
        stops_pre_estop = self.session.cont_stops
        ws_a.send_json({"type": "estop"})
        time.sleep(0.12)
        self.assertGreater(self.session.cont_stops, stops_pre_estop)
        self.assertEqual(self.session.estop_calls, 1)

        # Disabled jogging rejects both REST & WS
        self.session.jogging_allowed = False
        st_dis, _h, _hl, _b = _http_request(
            "127.0.0.1", self.port, "POST", "/api/jog/step", body={"direction": "X10"}
        )
        self.assertEqual(st_dis, 403)
        with self.assertRaises(SessionForbiddenError):
            self.session.start_continuous_jog("ws-direct", "X")

    # ------------------------------------------------------------------
    # Workstation Jailed Local Files
    # ------------------------------------------------------------------
    def test_jailed_workstation_local_files(self) -> None:
        # Disabled by default -> 403
        st_off, _h, _hl, _b = _http_request("127.0.0.1", self.port, "GET", "/api/files/local")
        self.assertEqual(st_off, 403)

        jail_root = os.path.join(self.tmpdir, "jail")
        outside_file = os.path.join(self.tmpdir, "secret.txt")
        os.makedirs(os.path.join(jail_root, "parts"), exist_ok=True)
        with open(outside_file, "w", encoding="utf-8") as f:
            f.write("TOP SECRET\n")
        with open(os.path.join(jail_root, "parts", "bracket.nc"), "w", encoding="utf-8") as f:
            f.write("G0 X1 Y2\n")
        escape_link = os.path.join(jail_root, "escape.nc")
        os.symlink(outside_file, escape_link)

        self.service.reconfigure(
            WebConfig(
                enabled=True,
                host="127.0.0.1",
                port=self.port,
                local_files_enabled=True,
                local_files_root=jail_root,
            )
        )

        # Listing works and hides escaping symlink
        st_ls, _h, _hl, body = _http_request("127.0.0.1", self.port, "GET", "/api/files/local")
        self.assertEqual(st_ls, 200)
        names = [e["name"] for e in json.loads(body.decode("utf-8"))["entries"]]
        self.assertIn("parts", names)
        self.assertNotIn("escape.nc", names)

        # Preview & Upload inside jail succeed
        st_prev, _h, _hl, _b = _http_request(
            "127.0.0.1", self.port, "POST", "/api/files/local/preview", body={"rel_path": "parts/bracket.nc"}
        )
        self.assertEqual(st_prev, 200)
        st_up, _h, _hl, _b = _http_request(
            "127.0.0.1",
            self.port,
            "POST",
            "/api/files/local/upload",
            body={"rel_path": "parts/bracket.nc", "dir": "/sd/gcodes", "select_after": False},
        )
        self.assertEqual(st_up, 200)
        self.assertEqual(self.session.uploads[-1]["filename"], "bracket.nc")

        # Traversal, absolute path, and symlink escape return 403
        for bad_rel in ("../secret.txt", "/etc/passwd", "escape.nc"):
            st_b1, _h, _hl, _b = _http_request(
                "127.0.0.1", self.port, "POST", "/api/files/local/preview", body={"rel_path": bad_rel}
            )
            self.assertEqual(st_b1, 403, f"Expected 403 for {bad_rel}")

    # ------------------------------------------------------------------
    # All 9 3D Touch Probing Categories
    # ------------------------------------------------------------------
    def test_probing_all_nine_families_and_persistence(self) -> None:
        st_cat, _h, _hl, body = _http_request("127.0.0.1", self.port, "GET", "/api/probing/catalog")
        self.assertEqual(st_cat, 200)
        cat = json.loads(body.decode("utf-8"))
        cats = {c["id"]: c for c in cat["categories"]}
        self.assertEqual(
            set(cats.keys()),
            {
                "outside_corner",
                "inside_corner",
                "single_axis",
                "bore",
                "boss",
                "angle",
                "probe_tip",
                "calibration",
                "fourth_axis",
            },
        )

        # Missing required parameter returns ok=False on preview and 400 on execute
        st_miss, _h, _hl, miss_body = _http_request(
            "127.0.0.1",
            self.port,
            "POST",
            "/api/probing/preview",
            body={"category": "outside_corner", "operation": "TopLeft", "config": {"X": "", "Y": ""}},
        )
        self.assertEqual(st_miss, 200)
        self.assertFalse(json.loads(miss_body.decode("utf-8"))["ok"])

        st_exec_bad, _h, _hl, _b = _http_request(
            "127.0.0.1",
            self.port,
            "POST",
            "/api/probing/execute",
            body={"category": "outside_corner", "operation": "TopLeft", "config": {"X": "", "Y": ""}},
        )
        self.assertEqual(st_exec_bad, 400)

        # Every operation in all 9 families generates M46x G-code with valid inputs
        sample_cfg = {"X": "10", "Y": "12", "Z": "5", "E": "2", "H": "5", "R": "6", "D": "2"}
        total_ops = 0
        for cat_id, c_obj in cats.items():
            for op in c_obj["operations"]:
                if op.get("spacer"):
                    continue
                total_ops += 1
                st_p, _h, _hl, pb = _http_request(
                    "127.0.0.1",
                    self.port,
                    "POST",
                    "/api/probing/preview",
                    body={"category": cat_id, "operation": op["key"], "config": sample_cfg},
                )
                self.assertEqual(st_p, 200)
                parsed = json.loads(pb.decode("utf-8"))
                self.assertTrue(parsed["ok"], f"{cat_id}/{op['key']} failed: {parsed}")
                self.assertTrue(parsed["command"].startswith("M46"), parsed["command"])
        self.assertEqual(total_ops, 34)

        # Verify every single operation and parameter tooltip image URL resolves to a real PNG
        checked_urls: set[str] = set()
        for c_obj in cats.values():
            for op in c_obj["operations"]:
                for url in (op.get("image"), op.get("tooltip_image")):
                    if url:
                        checked_urls.add(url)
            for param in c_obj["params"]:
                if param.get("tooltip_image"):
                    checked_urls.add(param["tooltip_image"])
        self.assertGreaterEqual(len(checked_urls), 35)
        for img_url in sorted(checked_urls):
            st_img, img_h, _hl, img_bytes = _http_request("127.0.0.1", self.port, "GET", img_url)
            self.assertEqual(st_img, 200, f"Broken probing image URL {img_url} (HTTP {st_img})")
            self.assertEqual(img_h.get("content-type"), "image/png", img_url)
            self.assertTrue(img_bytes.startswith(b"\x89PNG\r\n\x1a\n"), f"Not valid PNG: {img_url}")

        # Verify source files outside addons/probing/data/ are NOT exposed under /assets/probing/
        for forbidden_probe in ("/assets/probing/../ProbingPopup.py", "/assets/probing/ProbingPopup.py"):
            st_forb, _h, _hl, _b = _http_request("127.0.0.1", self.port, "GET", forbidden_probe)
            self.assertIn(st_forb, (403, 404))

        # Config save + execute forwards M46x command to send_mdi
        st_save, _h, _hl, _b = _http_request(
            "127.0.0.1",
            self.port,
            "POST",
            "/api/probing/config",
            body={"category": "outside_corner", "config": {"X": "18", "Y": "22"}},
        )
        self.assertEqual(st_save, 200)
        st_ex, _h, _hl, ex_b = _http_request(
            "127.0.0.1",
            self.port,
            "POST",
            "/api/probing/execute",
            body={"category": "outside_corner", "operation": "BottomLeft"},
        )
        self.assertEqual(st_ex, 200)
        cmd_sent = json.loads(ex_b.decode("utf-8"))["command"]
        self.assertEqual(self.session.mdi_commands[-1], cmd_sent)

    # ------------------------------------------------------------------
    # End-to-End State Patch, Diagnose Subscription, MDI & Binary 3D Geometry
    # ------------------------------------------------------------------
    def test_realtime_ws_sync_diagnose_subscription_and_binary_geometry(self) -> None:
        ws = _TestWsClient("127.0.0.1", self.port)
        self.addCleanup(ws.close)
        ws.recv_json(lambda m: m.get("type") == "hello")

        # Diagnose polling stays off until a client explicitly subscribes
        self.assertFalse(self.service.has_diagnose_subscribers)
        ws.send_json({"type": "subscribe_diagnose", "enabled": True})
        diag_msg = ws.recv_json(lambda m: m.get("type") == "diagnose")
        self.assertIn("st_probe", diag_msg["data"])
        self.assertTrue(self.service.has_diagnose_subscribers)

        ws.send_json({"type": "subscribe_diagnose", "enabled": False})
        time.sleep(0.1)
        self.assertFalse(self.service.has_diagnose_subscribers)

        # State change arrives via state_patch diff
        with self.session.lock:
            self.session.state["wx"] = 42.25
        patch_msg = ws.recv_json(lambda m: m.get("type") == "state_patch" and "wx" in m.get("patch", {}))
        self.assertEqual(patch_msg["patch"]["wx"], 42.25)

        # MDI POST broadcasts live WS mdi event
        _st_m, _h, _hl, _b = _http_request("127.0.0.1", self.port, "POST", "/api/mdi", body={"command": "G0 X42"})
        mdi_msg = ws.recv_json(lambda m: m.get("type") == "mdi")
        self.assertEqual(mdi_msg["data"]["entries"][0]["text"], "G0 X42")

        # Binary 3D geometry endpoint unpacks cleanly
        st_geo, _h, _hl, g_bytes = _http_request("127.0.0.1", self.port, "GET", "/api/gcode/geometry")
        self.assertEqual(st_geo, 200)
        hdr_len = struct.unpack("<I", g_bytes[:4])[0]
        header = json.loads(g_bytes[4 : 4 + hdr_len].decode("utf-8"))
        self.assertEqual(header["vertex_count"], 3)
        self.assertEqual(header["stride_floats"], 6)
        floats = struct.unpack("<18f", g_bytes[4 + hdr_len :])
        # Third vertex [x=10, y=30, z=-1.5, is_cut=1.0, line_no=3.0, tool_id=1.0]
        self.assertEqual(floats[12], 10.0)
        self.assertEqual(floats[13], 30.0)
        self.assertAlmostEqual(floats[14], -1.5, places=5)
        self.assertEqual(floats[15], 1.0)
        self.assertEqual(floats[16], 3.0)
        self.assertEqual(floats[17], 1.0)

    def test_file_timestamps_and_transfer_progress_clearing(self) -> None:
        from unittest import mock

        from carveracontroller.addons.web.session import MakeraSessionAdapter

        # 1. File listings include numeric `date` timestamps for sorting
        jail_root = os.path.join(self.tmpdir, "sort_jail")
        os.makedirs(jail_root, exist_ok=True)
        sample = os.path.join(jail_root, "test_job.nc")
        with open(sample, "w", encoding="utf-8") as f:
            f.write("G0 X0 Y0\n")
        self.service.reconfigure(
            WebConfig(
                enabled=True,
                host="127.0.0.1",
                port=self.port,
                local_files_enabled=True,
                local_files_root=jail_root,
            )
        )
        st_ls, _h, _hl, ls_body = _http_request("127.0.0.1", self.port, "GET", "/api/files/local")
        self.assertEqual(st_ls, 200)
        local_entries = json.loads(ls_body.decode("utf-8"))["entries"]
        self.assertGreater(local_entries[0]["date"], 0)

        # 2. Stale "Calculating run time estimate (100%)" transfer state clears when progress_popup closes
        class _DummyCtrl:
            JOG_MODE_CONTINUOUS = 1
            stream = None
            connection_type = 0
            connection_address = ""
            jog_mode = 0
            jog_speed = 1000
            continuous_jog_active = False
            wcs_web_callback = None

        class _DummyPopup:
            _is_open = False

        class _DummyRoot:
            controller = _DummyCtrl()
            coord_popup = None
            gcode_viewer = None
            progress_popup = _DummyPopup()
            uploading = False
            downloading = False
            decompstatus = False
            allow_jogging_while_machine_running = "0"
            allow_jogging_while_spindle_on = "0"
            allow_mdi_while_machine_running = "0"
            coord_config = {"origin": {}, "margin": {}, "zprobe": {}, "leveling": {}}
            used_tools = []
            ids = {}

            def can_toggle_jog_mode(self) -> bool:
                return True

        class _DummyApp:
            state = "NotConnected"
            model = "C1"
            is_community_firmware = True
            fw_version_digitized = 2001000
            has_atc = True
            has_4axis = False
            has_anchor2 = True
            lasering = False
            playing = False
            spindle_or_laser_is_on = False
            jog_controls_enabled = False
            selected_remote_filename = ""
            selected_local_filename = ""
            jog_step_xy = "10"
            jog_step_z = "1"
            jog_step_a = "90"
            invert_y_axis_jogging = False

        adapter = MakeraSessionAdapter(_DummyRoot())
        adapter.on_transfer_progress(True, kind="transfer", text="Calculating run time estimate...", percent=100.0)
        self.assertTrue(adapter._transfer_state["active"])

        # Reconcile directly on get_state_snapshot when desktop progress_popup is already dismissed
        with (
            mock.patch.object(adapter, "_on_ui", side_effect=lambda fn: fn()),
            mock.patch("kivy.app.App.get_running_app", return_value=_DummyApp()),
            mock.patch.object(adapter, "_extract_theme_css", return_value={"name": "dark"}),
            mock.patch.object(MakeraSessionAdapter, "_extract_active_prompt", return_value=None),
        ):
            snap = adapter.get_state_snapshot()
        self.assertFalse(snap["transfer"]["active"])
        self.assertEqual(snap["transfer"]["percent"], 0.0)

        # Explicitly calling on_transfer_progress(False) broadcasts transfer inactive event over WS
        ws = _TestWsClient("127.0.0.1", self.port)
        self.addCleanup(ws.close)
        ws.recv_json(lambda m: m.get("type") == "hello")
        self.session.emit_event("transfer", {"active": True, "text": "Calculating run time estimate...", "percent": 100})
        t_on = ws.recv_json(lambda m: m.get("type") == "transfer")
        self.assertTrue(t_on["data"]["active"])
        self.session.emit_event("transfer", {"active": False, "text": "", "percent": 0.0})
        t_off = ws.recv_json(lambda m: m.get("type") == "transfer")
        self.assertFalse(t_off["data"]["active"])


if __name__ == "__main__":
    unittest.main()
