"""Asyncio Web Mode service: REST API, static/asset serving, PIN/QR auth, and WebSocket hub.

Manages the embedded HTTP + RFC 6455 WebSocket server on a dedicated background
thread and event loop, forwarding commands cleanly to WebSessionAdapter and
running the continuous-jog dead-man watchdog plus 8 Hz state broadcaster.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets
import socket
import threading
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from carveracontroller.addons.web.http_ws import (
    HttpHandler,
    HttpRequest,
    HttpResponse,
    HttpWsServer,
    WebSocketClient,
    json_response,
    redirect_response,
    static_file_response,
)
from carveracontroller.addons.web.session import (
    SessionBadRequestError,
    SessionError,
    WebSessionAdapter,
    sanitize_upload_filename,
)

logger = logging.getLogger(__name__)

_WEB_ADDON_DIR = os.path.dirname(os.path.abspath(__file__))
_STATIC_DIR = os.path.join(_WEB_ADDON_DIR, "static")
_PACKAGE_DIR = os.path.abspath(os.path.join(_WEB_ADDON_DIR, "..", ".."))
_DATA_DIR = os.path.join(_PACKAGE_DIR, "data")
_PROBING_DIR = os.path.join(_PACKAGE_DIR, "addons", "probing", "data")

_SESSION_COOKIE = "carvera_web_session"
_SESSION_TTL_SECONDS = 7 * 24 * 3600


@dataclass(frozen=True)
class WebConfig:
    """Configuration for the embedded Web Mode HTTP/WebSocket server."""

    enabled: bool = False
    host: str = "0.0.0.0"
    port: int = 8080
    pin: str = ""
    local_files_enabled: bool = False
    local_files_root: str = ""

    @property
    def pin_required(self) -> bool:
        return bool((self.pin or "").strip())


def _is_usable_lan_ip(ip_str: str) -> bool:
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if ip_obj.version != 4:
        return False
    return not (ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_unspecified)


def get_lan_urls(host: str, port: int, qr_token: str = "") -> list[dict[str, str]]:
    """Return reachable HTTP URLs (and optional QR auto-login URLs) for this host."""
    bind_host = (host or "").strip()
    candidates: list[str] = []

    if bind_host and bind_host not in ("0.0.0.0", "::", "*"):
        candidates.append(bind_host)
    else:
        # Probe default outbound interface IPs without sending network traffic
        for target in ("10.255.255.255", "8.8.8.8"):
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.connect((target, 1))
                ip_addr = sock.getsockname()[0]
                if _is_usable_lan_ip(ip_addr) and ip_addr not in candidates:
                    candidates.append(ip_addr)
            except OSError:
                pass
            finally:
                sock.close()

        # Also inspect local hostname address records
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ip_addr = str(info[4][0])
                if _is_usable_lan_ip(ip_addr) and ip_addr not in candidates:
                    candidates.append(ip_addr)
        except OSError:
            pass

        if not candidates:
            candidates.append("127.0.0.1")

    token_suffix = f"/?token={quote(qr_token, safe='')}" if qr_token else ""
    results: list[dict[str, str]] = []
    for ip_addr in candidates:
        base_url = f"http://{ip_addr}:{int(port)}"
        qr_url = f"{base_url}{token_suffix}" if token_suffix else base_url
        results.append({"ip": ip_addr, "url": base_url, "qr_url": qr_url})
    return results


class WebService:
    """Lifecycle, HTTP/WS router, auth manager, and real-time hub for Web Mode."""

    def __init__(
        self,
        session: WebSessionAdapter,
        config: WebConfig,
        on_status_change: Callable[[], None] | None = None,
    ) -> None:
        self._session = session
        self._config = config
        self._on_status_change = on_status_change

        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: HttpWsServer | None = None
        self._bg_tasks: list[asyncio.Task[None]] = []
        self._last_error: str = ""
        self._running = False
        self._bound_port: int = int(config.port or 8080)

        # Ephemeral per-process signing key and QR auto-login token
        self._auth_secret = secrets.token_bytes(32)
        self._qr_token = secrets.token_urlsafe(18)

        self._state_seq = 0
        self._last_sent_state: dict[str, Any] | None = None
        self._last_gcode_version = -1

        self._session.configure_local_files(config.local_files_enabled, config.local_files_root)
        self._session.set_event_sink(self._on_session_event)

    @property
    def session(self) -> WebSessionAdapter:
        return self._session

    @property
    def config(self) -> WebConfig:
        return self._config

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def bound_port(self) -> int:
        with self._lock:
            return self._bound_port

    @property
    def last_error(self) -> str:
        with self._lock:
            return self._last_error

    @property
    def client_count(self) -> int:
        server = self._server
        return len(server.ws_clients) if server is not None else 0

    @property
    def has_diagnose_subscribers(self) -> bool:
        server = self._server
        if server is None:
            return False
        return any(c.diagnose_subscribed for c in server.ws_clients)

    @property
    def urls(self) -> list[dict[str, str]]:
        token = self._qr_token if self._config.pin_required else ""
        return get_lan_urls(self._config.host, self.bound_port, qr_token=token)

    @property
    def primary_url(self) -> str:
        urls = self.urls
        return urls[0]["url"] if urls else f"http://127.0.0.1:{self.bound_port}"

    @property
    def primary_qr_url(self) -> str:
        urls = self.urls
        return urls[0]["qr_url"] if urls else self.primary_url

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self) -> int:
        """Start the background server thread and wait until socket binding completes."""
        with self._lock:
            if self._running:
                return self._bound_port
            self._last_error = ""

        self._session.configure_local_files(self._config.local_files_enabled, self._config.local_files_root)
        self._session.set_event_sink(self._on_session_event)

        ready_fut: Future[int] = Future()

        def _thread_main() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            try:
                bound_port = loop.run_until_complete(self._async_start())
                with self._lock:
                    self._bound_port = bound_port
                    self._running = True
                    self._last_error = ""
                if not ready_fut.done():
                    ready_fut.set_result(bound_port)
                self._notify_status_change()
                loop.run_forever()
            except Exception as exc:
                logger.exception("Failed to start Web Mode server on %s:%s", self._config.host, self._config.port)
                with self._lock:
                    self._last_error = str(exc)
                    self._running = False
                if not ready_fut.done():
                    ready_fut.set_exception(exc)
                self._notify_status_change()
            finally:
                try:
                    loop.run_until_complete(self._async_stop())
                except Exception:
                    pass
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.close()
                with self._lock:
                    self._loop = None
                    self._server = None
                    self._running = False
                self._notify_status_change()

        thread = threading.Thread(target=_thread_main, name="CarveraWebServer", daemon=True)
        self._thread = thread
        thread.start()
        return ready_fut.result(timeout=5.0)

    def stop(self) -> None:
        """Gracefully stop the background server, watchdog, and all client connections."""
        try:
            self._session.stop_continuous_jog(force=True)
        except Exception:
            logger.exception("Error stopping continuous jog during WebService shutdown")

        with self._lock:
            loop = self._loop
            thread = self._thread

        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(loop.stop)
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=3.0)

        with self._lock:
            self._thread = None
            self._running = False
        self._notify_status_change()

    def reconfigure(self, new_config: WebConfig) -> None:
        """Apply updated WebConfig, restarting the socket only if bind settings changed."""
        old_cfg = self._config
        old_pin = (old_cfg.pin or "").strip()
        new_pin = (new_config.pin or "").strip()
        self._config = new_config
        self._session.configure_local_files(new_config.local_files_enabled, new_config.local_files_root)

        if old_pin != new_pin:
            # Rotate QR token when PIN changes so previously scanned QR links expire
            self._qr_token = secrets.token_urlsafe(18)

        bind_changed = (old_cfg.host, old_cfg.port) != (new_config.host, new_config.port)

        if not new_config.enabled:
            if self.is_running:
                self.stop()
            else:
                self._last_error = ""
                self._notify_status_change()
            return

        if self.is_running:
            if bind_changed:
                self.stop()
                self.start()
            else:
                self._notify_status_change()
        else:
            self.start()

    def _notify_status_change(self) -> None:
        if self._on_status_change is not None:
            try:
                self._on_status_change()
            except Exception:
                pass

    async def _async_start(self) -> int:
        server = HttpWsServer(
            self._config.host,
            int(self._config.port),
            on_ws_connect=self._on_ws_connect,
            on_ws_message=self._on_ws_message,
            on_ws_disconnect=self._on_ws_disconnect,
            ws_auth_check=self._ws_auth_check,
            http_middleware=self._http_middleware,
        )
        self._register_routes(server)
        bound = await server.start()
        self._server = server

        self._bg_tasks = [
            asyncio.create_task(self._state_broadcast_loop()),
            asyncio.create_task(self._jog_watchdog_loop()),
        ]
        return bound

    async def _async_stop(self) -> None:
        for task in self._bg_tasks:
            task.cancel()
        if self._bg_tasks:
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)
        self._bg_tasks.clear()

        if self._server is not None:
            await self._server.stop()
            self._server = None

    # ------------------------------------------------------------------
    # Authentication (open LAN when pin == "", HMAC cookie + QR token otherwise)
    # ------------------------------------------------------------------
    def _pin_digest(self) -> str:
        return hashlib.sha256((self._config.pin or "").strip().encode("utf-8")).hexdigest()[:16]

    def _issue_session_token(self) -> str:
        issued = str(int(time.time()))
        nonce = secrets.token_hex(8)
        payload = f"{issued}:{nonce}:{self._pin_digest()}"
        sig = hmac.new(self._auth_secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{issued}:{nonce}:{sig}"

    def _verify_session_token(self, token: str) -> bool:
        if not token:
            return False
        parts = token.split(":")
        if len(parts) != 3:
            return False
        issued_s, nonce, sig = parts
        try:
            issued = int(issued_s)
        except ValueError:
            return False
        if time.time() - issued > _SESSION_TTL_SECONDS:
            return False
        payload = f"{issued_s}:{nonce}:{self._pin_digest()}"
        expected_sig = hmac.new(self._auth_secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, expected_sig)

    def _cookie_header(self, token: str, *, max_age: int = _SESSION_TTL_SECONDS) -> tuple[str, str]:
        return ("Set-Cookie", f"{_SESSION_COOKIE}={token}; HttpOnly; SameSite=Lax; Path=/; Max-Age={max_age}")

    def _is_authenticated(self, req: HttpRequest) -> bool:
        if not self._config.pin_required:
            return True

        cookie_tok = req.cookies.get(_SESSION_COOKIE, "")
        if self._verify_session_token(cookie_tok):
            return True

        header_pin = req.headers.get("x-carvera-pin", "")
        if header_pin and hmac.compare_digest(header_pin.encode("utf-8"), self._config.pin.strip().encode("utf-8")):
            return True

        q_tok = req.query_param("token", "")
        return bool(q_tok and hmac.compare_digest(q_tok, self._qr_token))

    def _is_public_path(self, path: str) -> bool:
        if path in ("/", "/api/auth/status", "/api/auth/login", "/api/auth/logout"):
            return True
        return path.startswith("/static/") or path.startswith("/assets/")

    async def _http_middleware(self, req: HttpRequest, call_next: HttpHandler) -> HttpResponse:
        if self._config.pin_required and not self._is_public_path(req.path) and not self._is_authenticated(req):
            return json_response({"error": "Authentication required", "pin_required": True}, status=401)
        try:
            res = call_next(req)
            if isinstance(res, Awaitable):
                return await res
            return res
        except SessionError as exc:
            return json_response({"error": str(exc)}, status=exc.status_code)
        except (ValueError, KeyError, json.JSONDecodeError) as exc:
            return json_response({"error": str(exc)}, status=400)
        except Exception as exc:
            logger.exception("Error in HTTP route %s %s", req.method, req.path)
            return json_response({"error": str(exc)}, status=500)

    def _ws_auth_check(self, req: HttpRequest) -> HttpResponse | None:
        if req.path != "/ws":
            return json_response({"error": "WebSocket endpoint is /ws"}, status=404)
        if not self._is_authenticated(req):
            return json_response({"error": "Unauthorized"}, status=401)
        return None

    # ------------------------------------------------------------------
    # HTTP Routes
    # ------------------------------------------------------------------
    def _register_routes(self, server: HttpWsServer) -> None:
        # Static UI & machine/probing/background assets
        server.add_route("GET", "/", self._handle_index)
        server.add_prefix_route("GET", "/static/", self._handle_static)
        server.add_prefix_route("GET", "/assets/data/", self._handle_asset_data)
        server.add_prefix_route("GET", "/assets/probing/", self._handle_asset_probing)
        server.add_route("GET", "/assets/backgrounds/{name}", self._handle_background_image)

        # Auth
        server.add_route("GET", "/api/auth/status", self._handle_auth_status)
        server.add_route("POST", "/api/auth/login", self._handle_auth_login)
        server.add_route("POST", "/api/auth/logout", self._handle_auth_logout)

        # State & diagnostics
        server.add_route("GET", "/api/state", self._handle_get_state)
        server.add_route("GET", "/api/diagnose", self._handle_get_diagnose)

        # Connection management
        server.add_route("GET", "/api/connection/usb-ports", self._handle_list_usb_ports)
        server.add_route("GET", "/api/connection/wifi-scan", self._handle_scan_wifi)
        server.add_route("POST", "/api/connection/usb", self._handle_connect_usb)
        server.add_route("POST", "/api/connection/wifi", self._handle_connect_wifi)
        server.add_route("POST", "/api/connection/reconnect", self._handle_reconnect)
        server.add_route("POST", "/api/connection/disconnect", self._handle_disconnect)

        # Jog controls
        server.add_route("POST", "/api/jog/step", self._handle_jog_step)
        server.add_route("POST", "/api/jog/continuous/start", self._handle_jog_cont_start)
        server.add_route("POST", "/api/jog/continuous/heartbeat", self._handle_jog_cont_heartbeat)
        server.add_route("POST", "/api/jog/continuous/stop", self._handle_jog_cont_stop)
        server.add_route("POST", "/api/jog/mode", self._handle_jog_mode)
        server.add_route("POST", "/api/jog/speed", self._handle_jog_speed)
        server.add_route("POST", "/api/jog/steps", self._handle_jog_steps)

        # Machine controls & peripherals
        server.add_route("POST", "/api/machine/estop", self._handle_estop)
        server.add_route("POST", "/api/machine/abort", self._handle_abort)
        server.add_route("POST", "/api/machine/feed-hold", self._handle_feed_hold)
        server.add_route("POST", "/api/machine/unlock", self._handle_unlock)
        server.add_route("POST", "/api/machine/reset", self._handle_reset)
        server.add_route("POST", "/api/machine/home", self._handle_home)
        server.add_route("POST", "/api/machine/goto", self._handle_goto)
        server.add_route("POST", "/api/machine/goto-axis", self._handle_goto_axis)
        server.add_route("POST", "/api/machine/wcs-action", self._handle_wcs_action)
        server.add_route("POST", "/api/machine/control", self._handle_control_action)
        server.add_route("POST", "/api/machine/macro", self._handle_run_macro)
        server.add_route("POST", "/api/machine/override", self._handle_override)
        server.add_route("POST", "/api/machine/peripheral", self._handle_peripheral)
        server.add_route("POST", "/api/machine/tool", self._handle_tool)
        server.add_route("POST", "/api/machine/prompt", self._handle_prompt)

        # MDI
        server.add_route("GET", "/api/mdi", self._handle_get_mdi)
        server.add_route("POST", "/api/mdi", self._handle_send_mdi)
        server.add_route("POST", "/api/mdi/clear", self._handle_clear_mdi)

        # Remote SD & Jailed Workstation Local Files
        server.add_route("GET", "/api/files/remote", self._handle_remote_ls)
        server.add_route("POST", "/api/files/remote/select", self._handle_remote_select)
        server.add_route("POST", "/api/files/remote/delete", self._handle_remote_delete)
        server.add_route("POST", "/api/files/remote/rename", self._handle_remote_rename)
        server.add_route("POST", "/api/files/remote/mkdir", self._handle_remote_mkdir)
        server.add_route("POST", "/api/files/remote/upload", self._handle_remote_upload)
        server.add_route("GET", "/api/files/remote/download", self._handle_remote_download)
        server.add_route("POST", "/api/files/transfer/cancel", self._handle_cancel_transfer)

        server.add_route("GET", "/api/files/local", self._handle_local_ls)
        server.add_route("POST", "/api/files/local/preview", self._handle_local_preview)
        server.add_route("POST", "/api/files/local/upload", self._handle_local_upload)

        # Job & G-code Viewer
        server.add_route("POST", "/api/job/config", self._handle_job_config)
        server.add_route("POST", "/api/job/set-origin", self._handle_set_origin)
        server.add_route("POST", "/api/job/background", self._handle_set_background)
        server.add_route("POST", "/api/job/run", self._handle_job_run)
        server.add_route("POST", "/api/job/pause-resume", self._handle_job_pause_resume)
        server.add_route("POST", "/api/job/stop", self._handle_job_stop)
        server.add_route("POST", "/api/job/resume-line", self._handle_set_resume_line)

        server.add_route("GET", "/api/gcode/lines", self._handle_gcode_lines)
        server.add_route("GET", "/api/gcode/geometry", self._handle_gcode_geometry)

        # WCS & 3D Probing
        server.add_route("GET", "/api/wcs", self._handle_get_wcs)
        server.add_route("POST", "/api/wcs", self._handle_update_wcs)
        server.add_route("POST", "/api/wcs/activate", self._handle_activate_wcs)
        server.add_route("POST", "/api/wcs/clear", self._handle_clear_wcs)

        server.add_route("GET", "/api/probing/catalog", self._handle_probing_catalog)
        server.add_route("POST", "/api/probing/config", self._handle_probing_config)
        server.add_route("POST", "/api/probing/preview", self._handle_probing_preview)
        server.add_route("POST", "/api/probing/execute", self._handle_probing_execute)

    # ------------------------------------------------------------------
    # Static / Asset Handlers
    # ------------------------------------------------------------------
    async def _handle_index(self, req: HttpRequest) -> HttpResponse:
        q_tok = req.query_param("token", "")
        if self._config.pin_required and q_tok and hmac.compare_digest(q_tok, self._qr_token):
            session_tok = self._issue_session_token()
            # Redirect to strip the auto-login token from the browser URL bar
            return redirect_response("/", extra_headers=[self._cookie_header(session_tok)])
        return static_file_response(_STATIC_DIR, "index.html", cache_control="no-cache")

    async def _handle_static(self, req: HttpRequest) -> HttpResponse:
        rel = req.path[len("/static/") :]
        return static_file_response(_STATIC_DIR, rel, cache_control="no-cache")

    async def _handle_asset_data(self, req: HttpRequest) -> HttpResponse:
        rel = req.path[len("/assets/data/") :]
        return static_file_response(_DATA_DIR, rel, cache_control="max-age=3600")

    async def _handle_asset_probing(self, req: HttpRequest) -> HttpResponse:
        rel = req.path[len("/assets/probing/") :]
        return static_file_response(_PROBING_DIR, rel, cache_control="max-age=3600")

    async def _handle_background_image(self, req: HttpRequest) -> HttpResponse:
        name = getattr(req, "path_params", {}).get("name", "")
        file_path = await asyncio.to_thread(self._session.resolve_background_image_file, name)
        return HttpResponse(
            status=200,
            file_path=file_path,
            headers={"Cache-Control": "max-age=300"},
            content_type="image/png",
        )

    # ------------------------------------------------------------------
    # Auth Handlers
    # ------------------------------------------------------------------
    async def _handle_auth_status(self, req: HttpRequest) -> HttpResponse:
        return json_response(
            {
                "pin_required": self._config.pin_required,
                "authenticated": self._is_authenticated(req),
            }
        )

    async def _handle_auth_login(self, req: HttpRequest) -> HttpResponse:
        if not self._config.pin_required:
            return json_response({"authenticated": True, "pin_required": False})
        data = req.json()
        pin_in = str(data.get("pin") or "").strip()
        if not hmac.compare_digest(pin_in.encode("utf-8"), self._config.pin.strip().encode("utf-8")):
            return json_response({"error": "Invalid PIN"}, status=401)
        tok = self._issue_session_token()
        resp = json_response({"authenticated": True, "pin_required": True})
        resp.extra_headers.append(self._cookie_header(tok))
        return resp

    async def _handle_auth_logout(self, _req: HttpRequest) -> HttpResponse:
        resp = json_response({"authenticated": False, "pin_required": self._config.pin_required})
        resp.extra_headers.append(self._cookie_header("", max_age=0))
        return resp

    # ------------------------------------------------------------------
    # Machine State, Connection & Control Handlers
    # ------------------------------------------------------------------
    async def _handle_get_state(self, _req: HttpRequest) -> HttpResponse:
        snapshot = await asyncio.to_thread(self._session.get_state_snapshot)
        return json_response(snapshot)

    async def _handle_get_diagnose(self, _req: HttpRequest) -> HttpResponse:
        diag = await asyncio.to_thread(self._session.get_diagnose_snapshot)
        return json_response(diag)

    async def _handle_list_usb_ports(self, _req: HttpRequest) -> HttpResponse:
        ports = await asyncio.to_thread(self._session.list_usb_ports)
        return json_response({"ports": ports})

    async def _handle_scan_wifi(self, _req: HttpRequest) -> HttpResponse:
        machines = await self._session.scan_wifi_machines()
        return json_response({"machines": machines})

    async def _handle_connect_usb(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        await asyncio.to_thread(self._session.connect_usb, str(data.get("device") or ""))
        return json_response({"ok": True})

    async def _handle_connect_wifi(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        await asyncio.to_thread(self._session.connect_wifi, str(data.get("address") or ""))
        return json_response({"ok": True})

    async def _handle_reconnect(self, _req: HttpRequest) -> HttpResponse:
        started = await asyncio.to_thread(self._session.reconnect)
        return json_response({"started": bool(started)})

    async def _handle_disconnect(self, _req: HttpRequest) -> HttpResponse:
        await asyncio.to_thread(self._session.disconnect)
        return json_response({"ok": True})

    async def _handle_jog_step(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        speed = float(data["speed"]) if data.get("speed") is not None else None
        await asyncio.to_thread(self._session.step_jog, str(data.get("direction") or ""), speed)
        return json_response({"ok": True})

    async def _handle_jog_cont_start(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        client_id = str(data.get("client_id") or "http-client")
        await asyncio.to_thread(self._session.start_continuous_jog, client_id, str(data.get("direction") or ""))
        return json_response({"ok": True})

    async def _handle_jog_cont_heartbeat(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        client_id = str(data.get("client_id") or "http-client")
        ok = self._session.heartbeat_continuous_jog(client_id)
        return json_response({"active": ok})

    async def _handle_jog_cont_stop(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        client_id = data.get("client_id")
        force = bool(data.get("force", True))
        stopped = await asyncio.to_thread(
            self._session.stop_continuous_jog,
            str(client_id) if client_id else None,
            force=force,
        )
        return json_response({"stopped": bool(stopped)})

    async def _handle_jog_mode(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        await asyncio.to_thread(self._session.set_jog_mode, str(data.get("mode") or ""))
        return json_response({"ok": True})

    async def _handle_jog_speed(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        await asyncio.to_thread(self._session.set_jog_speed, int(data["speed"]))
        return json_response({"ok": True})

    async def _handle_jog_steps(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        await asyncio.to_thread(
            self._session.set_jog_steps,
            step_xy=data.get("step_xy"),
            step_z=data.get("step_z"),
            step_a=data.get("step_a"),
        )
        return json_response({"ok": True})

    async def _handle_estop(self, _req: HttpRequest) -> HttpResponse:
        await asyncio.to_thread(self._session.estop)
        return json_response({"ok": True})

    async def _handle_abort(self, _req: HttpRequest) -> HttpResponse:
        await asyncio.to_thread(self._session.abort)
        return json_response({"ok": True})

    async def _handle_feed_hold(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        await asyncio.to_thread(self._session.feed_hold, str(data.get("action") or "toggle"))
        return json_response({"ok": True})

    async def _handle_unlock(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        await asyncio.to_thread(self._session.unlock, bool(data.get("safe_z", False)))
        return json_response({"ok": True})

    async def _handle_reset(self, _req: HttpRequest) -> HttpResponse:
        await asyncio.to_thread(self._session.reset_machine)
        return json_response({"ok": True})

    async def _handle_home(self, _req: HttpRequest) -> HttpResponse:
        await asyncio.to_thread(self._session.home)
        return json_response({"ok": True})

    async def _handle_goto(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        await asyncio.to_thread(self._session.goto_position, str(data.get("position") or ""))
        return json_response({"ok": True})

    async def _handle_goto_axis(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        x = float(data["x"]) if data.get("x") is not None else None
        y = float(data["y"]) if data.get("y") is not None else None
        z = float(data["z"]) if data.get("z") is not None else None
        await asyncio.to_thread(self._session.goto_axis, x=x, y=y, z=z)
        return json_response({"ok": True})

    async def _handle_wcs_action(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        action = str(data.pop("action", ""))
        await asyncio.to_thread(self._session.wcs_action, action, **data)
        return json_response({"ok": True})

    async def _handle_control_action(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        action = str(data.get("action") or "")
        await asyncio.to_thread(self._session.trigger_control, action, data)
        return json_response({"ok": True})

    async def _handle_run_macro(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        await asyncio.to_thread(self._session.run_macro, int(data["id"]))
        return json_response({"ok": True})

    async def _handle_override(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        await asyncio.to_thread(self._session.set_override, str(data.get("kind") or ""), float(data["value"]))
        return json_response({"ok": True})

    async def _handle_peripheral(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        await asyncio.to_thread(
            self._session.set_peripheral,
            str(data.get("name") or ""),
            data.get("value"),
            bool(data.get("confirmed", False)),
        )
        return json_response({"ok": True})

    async def _handle_tool(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        await asyncio.to_thread(self._session.tool_action, str(data.get("action") or ""), data.get("tool"))
        return json_response({"ok": True})

    async def _handle_prompt(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        await asyncio.to_thread(self._session.respond_prompt, str(data.get("action") or ""))
        return json_response({"ok": True})

    # ------------------------------------------------------------------
    # MDI
    # ------------------------------------------------------------------
    async def _handle_get_mdi(self, req: HttpRequest) -> HttpResponse:
        since_s = req.query_param("since_seq", "0")
        since = int(since_s) if since_s.isdigit() else 0
        return json_response({"entries": self._session.get_mdi_history(since_seq=since)})

    async def _handle_send_mdi(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        await asyncio.to_thread(self._session.send_mdi, str(data.get("command") or ""))
        return json_response({"ok": True})

    async def _handle_clear_mdi(self, _req: HttpRequest) -> HttpResponse:
        self._session.clear_mdi_history()
        return json_response({"ok": True})

    # ------------------------------------------------------------------
    # Files
    # ------------------------------------------------------------------
    async def _handle_remote_ls(self, req: HttpRequest) -> HttpResponse:
        path = req.query_param("path", "/sd/gcodes")
        return json_response(await self._session.list_remote_dir(path))

    async def _handle_remote_select(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        return json_response(await self._session.select_remote_file(str(data.get("path") or "")))

    async def _handle_remote_delete(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        return json_response(await self._session.delete_remote_file(str(data.get("path") or "")))

    async def _handle_remote_rename(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        return json_response(
            await self._session.rename_remote_file(str(data.get("path") or ""), str(data.get("new_name") or ""))
        )

    async def _handle_remote_mkdir(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        return json_response(
            await self._session.mkdir_remote(str(data.get("parent_dir") or "/sd/gcodes"), str(data.get("name") or ""))
        )

    async def _handle_remote_upload(self, req: HttpRequest) -> HttpResponse:
        uploaded = req.uploaded_files.get("file")
        if uploaded is None:
            raise SessionBadRequestError("Multipart field 'file' is required")
        target_dir = req.form_fields.get("dir", "/sd/gcodes")
        select_after = req.form_fields.get("select_after", "").lower() in ("1", "true", "yes")
        res = await self._session.upload_file_to_remote(
            uploaded.temp_path,
            uploaded.filename,
            target_dir,
            select_after=select_after,
        )
        return json_response(res)

    async def _handle_remote_download(self, req: HttpRequest) -> HttpResponse:
        remote_path = req.query_param("path", "")
        if not remote_path:
            raise SessionBadRequestError("Missing query parameter 'path'")
        local_path = await self._session.download_remote_file(remote_path)
        safe_name = sanitize_upload_filename(os.path.basename(local_path))
        return HttpResponse(
            status=200,
            file_path=local_path,
            headers={
                "Content-Disposition": f'attachment; filename="{safe_name}"',
                "Cache-Control": "no-store",
            },
            content_type="application/octet-stream",
        )

    async def _handle_cancel_transfer(self, _req: HttpRequest) -> HttpResponse:
        await asyncio.to_thread(self._session.cancel_transfer)
        return json_response({"ok": True})

    async def _handle_local_ls(self, req: HttpRequest) -> HttpResponse:
        rel_path = req.query_param("path", "")
        data = await asyncio.to_thread(self._session.list_local_dir, rel_path)
        return json_response(data)

    async def _handle_local_preview(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        res = await asyncio.to_thread(self._session.preview_local_file, str(data.get("rel_path") or ""))
        return json_response(res)

    async def _handle_local_upload(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        res = await self._session.upload_jailed_local_file(
            str(data.get("rel_path") or ""),
            str(data.get("dir") or "/sd/gcodes"),
            select_after=bool(data.get("select_after", False)),
        )
        return json_response(res)

    # ------------------------------------------------------------------
    # Job & G-code Viewer
    # ------------------------------------------------------------------
    async def _handle_job_config(self, req: HttpRequest) -> HttpResponse:
        patch = req.json()
        cfg = await asyncio.to_thread(self._session.update_coord_config, patch)
        return json_response({"coord_config": cfg})

    async def _handle_set_origin(self, _req: HttpRequest) -> HttpResponse:
        await asyncio.to_thread(self._session.set_work_origin)
        return json_response({"ok": True})

    async def _handle_set_background(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        res = await asyncio.to_thread(self._session.set_background_image, str(data.get("name") or "None"))
        return json_response(res)

    async def _handle_job_run(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        start_line = int(data["start_line"]) if data.get("start_line") is not None else None
        confirmed_resume = bool(data.get("confirmed_resume", False))
        res = await asyncio.to_thread(self._session.run_job, start_line, confirmed_resume=confirmed_resume)
        return json_response(res)

    async def _handle_job_pause_resume(self, _req: HttpRequest) -> HttpResponse:
        await asyncio.to_thread(self._session.pause_resume_job)
        return json_response({"ok": True})

    async def _handle_job_stop(self, _req: HttpRequest) -> HttpResponse:
        await asyncio.to_thread(self._session.stop_job)
        return json_response({"ok": True})

    async def _handle_set_resume_line(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        line_no = int(data["line"]) if data.get("line") is not None else None
        res = await asyncio.to_thread(self._session.set_resume_at_line, line_no)
        return json_response(res)

    async def _handle_gcode_lines(self, req: HttpRequest) -> HttpResponse:
        offset_s = req.query_param("offset", "0")
        limit_s = req.query_param("limit", "200")
        search = req.query_param("search", "")
        offset = max(0, int(offset_s)) if offset_s.isdigit() else 0
        limit = max(1, min(2000, int(limit_s))) if limit_s.isdigit() else 200
        res = await asyncio.to_thread(self._session.get_gcode_lines, offset, limit, search)
        return json_response(res)

    async def _handle_gcode_geometry(self, _req: HttpRequest) -> HttpResponse:
        payload = await asyncio.to_thread(self._session.get_gcode_geometry_binary)
        return HttpResponse(
            status=200,
            body=payload,
            headers={"Cache-Control": "no-store"},
            content_type="application/octet-stream",
        )

    # ------------------------------------------------------------------
    # WCS & 3D Touch Probing
    # ------------------------------------------------------------------
    async def _handle_get_wcs(self, _req: HttpRequest) -> HttpResponse:
        return json_response(await self._session.get_wcs())

    async def _handle_update_wcs(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        await asyncio.to_thread(self._session.update_wcs, data)
        return json_response({"ok": True})

    async def _handle_activate_wcs(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        await asyncio.to_thread(self._session.activate_wcs, str(data.get("wcs") or ""))
        return json_response({"ok": True})

    async def _handle_clear_wcs(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        await asyncio.to_thread(self._session.clear_wcs, str(data.get("scope") or ""), str(data.get("wcs") or ""))
        return json_response({"ok": True})

    async def _handle_probing_catalog(self, _req: HttpRequest) -> HttpResponse:
        cat = await asyncio.to_thread(self._session.get_probing_catalog)
        return json_response(cat)

    async def _handle_probing_config(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        category = str(data.get("category") or "")
        cfg = data.get("config") or {}
        try:
            saved = await asyncio.to_thread(self._session.save_probing_config, category, cfg)
        except KeyError as exc:
            raise SessionBadRequestError(str(exc)) from exc
        return json_response({"category": category, "config": saved})

    async def _handle_probing_preview(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        category = str(data.get("category") or "")
        operation = str(data.get("operation") or "")
        cfg = data.get("config")
        try:
            res = await asyncio.to_thread(self._session.preview_probing, category, operation, cfg)
        except KeyError as exc:
            raise SessionBadRequestError(str(exc)) from exc
        return json_response(res)

    async def _handle_probing_execute(self, req: HttpRequest) -> HttpResponse:
        data = req.json()
        category = str(data.get("category") or "")
        operation = str(data.get("operation") or "")
        cfg = data.get("config")
        try:
            res = await asyncio.to_thread(self._session.execute_probing, category, operation, cfg)
        except KeyError as exc:
            raise SessionBadRequestError(str(exc)) from exc
        return json_response(res)

    # ------------------------------------------------------------------
    # WebSocket Hub & Background Watchdogs
    # ------------------------------------------------------------------
    async def _on_ws_connect(self, client: WebSocketClient) -> None:
        try:
            snapshot = await asyncio.to_thread(self._session.get_state_snapshot)
        except Exception:
            snapshot = {}
        self._last_sent_state = copy.deepcopy(snapshot)
        self._state_seq += 1
        hello = {
            "type": "hello",
            "client_id": client.client_id,
            "state_seq": self._state_seq,
            "state": snapshot,
            "mdi_history": self._session.get_mdi_history(),
        }
        client.send_text(json.dumps(hello, separators=(",", ":")))
        self._notify_status_change()

    async def _on_ws_disconnect(self, client: WebSocketClient) -> None:
        self._session.on_client_disconnected(client.client_id)
        self._notify_status_change()

    async def _on_ws_message(self, client: WebSocketClient, raw_text: str) -> None:
        try:
            msg = json.loads(raw_text)
        except json.JSONDecodeError:
            client.send_text(json.dumps({"type": "error", "message": "Invalid JSON"}))
            return

        mtype = msg.get("type")
        try:
            if mtype == "ping":
                client.send_text(json.dumps({"type": "pong", "ts": msg.get("ts")}))
            elif mtype == "subscribe_diagnose":
                client.diagnose_subscribed = bool(msg.get("enabled", False))
                if client.diagnose_subscribed:
                    diag = await asyncio.to_thread(self._session.get_diagnose_snapshot)
                    client.send_text(json.dumps({"type": "diagnose", "data": diag}), coalesce_key="diagnose")
            elif mtype == "jog_start":
                await asyncio.to_thread(
                    self._session.start_continuous_jog,
                    client.client_id,
                    str(msg.get("direction") or ""),
                )
            elif mtype == "jog_heartbeat":
                self._session.heartbeat_continuous_jog(client.client_id)
            elif mtype == "jog_stop":
                await asyncio.to_thread(
                    self._session.stop_continuous_jog,
                    client.client_id,
                    force=bool(msg.get("force", False)),
                )
            elif mtype == "jog_step":
                speed = float(msg["speed"]) if msg.get("speed") is not None else None
                await asyncio.to_thread(self._session.step_jog, str(msg.get("direction") or ""), speed)
            elif mtype == "estop":
                await asyncio.to_thread(self._session.estop)
            elif mtype == "abort":
                await asyncio.to_thread(self._session.abort)
            elif mtype == "feed_hold":
                await asyncio.to_thread(self._session.feed_hold, str(msg.get("action") or "toggle"))
        except SessionError as exc:
            client.send_text(json.dumps({"type": "error", "message": str(exc), "code": exc.status_code}))
        except Exception as exc:
            logger.exception("Error processing WS message %s", mtype)
            client.send_text(json.dumps({"type": "error", "message": str(exc)}))

    def _on_session_event(self, event_type: str, payload: Any) -> None:
        server = self._server
        if server is None or not server.ws_clients:
            return
        msg = json.dumps({"type": event_type, "data": payload}, separators=(",", ":"))
        coalesce_key = "transfer" if event_type == "transfer" else None
        server.broadcast_text(msg, coalesce_key=coalesce_key)

    async def _state_broadcast_loop(self) -> None:
        while True:
            await asyncio.sleep(0.125)
            server = self._server
            if server is None:
                continue
            clients = server.ws_clients
            if not clients:
                continue

            try:
                snapshot = await asyncio.to_thread(self._session.get_state_snapshot)
            except Exception:
                continue

            if self._last_sent_state is None:
                self._state_seq += 1
                self._last_sent_state = copy.deepcopy(snapshot)
                msg = json.dumps(
                    {"type": "state", "state_seq": self._state_seq, "data": snapshot},
                    separators=(",", ":"),
                )
                server.broadcast_text(msg, coalesce_key="state")
            else:
                patch = {k: v for k, v in snapshot.items() if self._last_sent_state.get(k) != v}
                if patch:
                    self._state_seq += 1
                    self._last_sent_state = copy.deepcopy(snapshot)
                    # Include monotonic seq so slow clients can detect any coalesced gap
                    if len(patch) > len(snapshot) * 0.75:
                        payload_obj: dict[str, Any] = {
                            "type": "state",
                            "state_seq": self._state_seq,
                            "data": snapshot,
                        }
                    else:
                        payload_obj = {
                            "type": "state_patch",
                            "state_seq": self._state_seq,
                            "patch": patch,
                        }
                    server.broadcast_text(
                        json.dumps(payload_obj, separators=(",", ":")),
                        coalesce_key="state",
                    )

            if self.has_diagnose_subscribers:
                try:
                    diag = await asyncio.to_thread(self._session.get_diagnose_snapshot)
                    d_msg = json.dumps({"type": "diagnose", "data": diag}, separators=(",", ":"))
                    server.broadcast_text(
                        d_msg,
                        coalesce_key="diagnose",
                        predicate=lambda c: c.diagnose_subscribed,
                    )
                except Exception:
                    pass

    async def _jog_watchdog_loop(self) -> None:
        while True:
            await asyncio.sleep(0.10)
            try:
                expired_owner = self._session.check_continuous_jog_watchdog(timeout_s=0.4)
            except Exception:
                logger.exception("Continuous jog watchdog failure")
                continue

            if expired_owner is not None and self._server is not None:
                msg = json.dumps({"type": "jog_watchdog_stop", "client_id": expired_owner})
                self._server.broadcast_text(msg)
