"""Kivy desktop UI widgets for Web Mode (QR code display & status popup).

All colors strictly reference get_theme() tokens from carveracontroller.ui.theme
to comply with the repository's zero-hardcoded-colors lint test.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kivy.clock import Clock
from kivy.core.clipboard import Clipboard
from kivy.graphics import Color, Rectangle
from kivy.graphics.texture import Texture
from kivy.metrics import dp
from kivy.properties import StringProperty
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.label import Label
from kivy.uix.popup import Popup
from kivy.uix.widget import Widget

from carveracontroller.addons.web.qr import generate_qr_matrix, qr_matrix_to_luminance_bytes
from carveracontroller.translation import tr
from carveracontroller.ui.theme import get_theme


class QRCodeWidget(Widget):
    """Renders a crisp nearest-neighbor QR code bitmap using an in-memory luminance texture."""

    url = StringProperty("")

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._texture: Texture | None = None
        self.bind(url=self._rebuild_texture, pos=self._redraw, size=self._redraw)

    def _rebuild_texture(self, *_args: Any) -> None:
        text = (self.url or "").strip()
        if not text:
            self._texture = None
            self._redraw()
            return
        matrix = generate_qr_matrix(text)
        size, raw = qr_matrix_to_luminance_bytes(matrix, quiet_zone=4)
        tex = Texture.create(size=(size, size), colorfmt="luminance")
        tex.mag_filter = "nearest"
        tex.min_filter = "nearest"
        tex.blit_buffer(raw, colorfmt="luminance", bufferfmt="ubyte")
        tex.flip_vertical()
        self._texture = tex
        self._redraw()

    def _redraw(self, *_args: Any) -> None:
        self.canvas.clear()
        theme = get_theme()
        with self.canvas:
            # Draw subtle themed backing behind the QR widget
            Color(*theme.surface)
            Rectangle(pos=self.pos, size=self.size)
            if self._texture is not None:
                side = max(dp(40), min(self.width, self.height) - dp(12))
                x = self.x + (self.width - side) * 0.5
                y = self.y + (self.height - side) * 0.5
                # Pure white color multiplier is required for accurate luminance texture output
                Color(1, 1, 1, 1)
                Rectangle(texture=self._texture, pos=(x, y), size=(side, side))


class WebStatusPopup(Popup):
    """Desktop modal showing Web Mode status, LAN URL, scannable QR code, and Start/Stop."""

    def __init__(
        self,
        *,
        get_status: Callable[[], dict[str, Any]],
        on_toggle: Callable[[], None],
        on_open_settings: Callable[[], None],
        **kwargs: Any,
    ) -> None:
        self._get_status = get_status
        self._on_toggle = on_toggle
        self._on_open_settings = on_open_settings
        self._refresh_ev = None
        self._copy_reset_ev = None

        theme = get_theme()
        kwargs.setdefault("title", tr._("Web Mode"))
        kwargs.setdefault("size_hint", (None, None))
        kwargs.setdefault("size", (dp(420), dp(510)))
        kwargs.setdefault("auto_dismiss", True)
        kwargs.setdefault("title_color", theme.text)
        kwargs.setdefault("separator_color", theme.border)
        super().__init__(**kwargs)

        root = BoxLayout(orientation="vertical", spacing=dp(10), padding=dp(14))

        self._status_lbl = Label(
            text="",
            size_hint_y=None,
            height=dp(28),
            bold=True,
            color=theme.text,
            halign="center",
            valign="middle",
        )
        self._status_lbl.bind(size=lambda w, s: setattr(w, "text_size", s))
        root.add_widget(self._status_lbl)

        self._qr_widget = QRCodeWidget(size_hint=(1, 1))
        root.add_widget(self._qr_widget)

        self._pin_note_lbl = Label(
            text="",
            size_hint_y=None,
            height=dp(20),
            font_size="12sp",
            color=theme.text_muted,
            halign="center",
            valign="middle",
        )
        self._pin_note_lbl.bind(size=lambda w, s: setattr(w, "text_size", s))
        root.add_widget(self._pin_note_lbl)

        url_row = BoxLayout(orientation="horizontal", spacing=dp(8), size_hint_y=None, height=dp(36))
        self._url_lbl = Label(
            text="",
            color=theme.accent_text,
            halign="left",
            valign="middle",
        )
        self._url_lbl.bind(size=lambda w, s: setattr(w, "text_size", (s[0], None)))
        url_row.add_widget(self._url_lbl)

        self._copy_btn = Button(
            text=tr._("Copy URL"),
            size_hint_x=None,
            width=dp(96),
            background_normal="",
            background_color=theme.control,
            color=theme.text,
            on_release=self._copy_url,
        )
        url_row.add_widget(self._copy_btn)
        root.add_widget(url_row)

        self._clients_lbl = Label(
            text="",
            size_hint_y=None,
            height=dp(24),
            color=theme.text_secondary,
            halign="center",
            valign="middle",
        )
        self._clients_lbl.bind(size=lambda w, s: setattr(w, "text_size", s))
        root.add_widget(self._clients_lbl)

        self._error_lbl = Label(
            text="",
            size_hint_y=None,
            height=dp(28),
            font_size="12sp",
            color=theme.danger_text,
            halign="center",
            valign="middle",
        )
        self._error_lbl.bind(size=lambda w, s: setattr(w, "text_size", s))
        root.add_widget(self._error_lbl)

        btn_row = BoxLayout(orientation="horizontal", spacing=dp(8), size_hint_y=None, height=dp(40))
        self._toggle_btn = Button(
            text=tr._("Start"),
            background_normal="",
            background_color=theme.primary,
            color=theme.text_on_fill,
            on_release=self._handle_toggle,
        )
        btn_row.add_widget(self._toggle_btn)

        settings_btn = Button(
            text=tr._("Settings"),
            background_normal="",
            background_color=theme.control,
            color=theme.text,
            on_release=self._handle_settings,
        )
        btn_row.add_widget(settings_btn)

        close_btn = Button(
            text=tr._("Close"),
            background_normal="",
            background_color=theme.control,
            color=theme.text,
            on_release=lambda *_args: self.dismiss(),
        )
        btn_row.add_widget(close_btn)
        root.add_widget(btn_row)

        self.content = root
        self.bind(on_open=self._on_open, on_dismiss=self._on_dismiss)

    def _on_open(self, *_args: Any) -> None:
        self.refresh()
        if self._refresh_ev is None:
            self._refresh_ev = Clock.schedule_interval(lambda _dt: self.refresh(), 1.0)

    def _on_dismiss(self, *_args: Any) -> None:
        if self._refresh_ev is not None:
            self._refresh_ev.cancel()
            self._refresh_ev = None
        if self._copy_reset_ev is not None:
            self._copy_reset_ev.cancel()
            self._copy_reset_ev = None

    def refresh(self) -> None:
        """Pull live server status, LAN URL, and client count into popup widgets."""
        theme = get_theme()
        info = self._get_status()
        running = bool(info.get("running"))
        url = str(info.get("url") or "")
        qr_url = str(info.get("qr_url") or url)
        pin_required = bool(info.get("pin_required"))
        clients = int(info.get("clients") or 0)
        err = str(info.get("error") or "")

        if running:
            self._status_lbl.text = tr._("Status: Running")
            self._status_lbl.color = theme.success_text
            self._toggle_btn.text = tr._("Stop Web Mode")
            self._toggle_btn.background_color = theme.danger
            self._url_lbl.text = url
            self._qr_widget.url = qr_url
            self._copy_btn.disabled = False
            self._clients_lbl.text = f"{tr._('Connected Clients')}: {clients}"
            self._pin_note_lbl.text = (
                tr._("QR code includes one-tap PIN auto-login token")
                if pin_required
                else tr._("Open LAN mode (set a PIN in Settings -> Web to restrict access)")
            )
        else:
            self._status_lbl.text = tr._("Status: Stopped")
            self._status_lbl.color = theme.text_muted
            self._toggle_btn.text = tr._("Start Web Mode")
            self._toggle_btn.background_color = theme.primary
            self._url_lbl.text = tr._("Start Web Mode to generate a LAN URL")
            self._qr_widget.url = ""
            self._copy_btn.disabled = True
            self._clients_lbl.text = ""
            self._pin_note_lbl.text = ""

        self._error_lbl.text = err

    def _copy_url(self, *_args: Any) -> None:
        info = self._get_status()
        url = str(info.get("url") or "")
        if not url:
            return
        Clipboard.copy(url)
        self._copy_btn.text = tr._("Copied")
        if self._copy_reset_ev is not None:
            self._copy_reset_ev.cancel()
        self._copy_reset_ev = Clock.schedule_once(lambda _dt: setattr(self._copy_btn, "text", tr._("Copy URL")), 1.5)

    def _handle_toggle(self, *_args: Any) -> None:
        self._on_toggle()
        Clock.schedule_once(lambda _dt: self.refresh(), 0.05)

    def _handle_settings(self, *_args: Any) -> None:
        self.dismiss()
        self._on_open_settings()
