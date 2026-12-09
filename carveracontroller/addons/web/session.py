"""Kivy-free session adapter contract and live Makera implementation.

WebSessionAdapter defines the machine/control/file/probing operations exposed
over HTTP and WebSockets, plus shared safety primitives (single-owner continuous
jog dead-man guard, running-state checks, transfer lock, and jailed workstation
local file resolution).

MakeraSessionAdapter implements this contract against the live desktop Makera
widget, Controller, and CNC state, marshaling all Kivy reads/mutations onto the
Kivy main thread via Clock.schedule_once.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import os
import re
import shutil
import struct
import tempfile
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any

from carveracontroller.addons.web import probing_service

logger = logging.getLogger(__name__)

_JOG_DIR_RE = re.compile(r"^([XYZA])([+-]?)(\d+(?:\.\d+)?)?$")
_SAFE_NAME_RE = re.compile(r"^[^\\/\x00]+$")

# Supported desktop jog speed choices matching JogSpeedDropDown in makera.kv
JOG_SPEED_CHOICES: tuple[tuple[int, str], ...] = (
    (0, "Match Feed"),
    (10000, "Max"),
    (2000, "2000 mm/min"),
    (1200, "1200 mm/min"),
    (600, "600 mm/min"),
    (300, "300 mm/min"),
    (100, "100 mm/min"),
)


class SessionError(Exception):
    """Base error raised by session operations with an HTTP status mapping."""

    status_code = 400


class SessionBadRequestError(SessionError):
    status_code = 400


class SessionForbiddenError(SessionError):
    status_code = 403


class SessionNotFoundError(SessionError):
    status_code = 404


class SessionConflictError(SessionError):
    status_code = 409


class SessionNotReadyError(SessionError):
    status_code = 503


def rgba_to_css(rgba: Any) -> str:
    """Convert a 3- or 4-element float RGBA list/tuple (0..1 or 0..255) into a CSS color string."""
    if isinstance(rgba, str):
        return rgba
    try:
        vals = list(rgba)
    except TypeError:
        return ""
    if len(vals) not in (3, 4):
        return ""
    max_rgb = max(float(vals[0]), float(vals[1]), float(vals[2]))
    scale = 1.0 if max_rgb > 1.0 else 255.0
    r = max(0, min(255, int(round(float(vals[0]) * scale))))
    g = max(0, min(255, int(round(float(vals[1]) * scale))))
    b = max(0, min(255, int(round(float(vals[2]) * scale))))
    if len(vals) == 3:
        return f"rgb({r},{g},{b})"
    a_raw = float(vals[3])
    a = a_raw / 255.0 if (max_rgb > 1.0 and a_raw > 1.0) else a_raw
    a = max(0.0, min(1.0, a))
    if a >= 0.999:
        return f"rgb({r},{g},{b})"
    return f"rgba({r},{g},{b},{a:.3f})"


def sanitize_upload_filename(filename: str) -> str:
    """Extract and validate a safe single basename for uploaded files."""
    base = os.path.basename((filename or "").replace("\\", "/")).strip()
    if not base or base in (".", "..") or not _SAFE_NAME_RE.match(base):
        raise SessionBadRequestError("Invalid upload filename")
    return base


def resolve_jailed_path(root_dir: str, rel_path: str) -> tuple[str, str]:
    """Resolve *rel_path* inside *root_dir*, preventing any path or symlink escape.

    Returns (canonical_root, canonical_target). Raises SessionForbiddenError if
    root_dir is invalid or rel_path attempts to traverse/escape outside root_dir.
    """
    if not root_dir or not os.path.isdir(root_dir):
        raise SessionForbiddenError("Workstation local file browsing root is not configured")

    root_real = os.path.realpath(root_dir)
    raw = (rel_path or "").strip().replace("\\", "/")
    if "\x00" in raw:
        raise SessionForbiddenError("Invalid path")
    # Reject explicit absolute paths or Windows drive prefixes
    if raw.startswith("/") or (len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha()):
        raise SessionForbiddenError("Absolute paths are not allowed")

    cleaned = raw.lstrip("/")
    if not cleaned or cleaned == ".":
        return root_real, root_real

    parts = [p for p in cleaned.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        raise SessionForbiddenError("Path traversal is not allowed")

    target_real = os.path.realpath(os.path.join(root_real, *parts))
    try:
        common = os.path.commonpath([root_real, target_real])
    except ValueError as exc:
        raise SessionForbiddenError("Path outside configured root") from exc
    if common != root_real:
        raise SessionForbiddenError("Path escapes configured workstation root")
    return root_real, target_real


def pack_gcode_geometry_binary(
    *,
    positions: list[float],
    vertex_types: list[float],
    raw_linenumbers: list[float],
    raw_tools: list[float],
    is_4_axis: bool,
    used_tools: list[int],
    total_time: float,
    gcode_version: int,
    min_pt: list[float] | None = None,
    max_pt: list[float] | None = None,
) -> bytes:
    """Pack G-code toolpath vertex data into a compact binary payload for WebGL.

    Layout:
      - 4-byte little-endian uint32: JSON header byte length H
      - H bytes: UTF-8 JSON metadata header
      - N * 6 float32 values: [x, y, z, is_cut (1.0=cut, 0.0=rapid), line_no, tool_id]
    """
    import json

    v_count = min(
        len(positions) // 3,
        len(vertex_types),
        len(raw_linenumbers),
        len(raw_tools) if raw_tools else (len(positions) // 3),
    )

    if min_pt is None or max_pt is None:
        if v_count > 0:
            xs = [positions[3 * i] for i in range(v_count)]
            ys = [positions[3 * i + 1] for i in range(v_count)]
            zs = [positions[3 * i + 2] for i in range(v_count)]
            bounds = {
                "min": [min(xs), min(ys), min(zs)],
                "max": [max(xs), max(ys), max(zs)],
            }
        else:
            bounds = {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0]}
    else:
        bounds = {"min": [float(v) for v in min_pt], "max": [float(v) for v in max_pt]}

    header = json.dumps(
        {
            "vertex_count": v_count,
            "stride_floats": 6,
            "is_4_axis": bool(is_4_axis),
            "used_tools": [int(t) for t in used_tools],
            "total_time": float(total_time or 0.0),
            "gcode_version": int(gcode_version),
            "bounds": bounds,
        },
        separators=(",", ":"),
    ).encode("utf-8")

    # Pack 6 float32 values per vertex into one contiguous buffer
    vertex_buf = bytearray(v_count * 24)
    packer = struct.Struct("<6f")
    has_tools = bool(raw_tools)
    for i in range(v_count):
        base = 3 * i
        is_cut = 1.0 if float(vertex_types[i]) < 1.5 else 0.0
        tool_id = float(raw_tools[i]) if has_tools else 0.0
        packer.pack_into(
            vertex_buf,
            i * 24,
            float(positions[base]),
            float(positions[base + 1]),
            float(positions[base + 2]),
            is_cut,
            float(raw_linenumbers[i]),
            tool_id,
        )

    return struct.pack("<I", len(header)) + header + bytes(vertex_buf)


class WebSessionAdapter:
    """Base adapter encapsulating shared safety guards, MDI history, and local file jail."""

    def __init__(self) -> None:
        self._jog_lock = threading.Lock()
        self._cont_jog_owner: str | None = None
        self._cont_jog_last_hb: float = 0.0

        self._mdi_lock = threading.Lock()
        self._mdi_seq = 0
        self._mdi_history: deque[dict[str, Any]] = deque(maxlen=500)

        self._remote_fs_lock: asyncio.Lock | None = None
        self._event_sink: Callable[[str, Any], None] | None = None
        self._gcode_version: int = 0

        # Configurable local workstation file jail settings (updated by WebService)
        self._local_files_enabled: bool = False
        self._local_files_root: str = ""

    def _get_remote_fs_lock(self) -> asyncio.Lock:
        """Lazily create the asyncio lock inside the active event loop (Python 3.9 safe)."""
        if self._remote_fs_lock is None:
            self._remote_fs_lock = asyncio.Lock()
        return self._remote_fs_lock

    def set_event_sink(self, sink: Callable[[str, Any], None] | None) -> None:
        """Register callback(event_type, payload) used by WebService to push WS events."""
        self._event_sink = sink

    def emit_event(self, event_type: str, payload: Any) -> None:
        """Forward an asynchronous event to WebService if registered."""
        if self._event_sink is not None:
            try:
                self._event_sink(event_type, payload)
            except Exception:
                logger.exception("Error emitting web session event %s", event_type)

    def configure_local_files(self, enabled: bool, root_dir: str) -> None:
        """Update workstation local file browsing settings."""
        self._local_files_enabled = bool(enabled)
        self._local_files_root = (root_dir or "").strip()

    def is_local_files_enabled(self) -> bool:
        """True only when workstation local browsing is explicitly enabled and root exists."""
        return bool(self._local_files_enabled and self._local_files_root and os.path.isdir(self._local_files_root))

    def record_mdi_entries(self, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Normalize and store MDI lines in the bounded history ring buffer."""
        stored: list[dict[str, Any]] = []
        now = time.time()
        with self._mdi_lock:
            for entry in entries:
                text = str(entry.get("text") or "").rstrip("\r\n")
                if not text:
                    continue
                kind = str(entry.get("kind") or "")
                if not kind:
                    entry_type = entry.get("entry_type")
                    if entry_type == "command":
                        kind = "command"
                    elif entry.get("is_error"):
                        kind = "error"
                    else:
                        kind = "output"
                self._mdi_seq += 1
                item = {"seq": self._mdi_seq, "text": text, "kind": kind, "ts": now}
                self._mdi_history.append(item)
                stored.append(item)
        if stored:
            self.emit_event("mdi", {"entries": stored})
        return stored

    def get_mdi_history(self, since_seq: int = 0) -> list[dict[str, Any]]:
        """Return buffered MDI entries newer than *since_seq*."""
        with self._mdi_lock:
            return [e for e in self._mdi_history if e["seq"] > since_seq]

    def clear_mdi_history(self) -> None:
        """Clear the buffered MDI console log."""
        with self._mdi_lock:
            self._mdi_history.clear()
        self.emit_event("mdi_clear", {})

    # ------------------------------------------------------------------
    # Continuous jog single-owner + dead-man guard
    # ------------------------------------------------------------------
    def _validate_jog_dir(self, direction: str) -> str:
        cleaned = (direction or "").strip().upper()
        match = _JOG_DIR_RE.match(cleaned)
        if not match:
            raise SessionBadRequestError(f"Invalid jog direction: {direction!r}")
        axis, sign, dist = match.groups()
        return f"{axis}{'-' if sign == '-' else ''}{dist or ''}"

    def start_continuous_jog(self, client_id: str, direction: str) -> None:
        """Start continuous jogging under exclusive single-client ownership."""
        cleaned = self._validate_jog_dir(direction)
        if not self.is_jogging_enabled():
            raise SessionForbiddenError("Jogging is disabled in the current machine state")

        with self._jog_lock:
            if self._cont_jog_owner is not None and self._cont_jog_owner != client_id:
                raise SessionConflictError("Another client currently holds continuous jog control")
            self._cont_jog_owner = client_id
            self._cont_jog_last_hb = time.monotonic()

        try:
            self._hw_start_continuous_jog(cleaned)
        except Exception:
            with self._jog_lock:
                if self._cont_jog_owner == client_id:
                    self._cont_jog_owner = None
            raise

    def heartbeat_continuous_jog(self, client_id: str) -> bool:
        """Refresh the dead-man timer for the client holding continuous jog."""
        with self._jog_lock:
            if self._cont_jog_owner != client_id:
                return False
            self._cont_jog_last_hb = time.monotonic()
            return True

    def stop_continuous_jog(self, client_id: str | None = None, *, force: bool = False) -> bool:
        """Stop continuous jogging if owned by *client_id* or *force* is True."""
        should_stop = False
        with self._jog_lock:
            if force or client_id is None or self._cont_jog_owner == client_id:
                if self._cont_jog_owner is not None or force:
                    should_stop = True
                self._cont_jog_owner = None
                self._cont_jog_last_hb = 0.0
        if should_stop:
            self._hw_stop_continuous_jog()
        return should_stop

    def check_continuous_jog_watchdog(self, timeout_s: float = 0.4) -> str | None:
        """Stop continuous jog if the owning client missed its dead-man heartbeat."""
        expired_owner: str | None = None
        now = time.monotonic()
        with self._jog_lock:
            if self._cont_jog_owner is not None and (now - self._cont_jog_last_hb) > timeout_s:
                expired_owner = self._cont_jog_owner
                self._cont_jog_owner = None
                self._cont_jog_last_hb = 0.0
        if expired_owner is not None:
            logger.warning("Continuous jog heartbeat timeout for client %s; stopping motion", expired_owner)
            self._hw_stop_continuous_jog()
        return expired_owner

    def on_client_disconnected(self, client_id: str) -> None:
        """Immediately stop continuous jog if the owning WebSocket client disconnects."""
        stopped = self.stop_continuous_jog(client_id=client_id, force=False)
        if stopped:
            logger.warning("Client %s disconnected during continuous jog; stopped motion", client_id)

    def step_jog(self, direction: str, speed: float | None = None) -> None:
        """Execute a discrete step jog after safety verification."""
        cleaned = self._validate_jog_dir(direction)
        if not self.is_jogging_enabled():
            raise SessionForbiddenError("Jogging is disabled in the current machine state")
        self._hw_step_jog(cleaned, speed=speed)

    # ------------------------------------------------------------------
    # Workstation jailed local file browser
    # ------------------------------------------------------------------
    def list_local_dir(self, rel_path: str = "") -> dict[str, Any]:
        """List folders and files inside the configured workstation jail root."""
        if not self.is_local_files_enabled():
            raise SessionForbiddenError("Workstation local file browsing is disabled or root folder is invalid")

        root_real, target_real = resolve_jailed_path(self._local_files_root, rel_path)
        if not os.path.isdir(target_real):
            raise SessionNotFoundError("Directory does not exist")

        from carveracontroller.ui.file_browser.sources import is_job_file

        rel_display = os.path.relpath(target_real, root_real)
        if rel_display == ".":
            rel_display = ""
        else:
            rel_display = rel_display.replace("\\", "/")

        entries: list[dict[str, Any]] = []
        try:
            names = os.listdir(target_real)
        except OSError as exc:
            raise SessionForbiddenError(f"Cannot list directory: {exc}") from exc

        for name in names:
            if name.startswith("."):
                continue
            full_path = os.path.join(target_real, name)
            # Verify symlinks inside the directory do not resolve outside the jail
            real_entry = os.path.realpath(full_path)
            try:
                if os.path.commonpath([root_real, real_entry]) != root_real:
                    continue
            except ValueError:
                continue
            try:
                st = os.stat(real_entry)
            except OSError:
                continue
            is_dir = os.path.isdir(real_entry)
            entry_rel = f"{rel_display}/{name}" if rel_display else name
            entries.append(
                {
                    "name": name,
                    "rel_path": entry_rel,
                    "is_dir": is_dir,
                    "size": 0 if is_dir else int(st.st_size),
                    "date": float(st.st_mtime),
                    "is_job": False if is_dir else bool(is_job_file(name)),
                }
            )

        entries.sort(key=lambda e: (0 if e["is_dir"] else 1, e["name"].casefold()))
        return {
            "root_name": os.path.basename(root_real) or root_real,
            "rel_path": rel_display,
            "entries": entries,
        }

    def resolve_jailed_local_file(self, rel_path: str) -> str:
        """Resolve and validate a regular file inside the workstation jail root."""
        if not self.is_local_files_enabled():
            raise SessionForbiddenError("Workstation local file browsing is disabled or root folder is invalid")
        _root_real, target_real = resolve_jailed_path(self._local_files_root, rel_path)
        if not os.path.isfile(target_real):
            raise SessionNotFoundError("Local file not found")
        return target_real

    # ------------------------------------------------------------------
    # Abstract hooks implemented by MakeraSessionAdapter and MockSessionAdapter
    # ------------------------------------------------------------------
    def get_state_snapshot(self) -> dict[str, Any]:
        raise NotImplementedError

    def get_diagnose_snapshot(self) -> dict[str, Any]:
        raise NotImplementedError

    def is_jogging_enabled(self) -> bool:
        raise NotImplementedError

    def _hw_start_continuous_jog(self, direction: str) -> None:
        raise NotImplementedError

    def _hw_stop_continuous_jog(self) -> None:
        raise NotImplementedError

    def _hw_step_jog(self, direction: str, speed: float | None = None) -> None:
        raise NotImplementedError

    def set_jog_mode(self, mode: str) -> None:
        raise NotImplementedError

    def set_jog_speed(self, speed: int) -> None:
        raise NotImplementedError

    def set_jog_steps(self, step_xy: str | None = None, step_z: str | None = None, step_a: str | None = None) -> None:
        raise NotImplementedError

    def estop(self) -> None:
        raise NotImplementedError

    def abort(self) -> None:
        raise NotImplementedError

    def feed_hold(self, action: str = "toggle") -> None:
        raise NotImplementedError

    def unlock(self, move_safe_z: bool = False) -> None:
        raise NotImplementedError

    def reset_machine(self) -> None:
        raise NotImplementedError

    def home(self) -> None:
        raise NotImplementedError

    def goto_position(self, position: str) -> None:
        raise NotImplementedError

    def goto_axis(self, x: float | None = None, y: float | None = None, z: float | None = None) -> None:
        raise NotImplementedError

    def wcs_action(self, action: str, **kwargs: Any) -> None:
        raise NotImplementedError

    def trigger_control(self, action: str, payload: dict[str, Any]) -> None:
        raise NotImplementedError

    def run_macro(self, macro_id: int) -> None:
        raise NotImplementedError

    def set_override(self, kind: str, value: float) -> None:
        raise NotImplementedError

    def set_peripheral(self, name: str, value: Any, confirmed: bool = False) -> None:
        raise NotImplementedError

    def tool_action(self, action: str, tool: Any = None) -> None:
        raise NotImplementedError

    def send_mdi(self, command: str) -> None:
        raise NotImplementedError

    def list_usb_ports(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def scan_wifi_machines(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def connect_usb(self, device: str) -> None:
        raise NotImplementedError

    def connect_wifi(self, address: str) -> None:
        raise NotImplementedError

    def reconnect(self) -> bool:
        raise NotImplementedError

    def disconnect(self) -> None:
        raise NotImplementedError

    def respond_prompt(self, action: str) -> None:
        raise NotImplementedError

    async def list_remote_dir(self, path: str) -> dict[str, Any]:
        raise NotImplementedError

    async def select_remote_file(self, remote_path: str) -> dict[str, Any]:
        raise NotImplementedError

    async def delete_remote_file(self, remote_path: str) -> dict[str, Any]:
        raise NotImplementedError

    async def rename_remote_file(self, remote_path: str, new_name: str) -> dict[str, Any]:
        raise NotImplementedError

    async def mkdir_remote(self, parent_dir: str, name: str) -> dict[str, Any]:
        raise NotImplementedError

    async def upload_file_to_remote(
        self,
        local_source_path: str,
        remote_filename: str,
        target_remote_dir: str,
        *,
        select_after: bool = False,
    ) -> dict[str, Any]:
        raise NotImplementedError

    async def download_remote_file(self, remote_path: str) -> str:
        raise NotImplementedError

    def preview_local_file(self, rel_path: str) -> dict[str, Any]:
        raise NotImplementedError

    async def upload_jailed_local_file(
        self, rel_path: str, target_remote_dir: str, *, select_after: bool = False
    ) -> dict[str, Any]:
        raise NotImplementedError

    def cancel_transfer(self) -> None:
        raise NotImplementedError

    def update_coord_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def set_work_origin(self) -> None:
        raise NotImplementedError

    def set_background_image(self, name: str) -> dict[str, Any]:
        raise NotImplementedError

    def resolve_background_image_file(self, name: str) -> str:
        raise NotImplementedError

    def run_job(self, start_line: int | None = None, *, confirmed_resume: bool = False) -> dict[str, Any]:
        raise NotImplementedError

    def pause_resume_job(self) -> None:
        raise NotImplementedError

    def stop_job(self) -> None:
        raise NotImplementedError

    def get_gcode_lines(self, offset: int = 0, limit: int = 200, search: str = "") -> dict[str, Any]:
        raise NotImplementedError

    def get_gcode_geometry_binary(self) -> bytes:
        raise NotImplementedError

    def set_resume_at_line(self, line_number: int | None) -> dict[str, Any]:
        raise NotImplementedError

    async def get_wcs(self) -> dict[str, Any]:
        raise NotImplementedError

    def update_wcs(self, changes: dict[str, Any]) -> None:
        raise NotImplementedError

    def activate_wcs(self, wcs_name: str) -> None:
        raise NotImplementedError

    def clear_wcs(self, scope: str, wcs_name: str = "") -> None:
        raise NotImplementedError

    def get_probing_catalog(self) -> dict[str, Any]:
        return probing_service.get_catalog()

    def save_probing_config(self, category: str, config: dict[str, Any]) -> dict[str, str]:
        return probing_service.save_category_config(category, config)

    def preview_probing(
        self, category: str, operation_key: str, config: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        return probing_service.preview_operation(category, operation_key, config)

    def execute_probing(
        self, category: str, operation_key: str, config: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        res = probing_service.preview_operation(category, operation_key, config)
        if not res["ok"]:
            raise SessionBadRequestError(res["error"] or "Missing probing parameters")
        self.send_mdi(res["command"])
        return res


class MakeraSessionAdapter(WebSessionAdapter):
    """Live session adapter binding WebService to Makera, Controller, and CNC."""

    def __init__(self, makera_root: Any) -> None:
        super().__init__()
        self._root = makera_root
        self._transfer_lock = threading.Lock()
        self._transfer_state: dict[str, Any] = {
            "active": False,
            "kind": None,
            "text": "",
            "percent": 0.0,
            "cancelable": True,
        }

        # Async coordination waiters for machine directory listing & WCS queries
        self._dir_waiter_lock = threading.Lock()
        self._dir_waiter: tuple[str, asyncio.AbstractEventLoop, asyncio.Future[list[dict[str, Any]]]] | None = None

        self._wcs_lock = threading.Lock()
        self._wcs_cache: dict[str, list[float]] = {}
        self._wcs_waiter: tuple[asyncio.AbstractEventLoop, asyncio.Future[dict[str, list[float]]]] | None = None

        controller = getattr(self._root, "controller", None)
        if controller is not None:
            controller.wcs_web_callback = self.on_wcs_data

    # ------------------------------------------------------------------
    # Kivy main-thread marshaling helpers
    # ------------------------------------------------------------------
    def _on_ui(self, fn: Callable[[], Any], timeout: float = 10.0) -> Any:
        """Execute *fn* synchronously on the Kivy main thread and return its result."""
        from kivy.clock import Clock

        fut: Future[Any] = Future()

        def _runner(_dt: float) -> None:
            try:
                fut.set_result(fn())
            except Exception as exc:
                fut.set_exception(exc)

        Clock.schedule_once(_runner, 0)
        return fut.result(timeout=timeout)

    def _on_ui_nowait(self, fn: Callable[[], Any]) -> None:
        """Schedule *fn* on the Kivy main thread without blocking."""
        from kivy.clock import Clock

        def _runner(_dt: float) -> None:
            try:
                fn()
            except Exception:
                logger.exception("Scheduled UI task failed")

        Clock.schedule_once(_runner, 0)

    def _require_connected(self) -> tuple[Any, Any]:
        """Return (app, controller) after ensuring the machine connection is open."""
        from kivy.app import App

        app = App.get_running_app()
        controller = self._root.controller
        if app is None or controller is None or controller.stream is None:
            raise SessionNotReadyError("Machine is not connected")
        return app, controller

    def _require_idle(self) -> tuple[Any, Any]:
        """Return (app, controller) after ensuring the machine is in Idle state."""
        app, controller = self._require_connected()
        if app.state != "Idle":
            raise SessionConflictError(f"Machine must be Idle (currently {app.state})")
        return app, controller

    def _require_no_transfer(self) -> None:
        """Reject concurrent file transfers or SD directory mutations."""
        if (
            getattr(self._root, "uploading", False)
            or getattr(self._root, "downloading", False)
            or getattr(self._root, "decompstatus", False)
            or self._root.controller.sendNUM != 0
            or self._root.controller.loadNUM != 0
        ):
            raise SessionConflictError("A file transfer or machine file operation is already in progress")

    # ------------------------------------------------------------------
    # Hooks called by Makera in main.py
    # ------------------------------------------------------------------
    def on_remote_dir_loaded(self, listed_path: str | None, file_list: list[dict[str, Any]]) -> None:
        from carveracontroller.ui.file_browser.sources import machine_path_key

        with self._dir_waiter_lock:
            waiter = self._dir_waiter
            if waiter is None:
                return
            expected_path, loop, fut = waiter
            if listed_path is not None and machine_path_key(listed_path) != machine_path_key(expected_path):
                return
            self._dir_waiter = None

        if not fut.done():
            loop.call_soon_threadsafe(fut.set_result, list(file_list or []))

    def on_remote_dir_error(self, sent_path: str | None, error_msg: str) -> None:
        from carveracontroller.ui.file_browser.sources import machine_path_key

        with self._dir_waiter_lock:
            waiter = self._dir_waiter
            if waiter is None:
                return
            expected_path, loop, fut = waiter
            if sent_path is not None and machine_path_key(sent_path) != machine_path_key(expected_path):
                return
            self._dir_waiter = None

        if not fut.done():
            loop.call_soon_threadsafe(fut.set_exception, SessionNotReadyError(error_msg or "Failed to list directory"))

    def on_wcs_data(self, wcs_data: dict[str, list[float]]) -> None:
        with self._wcs_lock:
            self._wcs_cache = {k: list(v) for k, v in (wcs_data or {}).items()}
            waiter = self._wcs_waiter
            self._wcs_waiter = None
        if waiter is not None:
            loop, fut = waiter
            if not fut.done():
                loop.call_soon_threadsafe(fut.set_result, dict(self._wcs_cache))
        self.emit_event("wcs", self._format_wcs_payload(self._wcs_cache))

    def on_transfer_progress(
        self,
        active: bool,
        *,
        kind: str | None = None,
        text: str | None = None,
        percent: float | None = None,
        cancelable: bool | None = None,
    ) -> None:
        with self._transfer_lock:
            self._transfer_state["active"] = bool(active)
            if not active:
                self._transfer_state["kind"] = None
                self._transfer_state["text"] = ""
                self._transfer_state["percent"] = 0.0
                self._transfer_state["cancelable"] = True
            else:
                if kind is not None:
                    self._transfer_state["kind"] = kind
                if text is not None:
                    self._transfer_state["text"] = text
                if percent is not None:
                    self._transfer_state["percent"] = max(0.0, min(100.0, float(percent)))
                if cancelable is not None:
                    self._transfer_state["cancelable"] = bool(cancelable)
            snapshot = dict(self._transfer_state)
        self.emit_event("transfer", snapshot)

    def on_gcode_loaded(self) -> None:
        self._gcode_version += 1
        self.emit_event("gcode_loaded", {"gcode_version": self._gcode_version})

    # ------------------------------------------------------------------
    # State & Theme Snapshot
    # ------------------------------------------------------------------
    def _extract_theme_css(self) -> dict[str, Any]:
        from carveracontroller.ui.theme import get_theme

        theme = get_theme()
        token_names = (
            "bg",
            "surface",
            "surface_raised",
            "jog_page",
            "jog_pad",
            "control",
            "control_disabled",
            "mdi_send_bg",
            "mdi_send_text",
            "menu",
            "text",
            "icon",
            "text_muted",
            "text_disabled",
            "text_secondary",
            "text_inverse",
            "text_label",
            "text_on_fill",
            "accent_text",
            "accent",
            "primary",
            "primary_down",
            "danger",
            "danger_down",
            "danger_text",
            "warning",
            "warning_text",
            "success",
            "success_fill",
            "success_text",
            "info_text",
            "toggle_on",
            "toggle_off",
            "active_color",
            "track",
            "panel",
            "panel_deep",
            "panel_inset",
            "row",
            "row_alt",
            "row_strip",
            "row_selected",
            "field_bg",
            "border",
            "axis_x",
            "axis_y",
            "axis_z",
            "axis_a",
            "map_bg",
            "map_anchor",
            "map_anchor_active",
            "map_origin",
            "map_work_area",
            "map_zprobe",
            "map_leveling",
            "machine_idle",
            "machine_pause",
            "machine_run",
            "machine_tool",
            "machine_hold",
            "machine_alarm",
            "machine_home",
            "machine_wait",
            "machine_disable",
            "machine_sleep",
            "machine_not_connected",
        )
        tokens: dict[str, Any] = {"name": str(getattr(theme, "name", "dark"))}
        for name in token_names:
            val = getattr(theme, name, None)
            if val is not None:
                tokens[name] = rgba_to_css(val)

        # Tool colors 1..10 for 3D viewer and legend consistency
        tool_colors: list[str] = []
        for idx in range(1, 11):
            val = getattr(theme, f"viewer_tool_color_{idx}", None)
            if val is not None:
                tool_colors.append(rgba_to_css(val))
        tokens["tool_colors"] = tool_colors
        return tokens

    def _extract_active_prompt(self, app: Any) -> dict[str, Any] | None:
        from carveracontroller.CNC import CNC
        from carveracontroller.Controller import NOT_CONNECTED
        from carveracontroller.translation import tr

        state = app.state
        if state == "Alarm":
            halt_reason = int(CNC.vars.get("halt_reason", 1))
            alarm_msg = str(CNC.vars.get("alarm_message") or "")
            e_stop_engaged = bool(CNC.vars.get("st_e_stop", 0))
            if halt_reason < 20:
                title = (
                    getattr(getattr(self._root, "unlock_popup", None), "lb_title", None)
                    and self._root.unlock_popup.lb_title.text
                ) or tr._("Machine Is Halted!")
                body = alarm_msg or tr._("Choose unlock option:")
                return {
                    "type": "alarm_unlock",
                    "title": title,
                    "message": body,
                    "e_stop_engaged": e_stop_engaged,
                    "actions": [
                        {"id": "unlock", "label": tr._("Unlock"), "style": "primary"},
                        {"id": "unlock_safe_z", "label": tr._("Unlock & Safe Z"), "style": "secondary"},
                    ],
                }
            title = (
                getattr(getattr(self._root, "confirm_popup", None), "lb_title", None)
                and self._root.confirm_popup.lb_title.text
            ) or tr._("Machine Is Halted!")
            if halt_reason > 40:
                msg = tr._("Please manually switch off/on the machine!")
                actions = [{"id": "reset", "label": tr._("Reset"), "style": "danger"}]
            elif halt_reason > 20:
                msg = tr._("Confirm to reset machine?")
                actions = [{"id": "reset", "label": tr._("Reset"), "style": "danger"}]
            else:
                msg = tr._("Confirm to unlock machine?")
                actions = [{"id": "unlock", "label": tr._("Unlock"), "style": "primary"}]
            if alarm_msg:
                msg = f"{alarm_msg}\n{msg}"
            return {
                "type": "alarm_reset",
                "title": title,
                "message": msg,
                "e_stop_engaged": e_stop_engaged,
                "actions": actions,
            }

        if state == "Sleep":
            return {
                "type": "sleep_reset",
                "title": tr._("Machine Is Sleeping"),
                "message": tr._("Confirm to reset machine?"),
                "actions": [{"id": "reset", "label": tr._("Reset"), "style": "primary"}],
            }

        if state == "Tool":
            confirm_popup = getattr(self._root, "confirm_popup", None)
            title = confirm_popup.lb_title.text if confirm_popup and confirm_popup.lb_title.text else tr._("Changing Tool")
            msg = confirm_popup.lb_content.text if confirm_popup and confirm_popup.lb_content.text else tr._(
                "Confirm tool change to proceed."
            )
            return {
                "type": "tool_change",
                "title": title,
                "message": msg,
                "actions": [
                    {"id": "tool_confirm", "label": tr._("Confirm"), "style": "primary"},
                    {"id": "tool_abort", "label": tr._("Abort"), "style": "danger"},
                ],
            }

        recon = getattr(self._root, "reconnection_popup", None)
        if state == NOT_CONNECTED and recon is not None and getattr(recon, "_is_open", False):
            return {
                "type": "reconnection",
                "title": tr._("Connection Lost"),
                "message": tr._("Machine disconnected. Reconnect to last address?"),
                "actions": [
                    {"id": "reconnect_now", "label": tr._("Reconnect"), "style": "primary"},
                    {"id": "reconnect_cancel", "label": tr._("Dismiss"), "style": "secondary"},
                ],
            }

        return None

    def get_state_snapshot(self) -> dict[str, Any]:
        from carveracontroller.CNC import CNC
        from carveracontroller.Controller import CONN_WIFI, NOT_CONNECTED
        from carveracontroller.ui.config_run.CoordPopup import filter_background_images

        def _read() -> dict[str, Any]:
            from kivy.app import App
            from kivy.config import Config

            app = App.get_running_app()
            ctrl = self._root.controller
            if app is None:
                return {"state": NOT_CONNECTED, "connected": False}

            coord_popup = getattr(self._root, "coord_popup", None)
            viewer = getattr(self._root, "gcode_viewer", None)

            # Macro button titles from controller config
            macros: list[dict[str, Any]] = []
            import json as _json

            for idx in (1, 2, 3):
                raw_macro = Config.get("carvera", f"touch_macro_{idx}", fallback="")
                name = f"Macro {idx}"
                configured = False
                if raw_macro:
                    try:
                        parsed = _json.loads(raw_macro)
                        if parsed.get("name"):
                            name = str(parsed["name"])
                        configured = bool((parsed.get("gcode") or "").strip())
                    except Exception:
                        pass
                macros.append({"id": idx, "name": name, "configured": configured})

            wcs_names = list(getattr(self._root, "wcs_names", CNC.wcs_names))
            wcs_idx = int(CNC.vars.get("active_coord_system", 0) or 0)
            if not (0 <= wcs_idx < len(wcs_names)):
                wcs_idx = 0
            wcs_name = wcs_names[wcs_idx]
            wcs_descriptions: dict[str, str] = {}
            for w in ("G54", "G55", "G56", "G57", "G58", "G59"):
                wcs_descriptions[w] = Config.get("carvera", f"{w.lower()}_description", fallback=w)

            # Background image choices filtered for active machine model
            bg_list: list[str] = []
            selected_bg = Config.get("carvera", "background_image", fallback="None") or "None"
            if coord_popup is not None:
                bg_list = filter_background_images(
                    getattr(coord_popup, "builtin_background_image_files", []),
                    getattr(coord_popup, "custom_background_image_files", []),
                    app.model or "",
                )
                spinner = coord_popup.ids.get("background_image_spinner") if hasattr(coord_popup, "ids") else None
                if spinner is not None and spinner.text:
                    selected_bg = spinner.text

            resume_active = False
            resume_line = None
            if coord_popup is not None and hasattr(coord_popup, "cbx_startline"):
                resume_active = bool(coord_popup.cbx_startline.active)
                txt = (coord_popup.txt_startline.text or "").strip()
                if txt.isdigit() and int(txt) > 0:
                    resume_line = int(txt)

            est_total = float(getattr(viewer, "total_time", 0.0) or 0.0)
            est_remaining = (
                float(self._root._current_remaining_sec())
                if app.playing and hasattr(self._root, "_current_remaining_sec")
                else est_total
            )

            progress_popup = getattr(self._root, "progress_popup", None)
            busy_transfer = bool(
                getattr(self._root, "uploading", False)
                or getattr(self._root, "downloading", False)
                or getattr(self._root, "decompstatus", False)
            )
            with self._transfer_lock:
                # Reconcile stale transfer overlay if desktop progress_popup already closed
                if (
                    self._transfer_state["active"]
                    and progress_popup is not None
                    and not getattr(progress_popup, "_is_open", False)
                    and not busy_transfer
                ):
                    self._transfer_state["active"] = False
                    self._transfer_state["kind"] = None
                    self._transfer_state["text"] = ""
                    self._transfer_state["percent"] = 0.0
                    self._transfer_state["cancelable"] = True
                transfer = dict(self._transfer_state)

            with self._jog_lock:
                cont_owner = self._cont_jog_owner

            conn_type = ""
            if ctrl.stream is not None:
                conn_type = "WiFi" if ctrl.connection_type == CONN_WIFI else "USB"

            ext_active = False
            ext_btn = self._root.ids.get("ext_control_btn") if hasattr(self._root, "ids") else None
            if ext_btn is not None:
                ext_active = ext_btn.state == "down"

            return {
                "state": app.state,
                "connected": app.state != NOT_CONNECTED and ctrl.stream is not None,
                "comms_waiting": bool(getattr(self._root, "comms_waiting", 0)),
                "connection_type": conn_type,
                "connection_address": str(getattr(ctrl, "connection_address", "") or ""),
                "past_machine_addr": str(getattr(self._root, "past_machine_addr", "") or ""),
                "model": str(app.model or ""),
                "fw_version": str(getattr(self._root, "fw_version", "") or ""),
                "is_community_firmware": bool(app.is_community_firmware),
                "fw_version_digitized": float(app.fw_version_digitized or 0),
                "has_atc": bool(app.has_atc),
                "has_4axis": bool(app.has_4axis),
                "has_anchor2": bool(app.has_anchor2),
                "lasering": bool(app.lasering),
                "playing": bool(app.playing),
                "spindle_or_laser_is_on": bool(app.spindle_or_laser_is_on),
                "jog_controls_enabled": bool(app.jog_controls_enabled),
                "wx": float(CNC.vars.get("wx", 0.0)),
                "wy": float(CNC.vars.get("wy", 0.0)),
                "wz": float(CNC.vars.get("wz", 0.0)),
                "wa": float(CNC.vars.get("wa", 0.0)),
                "mx": float(CNC.vars.get("mx", 0.0)),
                "my": float(CNC.vars.get("my", 0.0)),
                "mz": float(CNC.vars.get("mz", 0.0)),
                "ma": float(CNC.vars.get("ma", 0.0)),
                "wcox": float(CNC.vars.get("wcox", 0.0)),
                "wcoy": float(CNC.vars.get("wcoy", 0.0)),
                "wcoz": float(CNC.vars.get("wcoz", 0.0)),
                "active_coord_system": wcs_idx,
                "wcs_name": wcs_name,
                "wcs_names": wcs_names,
                "wcs_descriptions": wcs_descriptions,
                "rotation_angle": float(CNC.vars.get("rotation_angle", 0.0)),
                "can_rotate_wcs": bool(CNC.can_rotate_wcs),
                "max_delta": float(CNC.vars.get("max_delta", 0.0)),
                "curfeed": float(CNC.vars.get("curfeed", 0.0)),
                "tarfeed": float(CNC.vars.get("tarfeed", 0.0)),
                "OvFeed": int(CNC.vars.get("OvFeed", 100)),
                "curspindle": float(CNC.vars.get("curspindle", 0.0)),
                "tarspindle": float(CNC.vars.get("tarspindle", 0.0)),
                "OvSpindle": int(CNC.vars.get("OvSpindle", 100)),
                "spindletemp": float(CNC.vars.get("spindletemp", 0.0)),
                "vacuummode": int(CNC.vars.get("vacuummode", 0)),
                "extoutmode": int(CNC.vars.get("extoutmode", 0)),
                "autoblowmode": int(CNC.vars.get("autoblowmode", 0)),
                "autobedcleanmode": int(CNC.vars.get("autobedcleanmode", 0)),
                "ionizermode": int(CNC.vars.get("ionizermode", 0)),
                "tl_requested": int(CNC.vars.get("tl_requested", 0)),
                "tl_recording": int(CNC.vars.get("tl_recording", 0)),
                "tl_status": int(CNC.vars.get("tl_status", 0)),
                "sw_spindle": int(CNC.vars.get("sw_spindle", 0)),
                "sl_spindle": int(CNC.vars.get("sl_spindle", 0)),
                "sl_spindlefan": int(CNC.vars.get("sl_spindlefan", 0)),
                "sw_vacuum": int(CNC.vars.get("sw_vacuum", 0)),
                "sl_vacuum": int(CNC.vars.get("sl_vacuum", 0)),
                "sw_light": int(CNC.vars.get("sw_light", 0)),
                "sw_air": int(CNC.vars.get("sw_air", 0)),
                "sw_tool_sensor_pwr": int(CNC.vars.get("sw_tool_sensor_pwr", 0)),
                "sw_wp_charge_pwr": int(CNC.vars.get("sw_wp_charge_pwr", 0)),
                "lasermode": int(CNC.vars.get("lasermode", 0)),
                "laserstate": int(CNC.vars.get("laserstate", 0)),
                "lasertesting": int(CNC.vars.get("lasertesting", 0)),
                "laserpower": float(CNC.vars.get("laserpower", 0.0)),
                "laserscale": int(CNC.vars.get("laserscale", 100)),
                "sl_laser": int(CNC.vars.get("sl_laser", 0)),
                "tool": int(CNC.vars.get("tool", -1)),
                "target_tool": int(CNC.vars.get("target_tool", -1)),
                "target_collet_type": int(CNC.vars.get("target_collet_type", 0)),
                "cutter_comp_mode": int(CNC.vars.get("cutter_comp_mode", 0)),
                "tool_diameter": float(CNC.vars.get("tool_diameter", 0.0)),
                "tool_diameter_wear": float(CNC.vars.get("tool_diameter_wear", 0.0)),
                "tlo": float(CNC.vars.get("tlo", 0.0)),
                "wpvoltage": float(CNC.vars.get("wpvoltage", 0.0)),
                "atc_state": int(CNC.vars.get("atc_state", 0)),
                "halt_reason": int(CNC.vars.get("halt_reason", 1)),
                "alarm_message": str(CNC.vars.get("alarm_message") or ""),
                "jog_mode": "continuous" if ctrl.jog_mode == ctrl.JOG_MODE_CONTINUOUS else "step",
                "can_continuous_jog": bool(self._root.can_toggle_jog_mode()),
                "jog_speed": int(ctrl.jog_speed),
                "jog_speed_choices": [{"value": v, "label": lbl} for v, lbl in JOG_SPEED_CHOICES],
                "continuous_jog_active": bool(ctrl.continuous_jog_active),
                "cont_jog_owner": cont_owner,
                "jog_step_xy": str(app.jog_step_xy),
                "jog_step_z": str(app.jog_step_z),
                "jog_step_a": str(app.jog_step_a),
                "allow_jogging_while_machine_running": self._root.allow_jogging_while_machine_running == "1",
                "allow_jogging_while_spindle_on": self._root.allow_jogging_while_spindle_on == "1",
                "allow_mdi_while_machine_running": self._root.allow_mdi_while_machine_running == "1",
                "invert_y_axis_jogging": bool(app.invert_y_axis_jogging),
                "ext_control_active": ext_active,
                "macros": macros,
                "selected_remote_filename": str(app.selected_remote_filename or ""),
                "selected_local_filename": str(app.selected_local_filename or ""),
                "selected_file_line_count": int(getattr(self._root, "selected_file_line_count", 0) or 0),
                "playedlines": int(CNC.vars.get("playedlines", 0) or 0),
                "playedpercent": float(
                    self._root.wpb_play.value if getattr(self._root, "wpb_play", None) else CNC.vars.get("playedpercent", 0)
                ),
                "playedseconds": float(CNC.vars.get("playedseconds", 0) or 0.0),
                "estimated_total_time": est_total,
                "estimated_remaining_time": est_remaining,
                "progress_info": str(getattr(self._root, "progress_info", "") or ""),
                "margin_progress": float(self._root.wpb_margin.value) if getattr(self._root, "wpb_margin", None) else 0.0,
                "zprobe_progress": float(self._root.wpb_zprobe.value) if getattr(self._root, "wpb_zprobe", None) else 0.0,
                "leveling_progress": (
                    float(self._root.wpb_leveling.value) if getattr(self._root, "wpb_leveling", None) else 0.0
                ),
                "used_tools": [int(t) for t in getattr(self._root, "used_tools", []) or []],
                "upcoming_tool": int(getattr(self._root, "upcoming_tool", 0) or 0),
                "gcode_cannot_visualise": bool(getattr(self._root, "gcode_cannot_visualise", False)),
                "resume_at_line_active": resume_active,
                "resume_at_line": resume_line,
                "gcode_version": self._gcode_version,
                "is_4_axis": bool(
                    getattr(viewer, "is_4_axis", None)
                    or getattr(getattr(viewer, "meshmanager", None), "is_4_axis", False)
                )
                if viewer is not None
                else False,
                "coord_config": copy.deepcopy(self._root.coord_config),
                "bounds": {
                    "anchor1_x": float(CNC.vars.get("anchor1_x", -360.158)),
                    "anchor1_y": float(CNC.vars.get("anchor1_y", -234.568)),
                    "anchor2_offset_x": float(CNC.vars.get("anchor2_offset_x", 90.0)),
                    "anchor2_offset_y": float(CNC.vars.get("anchor2_offset_y", 45.0)),
                    "anchor_width": float(CNC.vars.get("anchor_width", 15.0)),
                    "anchor_length": float(CNC.vars.get("anchor_length", 100.0)),
                    "worksize_x": float(CNC.vars.get("worksize_x", 340.0)),
                    "worksize_y": float(CNC.vars.get("worksize_y", 240.0)),
                    "xmin": float(CNC.vars.get("xmin", 0.0)),
                    "xmax": float(CNC.vars.get("xmax", 0.0)),
                    "ymin": float(CNC.vars.get("ymin", 0.0)),
                    "ymax": float(CNC.vars.get("ymax", 0.0)),
                    "laser_module_offset_x": float(CNC.vars.get("laser_module_offset_x", -37.3)),
                    "laser_module_offset_y": float(CNC.vars.get("laser_module_offset_y", 4.8)),
                    "rotation_offset_x": float(CNC.vars.get("rotation_offset_x", -8.0)),
                    "rotation_offset_y": float(CNC.vars.get("rotation_offset_y", 37.5)),
                },
                "background_image": selected_bg,
                "background_images": ["None"] + bg_list,
                "active_prompt": self._extract_active_prompt(app),
                "transfer": transfer,
                "theme": self._extract_theme_css(),
                "web": {
                    "local_files_enabled": self.is_local_files_enabled(),
                },
            }

        return self._on_ui(_read)

    def get_diagnose_snapshot(self) -> dict[str, Any]:
        from carveracontroller.CNC import CNC

        keys = (
            "sw_spindle",
            "sw_spindlefan",
            "sw_vacuum",
            "sw_light",
            "sw_tool_sensor_pwr",
            "sw_air",
            "sw_wp_charge_pwr",
            "sl_spindle",
            "sl_spindlefan",
            "sl_vacuum",
            "sl_laser",
            "st_x_min",
            "st_x_max",
            "st_y_min",
            "st_y_max",
            "st_z_max",
            "st_atc_home",
            "st_probe",
            "st_calibrate",
            "st_cover",
            "st_tool_sensor",
            "st_e_stop",
            "lasermode",
        )
        return {k: CNC.vars.get(k, 0) for k in keys}

    # ------------------------------------------------------------------
    # Motion, Safety & Controls
    # ------------------------------------------------------------------
    def is_jogging_enabled(self) -> bool:
        def _check() -> bool:
            if not self._root.controller or self._root.controller.stream is None:
                return False
            return bool(self._root._machine_allows_jogging())

        return bool(self._on_ui(_check))

    def _hw_start_continuous_jog(self, direction: str) -> None:
        def _run() -> None:
            ctrl = self._root.controller
            if ctrl.jog_mode != ctrl.JOG_MODE_CONTINUOUS:
                if not self._root.can_toggle_jog_mode():
                    raise SessionForbiddenError("Continuous jog requires community firmware >= 2.0.0")
                self._root.update_ui_for_jog_mode_cont()
            ctrl.startContinuousJog(direction)

        self._on_ui(_run)

    def _hw_stop_continuous_jog(self) -> None:
        def _run() -> None:
            ctrl = getattr(self._root, "controller", None)
            if ctrl is not None:
                ctrl.stopContinuousJog()

        self._on_ui_nowait(_run)

    def _hw_step_jog(self, direction: str, speed: float | None = None) -> None:
        def _run() -> None:
            ctrl = self._root.controller
            if ctrl.jog_mode != ctrl.JOG_MODE_STEP:
                self._root.update_ui_for_jog_mode_step()
            ctrl.jog(direction, speed=speed)

        self._on_ui(_run)

    def set_jog_mode(self, mode: str) -> None:
        if mode not in ("step", "continuous"):
            raise SessionBadRequestError("Jog mode must be 'step' or 'continuous'")

        def _run() -> None:
            if mode == "continuous":
                if not self._root.can_toggle_jog_mode():
                    raise SessionForbiddenError("Continuous jog requires community firmware >= 2.0.0")
                self._root.update_ui_for_jog_mode_cont()
            else:
                self._root.update_ui_for_jog_mode_step()

        self._on_ui(_run)

    def set_jog_speed(self, speed: int) -> None:
        val = int(speed)
        valid_speeds = {v for v, _lbl in JOG_SPEED_CHOICES}
        if val not in valid_speeds:
            raise SessionBadRequestError(f"Unsupported jog speed: {val}")
        label = dict(JOG_SPEED_CHOICES)[val]

        def _run() -> None:
            from kivy.app import App

            from carveracontroller.translation import tr

            self._root.controller.jog_speed = val
            app = App.get_running_app()
            if app is not None:
                app.jog_speed_text = tr._("Jog Speed:") + tr._(label)

        self._on_ui(_run)

    def set_jog_steps(self, step_xy: str | None = None, step_z: str | None = None, step_a: str | None = None) -> None:
        def _run() -> None:
            from kivy.app import App

            app = App.get_running_app()
            if app is None:
                return
            if step_xy is not None:
                app.jog_step_xy = str(step_xy)
            if step_z is not None:
                app.jog_step_z = str(step_z)
            if step_a is not None:
                app.jog_step_a = str(step_a)

        self._on_ui(_run)

    def estop(self) -> None:
        def _run() -> None:
            self.stop_continuous_jog(force=True)
            if self._root.controller:
                self._root.controller.estopCommand()

        self._on_ui(_run)

    def abort(self) -> None:
        def _run() -> None:
            if self._root.controller:
                self._root.controller.abortCommand()

        self._on_ui(_run)

    def feed_hold(self, action: str = "toggle") -> None:
        def _run() -> None:
            ctrl = self._root.controller
            if not ctrl:
                return
            if action == "hold":
                ctrl.feedHold()
            elif action == "resume":
                ctrl.resume()
            else:
                ctrl.pause()

        self._on_ui(_run)

    def unlock(self, move_safe_z: bool = False) -> None:
        def _run() -> None:
            self._require_connected()
            if move_safe_z:
                self._root.unlockMachineAndMoveToSafeZ()
            else:
                self._root.unlockMachine()

        self._on_ui(_run)

    def reset_machine(self) -> None:
        def _run() -> None:
            self._require_connected()
            self._root.resetMachine()

        self._on_ui(_run)

    def home(self) -> None:
        def _run() -> None:
            self._require_idle()
            self._root.controller.home()

        self._on_ui(_run)

    def goto_position(self, position: str) -> None:
        allowed = {"Clearance", "Work Origin", "Anchor1", "Anchor2", "Path Origin", "Safe Z", "Machine Home", "WCS Home"}
        if position not in allowed:
            raise SessionBadRequestError(f"Unknown goto position: {position}")

        def _run() -> None:
            _app, ctrl = self._require_idle()
            if position == "Safe Z":
                ctrl.gotoSafeZ()
            elif position == "Machine Home":
                ctrl.gotoMachineHome()
            elif position == "WCS Home":
                ctrl.gotoWCSHome()
            else:
                ctrl.gotoPosition(position)

        self._on_ui(_run)

    def goto_axis(self, x: float | None = None, y: float | None = None, z: float | None = None) -> None:
        def _run() -> None:
            _app, ctrl = self._require_idle()
            ctrl.goto(x=x, y=y, z=z)

        self._on_ui(_run)

    def wcs_action(self, action: str, **kwargs: Any) -> None:
        def _run() -> None:
            _app, ctrl = self._require_idle()
            if action == "set":
                ctrl.wcs_set(
                    x=kwargs.get("x"),
                    y=kwargs.get("y"),
                    z=kwargs.get("z"),
                    a=kwargs.get("a"),
                )
            elif action == "set_a":
                ctrl.wcs_set_a(kwargs.get("a"))
            elif action == "shrink_a":
                ctrl.shrinkA()
            elif action == "rapid_move_a":
                ctrl.rapid_move_a(float(kwargs["a"]))
            elif action == "set_rotation":
                ctrl.setRotation(float(kwargs["angle"]))
            elif action == "clear_rotation":
                ctrl.wcsClearRotation()
            elif action == "clear_autolevel":
                ctrl.clearAutoLeveling()
            else:
                raise SessionBadRequestError(f"Unknown WCS action: {action}")

        self._on_ui(_run)

    def trigger_control(self, action: str, payload: dict[str, Any]) -> None:
        def _run() -> None:
            app, ctrl = self._require_idle()
            if action == "margin":
                if not app.selected_remote_filename:
                    raise SessionBadRequestError("No remote file selected")
                self._root.coord_popup.mode = "Margin"
                self._root.coord_popup.set_config("margin", "active", True)
                self._root.coord_popup.set_config("zprobe", "active", False)
                self._root.coord_popup.set_config("leveling", "active", False)
                self._root.apply(False)
            elif action == "zprobe":
                if not app.selected_remote_filename:
                    raise SessionBadRequestError("No remote file selected")
                self._root.coord_popup.mode = "ZProbe"
                self._root.coord_popup.set_config("margin", "active", False)
                self._root.coord_popup.set_config("zprobe", "active", True)
                self._root.coord_popup.set_config("leveling", "active", False)
                self._root.apply(False)
            elif action == "autolevel":
                if not app.selected_remote_filename:
                    raise SessionBadRequestError("No remote file selected")
                if app.has_4axis:
                    raise SessionBadRequestError("Auto leveling is disabled for 4-axis jobs")
                self._root.coord_popup.mode = "Leveling"
                self._root.coord_popup.set_config("margin", "active", False)
                self._root.coord_popup.set_config("zprobe", "active", True)
                self._root.coord_popup.set_config("leveling", "active", True)
                self._root.apply(False)
            elif action == "xyz_probe":
                height = float(payload["height"])
                diameter = float(payload["diameter"])
                ctrl.xyzProbe(height, diameter)
            else:
                raise SessionBadRequestError(f"Unknown control action: {action}")

        self._on_ui(_run)

    def run_macro(self, macro_id: int) -> None:
        if macro_id not in (1, 2, 3):
            raise SessionBadRequestError("Macro ID must be 1, 2, or 3")

        def _run() -> None:
            self._require_idle()
            self._root.run_macro(macro_id)

        self._on_ui(_run)

    def set_override(self, kind: str, value: float) -> None:
        def _run() -> None:
            app, ctrl = self._require_connected()
            val = float(value)
            if kind == "feed":
                if app.state not in ("Idle", "Run", "Pause", "Hold"):
                    raise SessionConflictError("Feed override unavailable in current state")
                val = max(10.0, min(300.0, val))
                ctrl.setFeedScale(val)
                if hasattr(self._root, "feed_drop_down") and self._root.feed_drop_down:
                    self._root.feed_drop_down.scale_slider.set_flag = True
                    self._root.feed_drop_down.scale_slider.value = val
            elif kind == "spindle":
                if app.state not in ("Idle", "Run", "Pause", "Hold"):
                    raise SessionConflictError("Spindle override unavailable in current state")
                val = max(10.0, min(300.0, val))
                ctrl.setSpindleScale(val)
                if hasattr(self._root, "spindle_drop_down") and self._root.spindle_drop_down:
                    self._root.spindle_drop_down.scale_slider.set_flag = True
                    self._root.spindle_drop_down.scale_slider.value = val
            elif kind == "laser":
                val = max(1.0, min(300.0, val))
                ctrl.setLaserScale(val)
                if hasattr(self._root, "laser_drop_down") and self._root.laser_drop_down:
                    self._root.laser_drop_down.scale_slider.set_flag = True
                    self._root.laser_drop_down.scale_slider.value = val
            else:
                raise SessionBadRequestError(f"Unknown override kind: {kind}")

        self._on_ui(_run)

    def set_peripheral(self, name: str, value: Any, confirmed: bool = False) -> None:
        def _run() -> None:
            _app, ctrl = self._require_connected()
            if name == "light":
                ctrl.setLightSwitch(bool(value))
            elif name == "ext_control":
                pwm = int(value) if not isinstance(value, bool) else (100 if value else 0)
                ctrl.setExternalControl(pwm)
            elif name == "vacuum_mode":
                ctrl.setVacuumMode(bool(value))
            elif name == "vacuum_power":
                ctrl.setVacuumPower(int(value))
            elif name == "extout_mode":
                ctrl.setExtOutMode(bool(value))
            elif name == "autoblow_mode":
                ctrl.setAutoBlowMode(bool(value))
            elif name == "autobedclean_mode":
                ctrl.setAutoBedCleanMode(bool(value))
            elif name == "ionizer_mode":
                ctrl.setIonizerMode(bool(value))
            elif name == "timelapse_record":
                ctrl.setTimelapseRecord(bool(value))
            elif name == "spindle_switch":
                rpm = value.get("rpm") if isinstance(value, dict) else None
                active = bool(value.get("active")) if isinstance(value, dict) else bool(value)
                ctrl.setSpindleSwitch(active, rpm)
            elif name == "spindle_fan":
                ctrl.setSpindlefanPower(int(value))
            elif name == "laser_mode":
                enable = bool(value)
                if enable and not confirmed:
                    raise SessionBadRequestError("Laser safety confirmation is required to enable laser mode")
                ctrl.setLaserMode(enable)
            elif name == "laser_test":
                ctrl.setLaserTest(bool(value))
            elif name == "laser_power":
                ctrl.setLaserPower(float(value))
            elif name == "tool_sensor_pwr":
                ctrl.setToolSensorSwitch(bool(value))
            elif name == "air":
                ctrl.setAirSwitch(bool(value))
            elif name == "wp_charge_pwr":
                ctrl.setPWChargeSwitch(bool(value))
            else:
                raise SessionBadRequestError(f"Unknown peripheral: {name}")

        self._on_ui(_run)

    def tool_action(self, action: str, tool: Any = None) -> None:
        def _run() -> None:
            _app, ctrl = self._require_idle()
            if action == "change":
                if tool is None or str(tool).strip() == "":
                    raise SessionBadRequestError("Tool identifier is required")
                ctrl.change_tool_command(str(tool).strip())
            elif action == "set":
                if tool is None or str(tool).strip() == "":
                    raise SessionBadRequestError("Tool identifier is required")
                ctrl.set_tool_command(str(tool).strip())
            elif action == "drop":
                ctrl.dropToolCommand()
            elif action == "calibrate":
                ctrl.calibrateToolCommand()
            elif action == "clamp":
                ctrl.clampToolCommand()
            elif action == "unclamp":
                ctrl.unclampToolCommand()
            elif action == "pair_wp":
                ctrl.pairWP()
            else:
                raise SessionBadRequestError(f"Unknown tool action: {action}")

        self._on_ui(_run)

    def send_mdi(self, command: str) -> None:
        text = (command or "").strip()
        if not text:
            return

        if text.lower() == "clear":
            self.clear_mdi_history()

            def _clear_ui() -> None:
                self._root.manual_rv.data = []

            self._on_ui(_clear_ui)
            return

        def _run() -> None:
            from carveracontroller.addons.intellisense.engine import correct_command_case

            app, ctrl = self._require_connected()
            if app.playing and self._root.allow_mdi_while_machine_running != "1":
                raise SessionForbiddenError("MDI commands are disabled while machine is running")
            if app.state == "Alarm" and not text.startswith("$"):
                raise SessionConflictError("Machine is in Alarm state")

            sanitized = "\n".join(ln for ln in text.splitlines() if ln.strip().lower() != "clear")
            if getattr(self._root, "mdi_auto_correct_case", False):
                sanitized = "\n".join(correct_command_case(ln) for ln in sanitized.splitlines())
            if sanitized:
                ctrl.executeCommand(sanitized)

        self._on_ui(_run)

    # ------------------------------------------------------------------
    # Machine Connection Management
    # ------------------------------------------------------------------
    def list_usb_ports(self) -> list[dict[str, Any]]:
        from carveracontroller import Utils

        entries = Utils.list_identifiable_usb_devices()
        return [
            {
                "device_path": str(e.get("device_path") or ""),
                "label": str(e.get("label") or e.get("device_path") or ""),
                "serial": str(e.get("serial") or ""),
                "vid_pid": str(e.get("vid_pid") or ""),
            }
            for e in entries
        ]

    async def scan_wifi_machines(self) -> list[dict[str, Any]]:
        from carveracontroller.WIFIStream import MachineDetector

        def _scan_sync() -> list[dict[str, Any]]:
            detector = MachineDetector()
            detector.query_for_machines()
            if detector.sock is None:
                return []
            try:
                for _ in range(32):
                    res = detector.check_for_responses()
                    if res is not None:
                        return list(res)
                    time.sleep(0.1)
            finally:
                try:
                    if detector.sock is not None:
                        detector.sock.close()
                except Exception:
                    pass
            return list(detector.machine_list or [])

        return await asyncio.to_thread(_scan_sync)

    def connect_usb(self, device: str) -> None:
        if not device or not device.strip():
            raise SessionBadRequestError("USB device path is required")
        self._on_ui(lambda: self._root.openUSB(device.strip()))

    def connect_wifi(self, address: str) -> None:
        addr = (address or "").strip()
        if not addr:
            raise SessionBadRequestError("Machine IP/address is required")
        self._on_ui(lambda: self._root.openWIFI(addr))

    def reconnect(self) -> bool:
        return bool(self._on_ui(lambda: self._root.reconnect_last_connection(quiet=True, for_app_launch=False)))

    def disconnect(self) -> None:
        def _run() -> None:
            self.stop_continuous_jog(force=True)
            self._root.close()

        self._on_ui(_run)

    # ------------------------------------------------------------------
    # Safety Prompt Syncing (Desktop <-> Web)
    # ------------------------------------------------------------------
    def respond_prompt(self, action: str) -> None:
        def _dismiss_popups() -> None:
            for attr in ("unlock_popup", "confirm_popup", "reconnection_popup"):
                pop = getattr(self._root, attr, None)
                if pop is not None and (getattr(pop, "showing", False) or getattr(pop, "_is_open", False)):
                    try:
                        pop.dismiss()
                    except Exception:
                        pass

        def _run() -> None:
            if action == "unlock":
                self._require_connected()
                self._root.unlockMachine()
                _dismiss_popups()
            elif action == "unlock_safe_z":
                self._require_connected()
                self._root.unlockMachineAndMoveToSafeZ()
                _dismiss_popups()
            elif action == "reset":
                self._require_connected()
                self._root.resetMachine()
                _dismiss_popups()
            elif action == "tool_confirm":
                self._require_connected()
                self._root.changeTool()
                _dismiss_popups()
            elif action == "tool_abort":
                self._require_connected()
                self._root.controller.abortCommand()
                _dismiss_popups()
            elif action == "reconnect_now":
                _dismiss_popups()
                self._root.attempt_reconnect(quiet=False)
            elif action == "reconnect_cancel":
                if self._root.controller:
                    self._root.controller.cancel_reconnection()
                _dismiss_popups()
            else:
                raise SessionBadRequestError(f"Unknown prompt action: {action}")

        self._on_ui(_run)

    # ------------------------------------------------------------------
    # Remote SD File Manager
    # ------------------------------------------------------------------
    async def list_remote_dir(self, path: str) -> dict[str, Any]:
        from carveracontroller.ui.file_browser.sources import MACHINE_BASE_DIR, is_job_file, machine_path_display

        norm_path = machine_path_display(path or MACHINE_BASE_DIR)

        async with self._get_remote_fs_lock():
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[list[dict[str, Any]]] = loop.create_future()

            def _initiate() -> None:
                self._require_connected()
                self._require_no_transfer()
                with self._dir_waiter_lock:
                    self._dir_waiter = (norm_path, loop, fut)
                if hasattr(self._root, "file_popup") and self._root.file_popup is not None:
                    self._root.file_popup.machine_dir = norm_path
                self._root.request_machine_ls(norm_path)

            try:
                self._on_ui(_initiate)
                entries = await asyncio.wait_for(fut, timeout=8.0)
            except asyncio.TimeoutError as exc:
                with self._dir_waiter_lock:
                    self._dir_waiter = None
                raise SessionNotReadyError(f"Timed out listing remote directory '{norm_path}'") from exc
            except Exception:
                with self._dir_waiter_lock:
                    self._dir_waiter = None
                raise

        formatted = [
            {
                "name": str(e.get("name") or ""),
                "path": str(e.get("path") or ""),
                "is_dir": bool(e.get("is_dir")),
                "size": int(e.get("size") or 0),
                "date": float(e.get("date") or 0.0),
                "is_job": False if e.get("is_dir") else bool(is_job_file(str(e.get("name") or ""))),
            }
            for e in entries
        ]
        formatted.sort(key=lambda e: (0 if e["is_dir"] else 1, e["name"].casefold()))
        return {"path": norm_path, "entries": formatted}

    async def select_remote_file(self, remote_path: str) -> dict[str, Any]:
        from carveracontroller.ui.file_browser.sources import is_job_file, machine_path_display

        norm_remote = machine_path_display(remote_path)
        if not is_job_file(os.path.basename(norm_remote)):
            raise SessionBadRequestError("Selected file is not a supported G-code job file")

        def _prepare() -> str:
            from kivy.app import App

            app, _ctrl = self._require_connected()
            self._require_no_transfer()
            remote_post_path = norm_remote.replace("/sd/", "").lstrip("/")
            local_path = os.path.join(self._root.temp_dir, remote_post_path)
            app.selected_local_filename = local_path
            app.selected_remote_filename = norm_remote
            if self._root.wpb_play is not None:
                self._root.wpb_play.value = 0
            self._root.downloading_file = norm_remote
            self._root.downloading_size = self._lookup_remote_size(norm_remote)
            self._root.downloading_config = False
            return local_path

        local_path = self._on_ui(_prepare)
        await asyncio.to_thread(self._root.doDownload, norm_remote, local_path, True, True)
        return {"remote_path": norm_remote, "local_path": local_path}

    def _lookup_remote_size(self, norm_remote: str) -> int:
        popup = getattr(self._root, "file_popup", None)
        if popup is not None:
            for entry in getattr(popup, "_machine_entries", None) or []:
                path = str(entry.get("path") or "").replace("\\", "/")
                if path == norm_remote:
                    return int(entry.get("size") or 0)
        return 0

    async def delete_remote_file(self, remote_path: str) -> dict[str, Any]:
        from carveracontroller.ui.file_browser.sources import is_machine_root, machine_path_display

        norm_remote = machine_path_display(remote_path)
        if is_machine_root(norm_remote) or norm_remote in ("/sd", "/"):
            raise SessionForbiddenError("Cannot delete protected root directory")

        async with self._get_remote_fs_lock():
            def _start() -> None:
                self._require_connected()
                self._require_no_transfer()
                self._root.removeRemoteFile(norm_remote)

            self._on_ui(_start)
            await self._wait_load_complete(timeout=8.0)
        return {"deleted": norm_remote}

    async def rename_remote_file(self, remote_path: str, new_name: str) -> dict[str, Any]:
        from carveracontroller.ui.file_browser.sources import machine_child_entry_path, machine_path_display

        norm_remote = machine_path_display(remote_path)
        clean_name = sanitize_upload_filename(new_name)
        parent = os.path.dirname(norm_remote).replace("\\", "/") or "/sd/gcodes"
        new_path = machine_child_entry_path(parent, clean_name)

        async with self._get_remote_fs_lock():
            def _start() -> None:
                from carveracontroller.Controller import LOAD_MV

                _app, ctrl = self._require_connected()
                self._require_no_transfer()
                ctrl.sendNUM = 0
                ctrl.loadNUM = LOAD_MV
                ctrl.loadEOF = False
                ctrl.loadERR = False
                self._root.short_load_time = time.time()
                if hasattr(self._root, "file_popup") and self._root.file_popup is not None:
                    self._root.file_popup.selected_machine_file = norm_remote
                ctrl.mvCommand(os.path.normpath(norm_remote), os.path.normpath(new_path))

            self._on_ui(_start)
            await self._wait_load_complete(timeout=8.0)
        return {"old_path": norm_remote, "new_path": new_path}

    async def mkdir_remote(self, parent_dir: str, name: str) -> dict[str, Any]:
        from carveracontroller.ui.file_browser.sources import (
            MACHINE_BASE_DIR,
            machine_child_entry_path,
            machine_path_display,
        )

        norm_parent = machine_path_display(parent_dir or MACHINE_BASE_DIR)
        clean_name = sanitize_upload_filename(name)
        target_dir = machine_child_entry_path(norm_parent, clean_name)

        async with self._get_remote_fs_lock():
            def _start() -> None:
                from carveracontroller.Controller import LOAD_MKDIR

                _app, ctrl = self._require_connected()
                self._require_no_transfer()
                ctrl.sendNUM = 0
                ctrl.loadNUM = LOAD_MKDIR
                ctrl.loadEOF = False
                ctrl.loadERR = False
                self._root.short_load_time = time.time()
                ctrl.mkdirCommand(os.path.normpath(target_dir))

            self._on_ui(_start)
            await self._wait_load_complete(timeout=8.0)
        return {"created": target_dir}

    async def _wait_load_complete(self, timeout: float = 8.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._root.controller.loadNUM == 0:
                return
            await asyncio.sleep(0.05)
        raise SessionNotReadyError("Timed out waiting for machine file operation")

    async def upload_file_to_remote(
        self,
        local_source_path: str,
        remote_filename: str,
        target_remote_dir: str,
        *,
        select_after: bool = False,
    ) -> dict[str, Any]:
        from carveracontroller.ui.file_browser.sources import MACHINE_BASE_DIR, machine_path_display

        safe_name = sanitize_upload_filename(remote_filename)
        norm_dir = machine_path_display(target_remote_dir or MACHINE_BASE_DIR)

        staging_dir = tempfile.mkdtemp(prefix="carvera_web_stage_", dir=self._root.temp_dir)
        staged_path = os.path.join(staging_dir, safe_name)
        shutil.copyfile(local_source_path, staged_path)

        loop = asyncio.get_running_loop()
        done_fut: asyncio.Future[tuple[str, str]] = loop.create_future()

        def _on_uploaded(remote_p: str, local_p: str) -> None:
            if select_after:
                self._root.select_file(remote_p, local_p)
            if not done_fut.done():
                loop.call_soon_threadsafe(done_fut.set_result, (remote_p, local_p))

        async with self._get_remote_fs_lock():
            def _start() -> None:
                self._require_idle()
                self._require_no_transfer()
                if hasattr(self._root, "file_popup") and self._root.file_popup is not None:
                    self._root.file_popup.firmware_mode = False
                self._root._batch_kind = None
                self._root._batch_upload = False
                self._root.uploadLocalFile(
                    staged_path,
                    callback=_on_uploaded,
                    firmware=False,
                    target_remote_dir=norm_dir,
                )

            try:
                self._on_ui(_start)
                # Poll alongside done_fut; give a short grace window when waiting on .lz
                # decompression scheduling (_start_decompress_wait runs +0.2s after doUpload).
                idle_streak = 0
                while not done_fut.done():
                    await asyncio.sleep(0.1)
                    still_busy = bool(
                        getattr(self._root, "uploading", False)
                        or getattr(self._root, "decompstatus", False)
                        or getattr(self._root, "pending_decompress_callback", None) is not None
                        or self._root.controller.sendNUM != 0
                    )
                    if still_busy:
                        idle_streak = 0
                    else:
                        idle_streak += 1
                        if idle_streak >= 6:
                            break
                if not done_fut.done():
                    raise SessionNotReadyError("File upload failed or was cancelled")
                remote_out, local_out = done_fut.result()
            finally:
                shutil.rmtree(staging_dir, ignore_errors=True)

        return {"remote_path": remote_out, "local_path": local_out, "selected": bool(select_after)}

    async def download_remote_file(self, remote_path: str) -> str:
        from carveracontroller.ui.file_browser.sources import machine_path_display

        norm_remote = machine_path_display(remote_path)

        def _prepare() -> str:
            self._require_connected()
            self._require_no_transfer()
            remote_post_path = norm_remote.replace("/sd/", "").lstrip("/")
            local_path = os.path.join(self._root.temp_dir, remote_post_path)
            self._root.downloading_file = norm_remote
            self._root.downloading_size = self._lookup_remote_size(norm_remote)
            self._root.downloading_config = False
            return local_path

        local_path = self._on_ui(_prepare)
        await asyncio.to_thread(self._root.doDownload, norm_remote, local_path, True, False)
        if not os.path.isfile(local_path):
            raise SessionNotFoundError("Failed to download remote file")
        return local_path

    def preview_local_file(self, rel_path: str) -> dict[str, Any]:
        from carveracontroller.ui.file_browser.sources import is_job_file

        target_path = self.resolve_jailed_local_file(rel_path)
        if not is_job_file(os.path.basename(target_path)):
            raise SessionBadRequestError("Selected file is not a supported G-code job file")

        def _open() -> None:
            from kivy.app import App

            app = App.get_running_app()
            if app is not None:
                app.selected_local_filename = target_path
                app.selected_remote_filename = ""
            threading.Thread(target=self._root.load_gcode_file, args=(target_path,), daemon=True).start()

        self._on_ui(_open)
        return {"local_path": target_path, "name": os.path.basename(target_path)}

    async def upload_jailed_local_file(
        self, rel_path: str, target_remote_dir: str, *, select_after: bool = False
    ) -> dict[str, Any]:
        target_path = self.resolve_jailed_local_file(rel_path)
        return await self.upload_file_to_remote(
            target_path,
            os.path.basename(target_path),
            target_remote_dir,
            select_after=select_after,
        )

    def cancel_transfer(self) -> None:
        self._on_ui(lambda: self._root.cancelProcessingFile())

    # ------------------------------------------------------------------
    # Config & Run & Job Control
    # ------------------------------------------------------------------
    def update_coord_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            from carveracontroller.ui.config_run.CoordPopup import save_zprobe_settings

            cfg = self._root.coord_config
            if "origin" in patch and isinstance(patch["origin"], dict):
                o = patch["origin"]
                if "anchor" in o:
                    cfg["origin"]["anchor"] = int(o["anchor"])
                if "x_offset" in o:
                    cfg["origin"]["x_offset"] = float(o["x_offset"])
                if "y_offset" in o:
                    cfg["origin"]["y_offset"] = float(o["y_offset"])

            if "margin" in patch and isinstance(patch["margin"], dict) and "active" in patch["margin"]:
                cfg["margin"]["active"] = bool(patch["margin"]["active"])

            if "zprobe" in patch and isinstance(patch["zprobe"], dict):
                z = patch["zprobe"]
                if "active" in z:
                    cfg["zprobe"]["active"] = bool(z["active"])
                if "origin" in z:
                    cfg["zprobe"]["origin"] = 1 if int(z["origin"]) == 1 else 2
                if "x_offset" in z:
                    cfg["zprobe"]["x_offset"] = float(z["x_offset"])
                if "y_offset" in z:
                    cfg["zprobe"]["y_offset"] = float(z["y_offset"])
                save_zprobe_settings(
                    cfg["zprobe"]["origin"],
                    cfg["zprobe"]["x_offset"],
                    cfg["zprobe"]["y_offset"],
                )

            if "leveling" in patch and isinstance(patch["leveling"], dict):
                lv = patch["leveling"]
                for int_key in ("x_points", "y_points", "height"):
                    if int_key in lv:
                        cfg["leveling"][int_key] = int(lv[int_key])
                for flt_key in ("xn_offset", "xp_offset", "yn_offset", "yp_offset"):
                    if flt_key in lv:
                        cfg["leveling"][flt_key] = float(lv[flt_key])
                if "active" in lv:
                    cfg["leveling"]["active"] = bool(lv["active"])
                    if cfg["leveling"]["active"]:
                        cfg["zprobe"]["active"] = True

            self._root.update_coord_config()
            if getattr(self._root, "coord_popup", None) is not None:
                self._root.coord_popup.load_config()
            return copy.deepcopy(cfg)

        return self._on_ui(_run)

    def set_work_origin(self) -> None:
        def _run() -> None:
            self._require_idle()
            self._root.set_work_origin()

        self._on_ui(_run)

    def set_background_image(self, name: str) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            popup = getattr(self._root, "coord_popup", None)
            if popup is not None:
                popup.update_background_image(name or "None")
                spinner = popup.ids.get("background_image_spinner") if hasattr(popup, "ids") else None
                if spinner is not None and (name or "None") in spinner.values:
                    spinner.text = name or "None"
            return {"background_image": name or "None"}

        return self._on_ui(_run)

    def resolve_background_image_file(self, name: str) -> str:
        from carveracontroller.ui.config_run.CoordPopup import _BUILTIN_BACKGROUND_DIR

        clean_name = sanitize_upload_filename(name)
        if not clean_name.endswith(".png"):
            clean_name += ".png"

        popup = getattr(self._root, "coord_popup", None)
        custom_dir = getattr(popup, "user_play_file_image_dir", "") if popup is not None else ""
        if custom_dir and os.path.isdir(custom_dir):
            custom_candidate = os.path.realpath(os.path.join(custom_dir, clean_name))
            if os.path.commonpath([os.path.realpath(custom_dir), custom_candidate]) == os.path.realpath(custom_dir):
                if os.path.isfile(custom_candidate):
                    return custom_candidate

        builtin_candidate = os.path.realpath(os.path.join(_BUILTIN_BACKGROUND_DIR, clean_name))
        if os.path.commonpath([os.path.realpath(_BUILTIN_BACKGROUND_DIR), builtin_candidate]) == os.path.realpath(
            _BUILTIN_BACKGROUND_DIR
        ):
            if os.path.isfile(builtin_candidate):
                return builtin_candidate

        raise SessionNotFoundError("Background image not found")

    def run_job(self, start_line: int | None = None, *, confirmed_resume: bool = False) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            app, ctrl = self._require_idle()
            file_name = app.selected_remote_filename
            if not file_name:
                raise SessionBadRequestError("No remote file selected to run")

            # Use desktop coord_popup startline if caller omitted explicit line
            effective_line = start_line
            if effective_line is None and getattr(self._root, "coord_popup", None) is not None:
                cp = self._root.coord_popup
                if cp.cbx_startline.active and (cp.txt_startline.text or "").strip().isdigit():
                    effective_line = int(cp.txt_startline.text.strip())

            if effective_line and effective_line > 0 and not confirmed_resume:
                if not self._root._resume_gcode_lines_available():
                    raise SessionBadRequestError("G-code lines are not loaded; cannot resume at line")
                commands = ctrl.playStartLineCommand(
                    file_name,
                    effective_line,
                    preview=True,
                    lines=self._root.lines,
                    has_ocodes=self._root.file_has_ocodes,
                )
                warnings = self._root._resume_playback_warning_text(ctrl.resume_playback_warnings(commands))
                return {
                    "started": False,
                    "needs_confirmation": True,
                    "start_line": int(effective_line),
                    "warnings": warnings,
                    "commands": commands,
                }

            self._root.gcode_playing = False
            if self._root.gcode_viewer is not None:
                self._root.gcode_viewer.dynamic_display = False
            ctrl.liftToClearance(buffer=True)
            self._root.apply(True)
            from carveracontroller.CNC import CNC

            CNC.vars["playedseconds"] = 0
            if effective_line and effective_line > 0:
                self._root.execute_play_with_start_line(file_name, int(effective_line))
            else:
                ctrl.playCommand(file_name, has_ocodes=self._root.file_has_ocodes)
            return {"started": True, "needs_confirmation": False}

        return self._on_ui(_run)

    def pause_resume_job(self) -> None:
        def _run() -> None:
            app, ctrl = self._require_connected()
            if app.state == "Pause":
                ctrl.resumeCommand()
            elif app.state == "Run":
                ctrl.suspendCommand()
            else:
                ctrl.pause()

        self._on_ui(_run)

    def stop_job(self) -> None:
        self._on_ui(lambda: self._root.controller.abortCommand() if self._root.controller else None)

    # ------------------------------------------------------------------
    # G-Code Lines & 3D Geometry
    # ------------------------------------------------------------------
    def get_gcode_lines(self, offset: int = 0, limit: int = 200, search: str = "") -> dict[str, Any]:
        all_lines = list(getattr(self._root, "lines", []) or [])
        needle = (search or "").strip().lower()
        total_raw = len(all_lines)

        if needle:
            matched: list[dict[str, Any]] = []
            for idx, text in enumerate(all_lines, start=1):
                if needle in text.lower():
                    matched.append({"line": idx, "text": text.rstrip("\r\n")})
            total = len(matched)
            sliced = matched[offset : offset + limit]
        else:
            total = total_raw
            start = max(0, offset)
            end = min(total_raw, start + max(1, min(limit, 2000)))
            sliced = [{"line": idx + 1, "text": all_lines[idx].rstrip("\r\n")} for idx in range(start, end)]

        return {
            "total": total,
            "total_lines": total_raw,
            "offset": max(0, offset),
            "gcode_version": self._gcode_version,
            "lines": sliced,
        }

    def get_gcode_geometry_binary(self) -> bytes:
        def _pack() -> bytes:
            viewer = getattr(self._root, "gcode_viewer", None)
            if viewer is None:
                return pack_gcode_geometry_binary(
                    positions=[],
                    vertex_types=[],
                    raw_linenumbers=[],
                    raw_tools=[],
                    is_4_axis=False,
                    used_tools=[],
                    total_time=0.0,
                    gcode_version=self._gcode_version,
                )
            mm = getattr(viewer, "meshmanager", None)
            min_pt = getattr(mm, "min_pt", None) if mm is not None else None
            max_pt = getattr(mm, "max_pt", None) if mm is not None else None
            # Guard sentinel min/max when empty
            if min_pt and max_pt and min_pt[0] > max_pt[0]:
                min_pt = max_pt = None
            return pack_gcode_geometry_binary(
                positions=list(getattr(viewer, "positions", []) or []),
                vertex_types=list(getattr(viewer, "vertex_types", []) or []),
                raw_linenumbers=list(getattr(viewer, "raw_linenumbers", []) or []),
                raw_tools=list(getattr(viewer, "raw_tools", []) or []),
                is_4_axis=bool(getattr(viewer, "is_4_axis", None) or getattr(mm, "is_4_axis", False)),
                used_tools=[int(t) for t in (getattr(self._root, "used_tools", []) or [])],
                total_time=float(getattr(viewer, "total_time", 0.0) or 0.0),
                gcode_version=self._gcode_version,
                min_pt=min_pt,
                max_pt=max_pt,
            )

        return self._on_ui(_pack)

    def set_resume_at_line(self, line_number: int | None) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            cp = getattr(self._root, "coord_popup", None)
            if cp is None:
                return {"active": False, "line": None}
            if line_number is None or int(line_number) <= 0:
                cp.cbx_startline.active = False
                cp.txt_startline.text = ""
                return {"active": False, "line": None}
            val = int(line_number)
            cp.cbx_startline.active = True
            cp.txt_startline.text = str(val)
            return {"active": True, "line": val}

        return self._on_ui(_run)

    # ------------------------------------------------------------------
    # WCS Settings
    # ------------------------------------------------------------------
    def _format_wcs_payload(self, wcs_data: dict[str, list[float]]) -> dict[str, Any]:
        from kivy.config import Config

        from carveracontroller.CNC import CNC

        wcs_names = list(getattr(self._root, "wcs_names", CNC.wcs_names))
        active_idx = int(CNC.vars.get("active_coord_system", 0) or 0)
        active_wcs = wcs_names[active_idx] if 0 <= active_idx < len(wcs_names) else "G54"
        descriptions = {
            w: Config.get("carvera", f"{w.lower()}_description", fallback=w)
            for w in ("G54", "G55", "G56", "G57", "G58", "G59")
        }
        rows: list[dict[str, Any]] = []
        for w in wcs_names:
            vals = wcs_data.get(w, [0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
            rows.append(
                {
                    "wcs": w,
                    "description": descriptions.get(w, w),
                    "x": float(vals[0]),
                    "y": float(vals[1]),
                    "z": float(vals[2]),
                    "a": float(vals[3]),
                    "rotation": float(vals[5]) if len(vals) > 5 else 0.0,
                }
            )
        return {
            "active_wcs": active_wcs,
            "can_rotate_wcs": bool(CNC.can_rotate_wcs),
            "is_community_firmware": bool(self._root.controller.is_community_firmware),
            "rows": rows,
        }

    async def get_wcs(self) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, list[float]]] = loop.create_future()

        def _query() -> None:
            _app, ctrl = self._require_connected()
            ctrl.wcs_web_callback = self.on_wcs_data
            with self._wcs_lock:
                self._wcs_waiter = (loop, fut)
            ctrl.viewWCS()

        self._on_ui(_query)
        try:
            data = await asyncio.wait_for(fut, timeout=3.0)
        except asyncio.TimeoutError:
            with self._wcs_lock:
                self._wcs_waiter = None
                data = dict(self._wcs_cache)
        return self._format_wcs_payload(data)

    def update_wcs(self, changes: dict[str, Any]) -> None:
        def _run() -> None:
            from carveracontroller.CNC import CNC
            from carveracontroller.config_store import config_write_many

            _app, ctrl = self._require_idle()
            wcs_names = list(getattr(self._root, "wcs_names", CNC.wcs_names))

            desc_updates: dict[str, str] = {}
            for wcs, desc in (changes.get("descriptions") or {}).items():
                if wcs in ("G54", "G55", "G56", "G57", "G58", "G59"):
                    desc_updates[f"{wcs.lower()}_description"] = str(desc)
            if desc_updates:
                config_write_many({"carvera": desc_updates})

            for row in changes.get("offsets") or []:
                wcs = str(row.get("wcs") or "")
                if wcs not in wcs_names:
                    continue
                coord_index = wcs_names.index(wcs) + 1
                cmd = f"G10L2P{coord_index}"
                has_param = False
                for axis, field in (("X", "x"), ("Y", "y"), ("Z", "z"), ("A", "a")):
                    if field in row and row[field] is not None:
                        cmd += f"{axis}{float(row[field]):.3f}"
                        has_param = True
                if "rotation" in row and row["rotation"] is not None:
                    cmd += f"R{float(row['rotation']):.3f}"
                    has_param = True
                if has_param:
                    ctrl.executeCommand(cmd)

            ctrl.viewWCS()

        self._on_ui(_run)

    def activate_wcs(self, wcs_name: str) -> None:
        def _run() -> None:
            _app, _ctrl = self._require_idle()
            self._root.wcs_settings_popup.activate_wcs(wcs_name)

        self._on_ui(_run)

    def clear_wcs(self, scope: str, wcs_name: str = "") -> None:
        def _run() -> None:
            from carveracontroller.CNC import CNC

            _app, ctrl = self._require_idle()
            wcs_names = list(getattr(self._root, "wcs_names", CNC.wcs_names))
            if scope == "all":
                for idx, _wcs in enumerate(wcs_names, start=1):
                    ctrl.executeCommand(f"G10L2P{idx}X0Y0Z0A0R0")
            elif scope == "offsets":
                if wcs_name not in wcs_names:
                    raise SessionBadRequestError(f"Invalid WCS: {wcs_name}")
                idx = wcs_names.index(wcs_name) + 1
                ctrl.executeCommand(f"G10L2P{idx}X0Y0Z0A0")
            elif scope == "rotation":
                if wcs_name not in wcs_names:
                    raise SessionBadRequestError(f"Invalid WCS: {wcs_name}")
                idx = wcs_names.index(wcs_name) + 1
                ctrl.executeCommand(f"G10L2P{idx}R0")
            else:
                raise SessionBadRequestError(f"Unknown WCS clear scope: {scope}")
            ctrl.viewWCS()

        self._on_ui(_run)
