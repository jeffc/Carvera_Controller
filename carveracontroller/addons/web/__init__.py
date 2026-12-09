"""Embedded Web Mode ("pendant-style") addon package.

Note: Keep this package root free of Kivy imports so CLI/unit tests and
backend modules can import WebConfig and WebService without initializing SDL/Kivy.
"""

from __future__ import annotations

from typing import Any

from carveracontroller.addons.web.server import WebConfig, WebService, get_lan_urls

_CLI_OVERRIDES: dict[str, Any] = {
    "enabled": None,
    "host": None,
    "port": None,
}


def set_cli_overrides(
    *,
    enabled: bool | None = None,
    host: str | None = None,
    port: int | None = None,
) -> None:
    """Record CLI flags parsed by __main__ before Kivy initialization."""
    _CLI_OVERRIDES["enabled"] = enabled
    _CLI_OVERRIDES["host"] = host
    _CLI_OVERRIDES["port"] = port


def get_cli_overrides() -> dict[str, Any]:
    """Return any Web Mode CLI flag overrides (--web, --web-host, --web-port)."""
    return dict(_CLI_OVERRIDES)


__all__ = [
    "WebConfig",
    "WebService",
    "get_cli_overrides",
    "get_lan_urls",
    "set_cli_overrides",
]
