#!/usr/bin/env python3
"""Öffnet für jeden konfigurierten Live-Kanal eine eigene Twitch-Seite."""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import logging
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

LOG = logging.getLogger("twitch-live-browser")
TOKEN_URL = "https://id.twitch.tv/oauth2/token"
STREAMS_URL = "https://api.twitch.tv/helix/streams"
REQUEST_TIMEOUT_SECONDS = 15
PLAYER_STALL_SECONDS = 45
PAGE_LOAD_TIMEOUT_SECONDS = 60
MAX_PLAYER_RELOADS = 2
MAX_BROWSER_RESTARTS = 1


class DevToolsConnection:
    """Kleine WebSocket-Verbindung für Chromium DevTools ohne Zusatzpakete."""

    _GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

    def __init__(self, websocket_url: str, timeout: float = 3.0) -> None:
        parsed = urlsplit(websocket_url)
        if parsed.scheme != "ws" or not parsed.hostname or not parsed.port:
            raise RuntimeError("Ungültige Chromium-Debug-Verbindung.")

        self.socket = socket.create_connection((parsed.hostname, parsed.port), timeout=timeout)
        self.socket.settimeout(timeout)
        self.next_id = 1
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: localhost:{parsed.port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.socket.sendall(request.encode("ascii"))
        response = bytearray()
        while b"\r\n\r\n" not in response:
            part = self.socket.recv(1)
            if not part or len(response) > 8192:
                self.close()
                raise RuntimeError("Chromium-Debug-Verbindung wurde abgelehnt.")
            response.extend(part)

        headers = response.decode("latin-1").split("\r\n")
        if not headers or " 101 " not in f" {headers[0]} ":
            self.close()
            raise RuntimeError("Chromium-Debug-Verbindung wurde abgelehnt.")
        received = {
            name.strip().lower(): value.strip()
            for line in headers[1:]
            if ":" in line
            for name, value in [line.split(":", 1)]
        }
        expected = base64.b64encode(
            hashlib.sha1((key + self._GUID).encode("ascii")).digest()
        ).decode("ascii")
        if received.get("sec-websocket-accept") != expected:
            self.close()
            raise RuntimeError("Chromium-Debug-Verbindung konnte nicht geprüft werden.")

    def close(self) -> None:
        try:
            self.socket.close()
        except OSError:
            pass

    def __enter__(self) -> "DevToolsConnection":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)
        length = len(payload)
        if length < 126:
            header = bytes((0x80 | opcode, 0x80 | length))
        elif length < 65536:
            header = bytes((0x80 | opcode, 0x80 | 126)) + struct.pack("!H", length)
        else:
            header = bytes((0x80 | opcode, 0x80 | 127)) + struct.pack("!Q", length)
        masked = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
        self.socket.sendall(header + mask + masked)

    def _recv_exact(self, length: int) -> bytes:
        chunks = bytearray()
        while len(chunks) < length:
            part = self.socket.recv(length - len(chunks))
            if not part:
                raise RuntimeError("Chromium-Debug-Verbindung wurde geschlossen.")
            chunks.extend(part)
        return bytes(chunks)

    def _receive_message(self) -> str:
        fragments = bytearray()
        message_opcode: int | None = None
        while True:
            first, second = self._recv_exact(2)
            final = bool(first & 0x80)
            opcode = first & 0x0F
            masked = bool(second & 0x80)
            length = second & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else b""
            payload = self._recv_exact(length) if length else b""
            if masked:
                payload = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))

            if opcode == 0x8:
                raise RuntimeError("Chromium-Debug-Verbindung wurde geschlossen.")
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x2):
                message_opcode = opcode
            elif opcode != 0x0:
                continue
            fragments.extend(payload)
            if final and message_opcode is not None:
                if message_opcode != 0x1:
                    raise RuntimeError("Chromium-Debug-Nachricht hat ein unbekanntes Format.")
                return fragments.decode("utf-8")

    def call(self, method: str, params: dict[str, object] | None = None) -> dict[str, object]:
        command_id = self.next_id
        self.next_id += 1
        message: dict[str, object] = {"id": command_id, "method": method}
        if params is not None:
            message["params"] = params
        self._send_frame(0x1, json.dumps(message).encode("utf-8"))
        while True:
            response = json.loads(self._receive_message())
            if response.get("id") != command_id:
                continue
            if "error" in response:
                raise RuntimeError("Chromium-Debug-Befehl ist fehlgeschlagen.")
            result = response.get("result", {})
            return result if isinstance(result, dict) else {}

    def evaluate(self, expression: str) -> object:
        result = self.call(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True, "awaitPromise": True},
        )
        if "exceptionDetails" in result:
            raise RuntimeError("Die Browserseite konnte nicht ausgewertet werden.")
        remote = result.get("result", {})
        if not isinstance(remote, dict):
            return None
        return remote.get("value")


def required_setting(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value or is_placeholder(value):
        raise RuntimeError(f"Trage {name} in ~/.config/twitch-live-browser/config.env ein.")
    return value


def is_placeholder(value: str) -> bool:
    return value.lower().startswith(("replace_with_", "hier_eintragen_"))


def get_channels() -> list[str]:
    configured = os.environ.get("TWITCH_CHANNELS", "").strip()
    if not configured:
        configured = os.environ.get("TWITCH_CHANNEL", "")
    channels = list(dict.fromkeys(item.strip().lower() for item in configured.split(",") if item.strip()))
    if not channels:
        raise RuntimeError("Trage mindestens einen Twitch-Login in TWITCH_CHANNELS oder TWITCH_CHANNEL ein.")
    if any(not re.fullmatch(r"[a-z0-9_]{1,25}", channel) for channel in channels):
        raise RuntimeError("TWITCH_CHANNELS darf nur durch Kommas getrennte Twitch-Logins enthalten.")
    if len(channels) > 20:
        raise RuntimeError("Es können höchstens 20 Twitch-Kanäle überwacht werden. Jeder Live-Kanal öffnet ein eigenes Browserfenster.")
    return channels


class TwitchClient:
    def __init__(
        self,
        client_id: str,
        client_secret: str | None,
        channels: list[str] | str,
        access_token: str | None = None,
        refresh_token: str | None = None,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.channels = [channels] if isinstance(channels, str) else list(channels)
        self.user_mode = bool(access_token and refresh_token)
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.token_valid_until = 0.0
        self.validate_again_at = 0.0
        self.initial_validation_pending = self.user_mode
        self.token_state_path = (
            Path.home() / ".local" / "share" / "twitch-live-browser" / "token_state.json"
        )
        if self.user_mode:
            self._load_user_token_state()

    def _get_app_token(self) -> str:
        if self.access_token and time.monotonic() < self.token_valid_until:
            return self.access_token

        if not self.client_secret:
            raise RuntimeError("Für den App-Token-Modus ist TWITCH_CLIENT_SECRET erforderlich.")
        body = urlencode(
            {
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "grant_type": "client_credentials",
            }
        ).encode("ascii")
        request = Request(
            TOKEN_URL,
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                payload = json.load(response)
        except HTTPError as exc:
            raise RuntimeError(f"Twitch-Token-Anfrage fehlgeschlagen (HTTP {exc.code}).") from None
        except URLError as exc:
            raise RuntimeError(f"Twitch-Token-Anfrage fehlgeschlagen: {exc.reason}") from None

        token = payload.get("access_token")
        if not token:
            raise RuntimeError("Twitch hat kein Zugriffstoken zurückgegeben.")
        expires_in = int(payload.get("expires_in", 3600))
        self.access_token = token
        self.token_valid_until = time.monotonic() + max(0, expires_in - 60)
        return token

    def _load_user_token_state(self) -> None:
        if not self.token_state_path.is_file():
            return
        try:
            state = json.loads(self.token_state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            LOG.warning("Der gespeicherte Twitch-Tokenstatus ist unlesbar; die konfigurierten Tokens werden verwendet.")
            return
        if state.get("client_id") != self.client_id:
            LOG.warning("Der gespeicherte Tokenstatus gehört zu einer anderen App; die konfigurierten Tokens werden verwendet.")
            return
        self.access_token = state.get("access_token") or self.access_token
        self.refresh_token = state.get("refresh_token") or self.refresh_token

    def _save_user_token_state(self) -> None:
        if not self.access_token or not self.refresh_token:
            return
        self.token_state_path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_path = tempfile.mkstemp(
            prefix="token_state.", dir=str(self.token_state_path.parent)
        )
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as state_file:
                json.dump(
                    {
                        "client_id": self.client_id,
                        "access_token": self.access_token,
                        "refresh_token": self.refresh_token,
                    },
                    state_file,
                )
                state_file.write("\n")
            os.replace(temporary_path, self.token_state_path)
        except OSError as exc:
            try:
                os.unlink(temporary_path)
            except OSError:
                pass
            raise RuntimeError("Erneuerte Twitch-Tokens konnten nicht sicher gespeichert werden.") from exc

    def _validate_user_token(self) -> bool:
        if not self.access_token:
            return False
        request = Request(
            "https://id.twitch.tv/oauth2/validate",
            headers={"Authorization": f"OAuth {self.access_token}"},
        )
        try:
            with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                payload = json.load(response)
        except HTTPError as exc:
            if exc.code in (400, 401):
                return False
            raise RuntimeError(f"Twitch-Tokenprüfung fehlgeschlagen (HTTP {exc.code}).") from None
        except URLError as exc:
            raise RuntimeError(f"Twitch-Tokenprüfung fehlgeschlagen: {exc.reason}") from None

        if payload.get("client_id") != self.client_id:
            raise RuntimeError("TWITCH_CLIENT_ID passt nicht zum angegebenen Twitch-Access-Token.")
        now = time.monotonic()
        self.token_valid_until = now + max(0, int(payload.get("expires_in", 0)))
        self.validate_again_at = now + 3600
        return True

    def _refresh_user_token(self) -> str:
        if not self.refresh_token:
            raise RuntimeError("Zum Erneuern des User-Access-Tokens ist ein Twitch-Refresh-Token erforderlich.")
        fields = {
            "client_id": self.client_id,
            "grant_type": "refresh_token",
            "refresh_token": self.refresh_token,
        }
        if self.client_secret:
            fields["client_secret"] = self.client_secret
        request = Request(
            TOKEN_URL,
            data=urlencode(fields).encode("ascii"),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                payload = json.load(response)
        except HTTPError as exc:
            raise RuntimeError(
                f"Twitch hat das Refresh-Token abgelehnt (HTTP {exc.code}); möglicherweise ist ein Client Secret erforderlich."
            ) from None
        except URLError as exc:
            raise RuntimeError(f"Erneuerung des Twitch-Tokens fehlgeschlagen: {exc.reason}") from None

        new_access = payload.get("access_token")
        new_refresh = payload.get("refresh_token")
        if not new_access or not new_refresh:
            raise RuntimeError("Twitch hat kein neues Paar aus Access-Token und Refresh-Token zurückgegeben.")
        self.access_token = new_access
        self.refresh_token = new_refresh
        now = time.monotonic()
        self.token_valid_until = now + max(0, int(payload.get("expires_in", 3600)) - 60)
        self.validate_again_at = now + 3600
        self._save_user_token_state()
        LOG.info("Twitch-User-Access-Token erneuert.")
        return new_access

    def _get_user_token(self) -> str:
        now = time.monotonic()
        if self.initial_validation_pending:
            self.initial_validation_pending = False
            if self._validate_user_token() and self.token_valid_until > time.monotonic() + 60:
                return self.access_token or ""
            return self._refresh_user_token()

        if not self.access_token or now >= self.token_valid_until - 60:
            return self._refresh_user_token()
        if now >= self.validate_again_at and not self._validate_user_token():
            return self._refresh_user_token()
        return self.access_token

    def _get_token(self) -> str:
        if self.user_mode:
            return self._get_user_token()
        return self._get_app_token()

    def live_channels(self) -> set[str]:
        query = urlencode([("user_login", channel) for channel in self.channels])
        for attempt in range(2):
            token = self._get_token()
            request = Request(
                f"{STREAMS_URL}?{query}",
                headers={
                    "Client-Id": self.client_id,
                    "Authorization": f"Bearer {token}",
                },
            )
            try:
                with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                    payload = json.load(response)
                streams = payload.get("data", [])
                return {
                    item.get("user_login", "").lower()
                    for item in streams
                    if item.get("type") == "live"
                }
            except HTTPError as exc:
                if exc.code == 401 and attempt == 0:
                    if self.user_mode:
                        self._refresh_user_token()
                    else:
                        self.access_token = None
                    continue
                raise RuntimeError(f"Twitch-Live-Statusabfrage fehlgeschlagen (HTTP {exc.code}).") from None
            except URLError as exc:
                raise RuntimeError(f"Twitch-Live-Statusabfrage fehlgeschlagen: {exc.reason}") from None
        raise RuntimeError("Twitch-Anmeldung schlug auch nach Erneuerung des App-Tokens fehl.")

    def is_live(self) -> bool:
        """Rückwärtskompatible Hilfsmethode für Aufrufe mit einem Kanal."""
        return bool(self.live_channels())


class BrowserWindow:
    _PAGE_STATE_SCRIPT = r"""(() => {
        const body = document.body ? document.body.innerText : "";
        const normalized = (value) => value.replace(/\s+/g, " ").trim().toLowerCase();
        const warning = /intended for certain audiences|may not be appropriate for all audiences|content classification labels|content warning|mature content|mature audiences|adult content|age.?restricted|18\s*\+|18\s+or\s+older|18\s+oder\s+.+lter|mindestens 18|ber 18|over 18|must be 18|confirm your age|verify your age|ab 18 jahren|altersbeschr.nkt|nicht f.r alle zielgruppen|f.r bestimmte zielgruppen|nur f.r erwachsene/i.test(body);
        const manualVerification = /date of birth|k-id|facial scan|identity verification|government id|altersverifizierung|geburtsdatum|gesichtsscan|ausweis/i.test(body);
        const decodeError = /error while decoding the video|error\s*#?3000|video error.*3000/i.test(body);
        const acceptedLabels = new Set(["start watching", "watch anyway", "zuschauen starten", "jetzt ansehen", "jetzt anschauen", "trotzdem ansehen", "weiter zum stream", "stream ansehen", "i am 18 or older", "i'm 18 or older", "i’m 18 or older", "yes, i am 18 or older", "yes, i'm 18 or older", "i am over 18", "i'm over 18", "i’m over 18", "i am 18+", "i'm 18+", "i’m 18+", "ich bin 18 oder älter", "ich bin über 18", "ich bin mindestens 18", "ja, ich bin 18+", "ja, ich bin 18 oder älter", "ja, ich bin über 18"]);
        const startButton = Array.from(document.querySelectorAll("button, [role=button], a"))
            .map((element) => ({
                element,
                label: normalized(element.innerText || element.getAttribute("aria-label") || element.textContent || ""),
                rect: element.getBoundingClientRect()
            }))
            .find((entry) => acceptedLabels.has(entry.label) && entry.rect.width > 0 && entry.rect.height > 0);
        const reloadLabels = new Set(["click here to reload player", "reload player", "player neu laden", "klicke hier, um den player neu zu laden", "hier klicken, um den player neu zu laden"]);
        const reloadButton = Array.from(document.querySelectorAll("button, [role=button], a"))
            .map((element) => ({
                element,
                label: normalized(element.innerText || element.getAttribute("aria-label") || element.textContent || ""),
                rect: element.getBoundingClientRect()
            }))
            .find((entry) => reloadLabels.has(entry.label) && entry.rect.width > 0 && entry.rect.height > 0);
        const videos = Array.from(document.querySelectorAll("video"))
            .map((video) => {
                const rect = video.getBoundingClientRect();
                return {
                    visible: rect.width > 0 && rect.height > 0,
                    currentTime: Number.isFinite(video.currentTime) ? video.currentTime : 0,
                    readyState: video.readyState,
                    paused: video.paused,
                    ended: video.ended,
                    error: video.error ? video.error.code : 0
                };
            })
            .filter((video) => video.visible);
        return {
            url: location.href,
            readyState: document.readyState,
            warning,
            manualVerification,
            decodeError,
            startButton: startButton ? startButton.label : "",
            reloadButton: reloadButton ? reloadButton.label : "",
            videos
        };
    })()"""
    _CLICK_WARNING_SCRIPT = r"""(() => {
        const body = document.body ? document.body.innerText : "";
        const warning = /intended for certain audiences|may not be appropriate for all audiences|content classification labels|content warning|mature content|mature audiences|adult content|age.?restricted|18\s*\+|18\s+or\s+older|18\s+oder\s+.+lter|mindestens 18|ber 18|over 18|must be 18|confirm your age|verify your age|ab 18 jahren|altersbeschr.nkt|nicht f.r alle zielgruppen|f.r bestimmte zielgruppen|nur f.r erwachsene/i.test(body);
        const manualVerification = /date of birth|k-id|facial scan|identity verification|government id|altersverifizierung|geburtsdatum|gesichtsscan|ausweis/i.test(body);
        if (!warning || manualVerification) return "";
        const normalized = (value) => value.replace(/\s+/g, " ").trim().toLowerCase();
        const acceptedLabels = new Set(["start watching", "watch anyway", "zuschauen starten", "jetzt ansehen", "jetzt anschauen", "trotzdem ansehen", "weiter zum stream", "stream ansehen", "i am 18 or older", "i'm 18 or older", "i’m 18 or older", "yes, i am 18 or older", "yes, i'm 18 or older", "i am over 18", "i'm over 18", "i’m over 18", "i am 18+", "i'm 18+", "i’m 18+", "ich bin 18 oder älter", "ich bin über 18", "ich bin mindestens 18", "ja, ich bin 18+", "ja, ich bin 18 oder älter", "ja, ich bin über 18"]);
        const button = Array.from(document.querySelectorAll("button, [role=button], a"))
            .find((element) => {
                const rect = element.getBoundingClientRect();
                const label = normalized(element.innerText || element.getAttribute("aria-label") || element.textContent || "");
                return acceptedLabels.has(label) && rect.width > 0 && rect.height > 0;
            });
        if (!button) return "";
        button.click();
        return normalized(button.innerText || button.getAttribute("aria-label") || button.textContent || "");
    })()"""
    _CLICK_PLAYER_RELOAD_SCRIPT = r"""(() => {
        const body = document.body ? document.body.innerText : "";
        if (!/error while decoding the video|error\s*#?3000|video error.*3000/i.test(body)) return "";
        const normalize = (value) => value.replace(/\s+/g, " ").trim().toLowerCase();
        const labels = new Set(["click here to reload player", "reload player", "player neu laden", "klicke hier, um den player neu zu laden", "hier klicken, um den player neu zu laden"]);
        const button = Array.from(document.querySelectorAll("button, [role=button], a"))
            .find((element) => {
                const rect = element.getBoundingClientRect();
                const label = normalize(element.innerText || element.getAttribute("aria-label") || element.textContent || "");
                return labels.has(label) && rect.width > 0 && rect.height > 0;
            });
        if (!button) return "";
        button.click();
        return normalize(button.innerText || button.getAttribute("aria-label") || button.textContent || "");
    })()"""

    def __init__(self, channel: str, primary_profile: bool = False) -> None:
        self.channel = channel
        self.process: subprocess.Popen[bytes] | None = None
        self.opened_this_live_wave = False
        self.missing_display_reported = False
        self.debugging_port: int | None = None
        self.opened_at = 0.0
        self.last_video_progress_at = 0.0
        self.last_video_time: float | None = None
        self.video_not_ready_since: float | None = None
        self.reload_count = 0
        self.browser_restart_count = 0
        self.last_health_issue: str | None = None
        self.last_debug_warning_at = 0.0
        profile_root = Path.home() / ".local" / "share" / "twitch-live-browser"
        self.profile_dir = profile_root / "browser-profile"
        if not primary_profile:
            self.profile_dir = profile_root / f"browser-profile-{channel}"

    @staticmethod
    def _free_local_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return int(sock.getsockname()[1])

    def _commands(self) -> list[tuple[list[str], str, int | None]]:
        url = f"https://www.twitch.tv/{self.channel}"
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        commands: list[tuple[list[str], str, int | None]] = []

        chromium = shutil.which("chromium") or shutil.which("chromium-browser")
        if chromium:
            self.debugging_port = self._free_local_port()
            commands.append(
                (
                    [
                        chromium,
                        "--no-first-run",
                        "--no-default-browser-check",
                        "--disable-session-crashed-bubble",
                        "--autoplay-policy=no-user-gesture-required",
                        "--remote-debugging-address=127.0.0.1",
                        f"--remote-debugging-port={self.debugging_port}",
                        f"--user-data-dir={self.profile_dir}",
                        "--new-window",
                        url,
                    ],
                    "Chromium",
                    self.debugging_port,
                )
            )

        firefox = shutil.which("firefox") or shutil.which("firefox-esr")
        if firefox:
            firefox_profile = self.profile_dir / "firefox"
            firefox_profile.mkdir(parents=True, exist_ok=True)
            commands.append(
                (
                    [
                        firefox,
                        "--no-remote",
                        "--new-instance",
                        "--profile",
                        str(firefox_profile),
                        url,
                    ],
                    "Firefox",
                    None,
                )
            )
        return commands

    def open(self) -> bool:
        if self.process is not None and self.process.poll() is None:
            self.opened_this_live_wave = True
            return True
        if self.opened_this_live_wave:
            LOG.warning("Browserfenster für %s wurde unerwartet geschlossen; es wird erneut geöffnet.", self.channel)
        self.process = None
        self.opened_this_live_wave = False
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            if not self.missing_display_reported:
                LOG.warning("Noch keine grafische Sitzung verfügbar; der Browserstart wird erneut versucht.")
                self.missing_display_reported = True
            return False

        self.missing_display_reported = False
        commands = self._commands()
        if not commands:
            LOG.error("Kein Chromium- oder Firefox-Programm gefunden.")
            return False

        for command, browser_name, port in commands:
            try:
                process = subprocess.Popen(command, start_new_session=True)
            except OSError as exc:
                LOG.warning("Browser konnte nicht gestartet werden: %s", exc)
                continue

            time.sleep(1)
            if process.poll() is None:
                self.process = process
                self.opened_this_live_wave = True
                self.debugging_port = port
                self.opened_at = time.monotonic()
                self.last_video_progress_at = self.opened_at
                self.last_video_time = None
                self.video_not_ready_since = None
                self.last_debug_warning_at = 0.0
                LOG.info("Twitch-Kanal %s in einem eigenen %s-Fenster geöffnet.", self.channel, browser_name)
                if port is None:
                    LOG.warning("Für Firefox ist keine automatische Playerprüfung verfügbar.")
                else:
                    self._wait_for_debugger(process)
                return True
            LOG.warning("Ein Browserprogramm wurde beim Start beendet; das nächste wird versucht.")

        self.debugging_port = None
        LOG.error("Browserfenster konnte nicht geöffnet bleiben; ein neuer Versuch folgt.")
        return False

    def _wait_for_debugger(self, process: subprocess.Popen[bytes]) -> None:
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline and process.poll() is None:
            try:
                self._browser_websocket_url()
                return
            except (OSError, RuntimeError, http.client.HTTPException):
                time.sleep(0.5)
        if process.poll() is None:
            LOG.warning("Chromium für %s ist geöffnet, aber die Playerprüfungsschnittstelle antwortet noch nicht.", self.channel)

    def _report_issue(self, key: str, message: str) -> None:
        if self.last_health_issue != key:
            LOG.warning(message, self.channel)
            self.last_health_issue = key

    def _target_websocket_url(self) -> str:
        if self.debugging_port is None:
            raise RuntimeError("Chromium-Playerprüfung ist nicht verfügbar.")
        connection = http.client.HTTPConnection("127.0.0.1", self.debugging_port, timeout=2)
        try:
            connection.request("GET", "/json/list")
            response = connection.getresponse()
            if response.status != 200:
                raise RuntimeError("Chromium hat die Player-Prüfungsschnittstelle nicht bereitgestellt.")
            targets = json.loads(response.read())
        finally:
            connection.close()
        pages = [target for target in targets if target.get("type") == "page"]
        if not pages:
            raise RuntimeError("Chromium hat noch keine Twitch-Seite geöffnet.")
        expected_url = f"https://www.twitch.tv/{self.channel}".lower()
        target = next(
            (item for item in pages if str(item.get("url", "")).lower().rstrip("/") == expected_url),
            pages[0],
        )
        websocket_url = target.get("webSocketDebuggerUrl")
        if not isinstance(websocket_url, str):
            raise RuntimeError("Chromium hat keine Player-Prüfungsschnittstelle bereitgestellt.")
        return websocket_url

    def _browser_websocket_url(self) -> str:
        if self.debugging_port is None:
            raise RuntimeError("Chromium-Playerprüfung ist nicht verfügbar.")
        connection = http.client.HTTPConnection("127.0.0.1", self.debugging_port, timeout=2)
        try:
            connection.request("GET", "/json/version")
            response = connection.getresponse()
            if response.status != 200:
                raise RuntimeError("Chromium hat keine Browser-Steuerverbindung bereitgestellt.")
            info = json.loads(response.read())
        finally:
            connection.close()
        websocket_url = info.get("webSocketDebuggerUrl")
        if not isinstance(websocket_url, str):
            raise RuntimeError("Chromium hat keine Browser-Steuerverbindung bereitgestellt.")
        return websocket_url

    def _reload_page(self, devtools: DevToolsConnection, reason: str, now: float) -> None:
        if self.reload_count >= MAX_PLAYER_RELOADS:
            self._restart_window(reason, now)
            return
        devtools.call("Page.reload", {"ignoreCache": False})
        self._record_recovery(reason, now, "Twitch-Seite")

    def _record_recovery(self, reason: str, now: float, target: str) -> None:
        self.reload_count += 1
        self.opened_at = now
        self.last_video_progress_at = now
        self.last_video_time = None
        self.video_not_ready_since = None
        self.last_health_issue = "reloading"
        LOG.warning(
            "Der Twitch-Player von %s reagiert nicht (%s); %s wird neu geladen (%s/%s).",
            self.channel,
            reason,
            target,
            self.reload_count,
            MAX_PLAYER_RELOADS,
        )

    def _stop_browser_process(self, process: subprocess.Popen[bytes]) -> bool:
        if self.debugging_port is not None and process.poll() is None:
            try:
                with DevToolsConnection(self._browser_websocket_url()) as devtools:
                    devtools.call("Browser.close")
            except Exception:
                pass

        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            pass

        # Chromium kann Renderer- oder Hilfsprozesse zurücklassen, besonders
        # wenn ein Prozess auf nicht unterbrechbare Ein-/Ausgabe wartet. Wenn
        # der Browser-Hauptprozess beendet ist, kann ein neues Fenster starten.
        if process.poll() is not None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, OSError):
                pass
            return True

        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            return process.poll() is not None
        except OSError as exc:
            LOG.warning("Browserprozess konnte nicht geprüft werden: %s", exc)
            return False

        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return process.poll() is not None
        except OSError as exc:
            LOG.warning("Browser konnte nicht ordnungsgemäß geschlossen werden: %s", exc)
            return False

        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                return process.poll() is not None
            time.sleep(0.25)

        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            return process.poll() is not None
        except OSError as exc:
            LOG.warning("Browser konnte nicht beendet werden: %s", exc)
            return False
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        if process.poll() is not None:
            return True
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            return process.poll() is not None
        except OSError:
            return False
        return process.poll() is not None

    def _restart_window(self, reason: str, now: float) -> None:
        if self.browser_restart_count >= MAX_BROWSER_RESTARTS:
            self._report_issue(
                "restart-limit",
                "Chromium für %s wurde bereits neu gestartet, aber der Twitch-Player hängt weiter. Bitte den Browser prüfen.",
            )
            return
        process = self.process
        if process is not None and not self._stop_browser_process(process):
            LOG.warning("Browserfenster von %s konnte nicht neu gestartet werden.", self.channel)
            return
        self.process = None
        self.opened_this_live_wave = False
        self.debugging_port = None

        self.browser_restart_count += 1
        self.reload_count = 0
        self.opened_at = now
        self.last_video_progress_at = now
        self.last_video_time = None
        self.video_not_ready_since = None
        self.last_health_issue = "restarting"
        LOG.warning(
            "Chromium für %s reagiert nicht (%s); Browser wird neu gestartet (%s/%s).",
            self.channel,
            reason,
            self.browser_restart_count,
            MAX_BROWSER_RESTARTS,
        )

    def check_health(self) -> None:
        process = self.process
        if process is None or process.poll() is not None:
            return
        if self.debugging_port is None:
            return

        now = time.monotonic()
        try:
            websocket_url = self._target_websocket_url()
            with DevToolsConnection(websocket_url) as devtools:
                state = devtools.evaluate(self._PAGE_STATE_SCRIPT)
                if not isinstance(state, dict):
                    raise RuntimeError("Chromium lieferte keinen lesbaren Playerstatus.")

                if state.get("manualVerification"):
                    self.video_not_ready_since = None
                    self._report_issue(
                        "age-verification",
                        "Twitch verlangt für %s eine manuelle Altersverifizierung im Browser.",
                    )
                    return

                if state.get("warning"):
                    if state.get("startButton"):
                        clicked = devtools.evaluate(self._CLICK_WARNING_SCRIPT)
                        if isinstance(clicked, str) and clicked:
                            self.last_health_issue = None
                            self.opened_at = now
                            self.last_video_progress_at = now
                            self.last_video_time = None
                            self.video_not_ready_since = None
                            LOG.info("Twitch-Inhalts- oder 18+-Hinweis für %s bestätigt.", self.channel)
                            return
                        self._report_issue(
                            "warning-unconfirmed",
                            "Twitch zeigt für %s einen Inhaltshinweis; die Bestätigung wurde nicht sicher erkannt.",
                        )
                    elif not state.get("videos"):
                        self._report_issue(
                            "warning-unconfirmed",
                            "Twitch zeigt für %s einen nicht unterstützten Inhaltshinweis; bitte im Browser prüfen.",
                        )

                videos = state.get("videos", [])
                if state.get("decodeError") or any(
                    isinstance(item, dict) and int(item.get("error", 0)) > 0 for item in videos
                ):
                    if self.reload_count >= MAX_PLAYER_RELOADS:
                        self._restart_window("Decoderfehler trotz Seiten-Neuladungen", now)
                        return
                    clicked = devtools.evaluate(self._CLICK_PLAYER_RELOAD_SCRIPT) if state.get("decodeError") else ""
                    if isinstance(clicked, str) and clicked:
                        self._record_recovery("Decoderfehler", now, "Twitch-Player")
                    else:
                        self._reload_page(devtools, "Decoderfehler", now)
                    return

                if state.get("readyState") != "complete" or not videos:
                    self.video_not_ready_since = None
                    if now - self.opened_at >= PAGE_LOAD_TIMEOUT_SECONDS:
                        self._reload_page(devtools, "Twitch-Seite oder Videoplayer wurde nicht geladen", now)
                    return

                video = max(
                    (item for item in videos if isinstance(item, dict)),
                    key=lambda item: float(item.get("currentTime", 0)),
                    default=None,
                )
                if video is None:
                    self.video_not_ready_since = None
                    return

                video_ready_state = int(video.get("readyState", 0))
                if video_ready_state < 2:
                    if self.video_not_ready_since is None:
                        self.video_not_ready_since = now
                    elif now - self.video_not_ready_since >= PLAYER_STALL_SECONDS:
                        self._reload_page(devtools, "Videoplayer erhält keine Videodaten", now)
                    return
                self.video_not_ready_since = None

                current_time = float(video.get("currentTime", 0))
                if self.last_video_time is None:
                    self.last_video_time = current_time
                elif current_time > self.last_video_time + 0.25:
                    self.last_video_time = current_time
                    self.last_video_progress_at = now
                    if self.last_health_issue is not None:
                        LOG.info("Die Twitch-Wiedergabe von %s läuft wieder.", self.channel)
                        self.last_health_issue = None
                    self.reload_count = 0
                    self.browser_restart_count = 0
                elif current_time < self.last_video_time - 1:
                    self.last_video_time = current_time
                    self.last_video_progress_at = now

                if video.get("paused"):
                    self._report_issue(
                        "player-paused",
                        "Der Twitch-Player von %s ist pausiert; automatische Wiedergabe wird nicht erzwungen.",
                    )
                    return

                if now - self.last_video_progress_at >= PLAYER_STALL_SECONDS:
                    self._reload_page(devtools, "Videowiedergabe blieb stehen", now)
        except Exception as exc:
            if now - self.opened_at >= PAGE_LOAD_TIMEOUT_SECONDS:
                self._restart_window("die Playerprüfung oder Twitch-Seite antwortet nicht", now)
                return
            if now - self.last_debug_warning_at >= 60:
                LOG.warning("Playerstatus von %s konnte nicht geprüft werden: %s", self.channel, exc)
                self.last_debug_warning_at = now

    def close(self) -> None:
        process = self.process
        stopped = process is None or self._stop_browser_process(process)
        self.process = None
        self.opened_this_live_wave = False
        self.missing_display_reported = False
        self.opened_at = 0.0
        self.last_video_progress_at = 0.0
        self.last_video_time = None
        self.video_not_ready_since = None
        self.reload_count = 0
        self.browser_restart_count = 0
        self.last_health_issue = None

        self.debugging_port = None
        if process is not None:
            if stopped:
                LOG.info("Twitch-Browserfenster geschlossen.")
            else:
                LOG.warning("Twitch-Browserfenster von %s konnte nicht vollständig geschlossen werden.", self.channel)


def main() -> int:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    client_id = required_setting("TWITCH_CLIENT_ID")
    client_secret = os.environ.get("TWITCH_CLIENT_SECRET", "").strip()
    if is_placeholder(client_secret):
        client_secret = ""
    user_access_token = os.environ.get("TWITCH_ACCESS_TOKEN", "").strip()
    user_refresh_token = os.environ.get("TWITCH_REFRESH_TOKEN", "").strip()
    if bool(user_access_token) != bool(user_refresh_token):
        raise RuntimeError("Trage entweder beide Werte TWITCH_ACCESS_TOKEN und TWITCH_REFRESH_TOKEN oder keinen davon ein.")
    if not client_secret and not (user_access_token and user_refresh_token):
        raise RuntimeError(
            "Trage TWITCH_CLIENT_SECRET oder beide User-Tokens ein."
        )
    channels = get_channels()
    try:
        interval = max(10, int(os.environ.get("CHECK_INTERVAL_SECONDS", "15")))
    except ValueError as exc:
        raise RuntimeError("CHECK_INTERVAL_SECONDS muss eine ganze Zahl sein.") from exc

    twitch = TwitchClient(
        client_id,
        client_secret or None,
        channels,
        user_access_token or None,
        user_refresh_token or None,
    )
    browsers = {
        channel: BrowserWindow(channel, primary_profile=index == 0)
        for index, channel in enumerate(channels)
    }
    stopping = threading.Event()

    def request_stop(_signum: int, _frame: object) -> None:
        stopping.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    LOG.info("Überwache Twitch-Kanäle %s alle %s Sekunden.", ", ".join(channels), interval)
    last_known_live: dict[str, bool | None] = {channel: None for channel in channels}

    while not stopping.is_set():
        try:
            live_channels = twitch.live_channels()
            for channel, browser in browsers.items():
                live = channel in live_channels
                if live:
                    if last_known_live[channel] is not True:
                        LOG.info("Kanal %s ist live.", channel)
                    browser.open()
                    browser.check_health()
                else:
                    if last_known_live[channel] is True:
                        LOG.info("Kanal %s ist offline.", channel)
                    browser.close()
                last_known_live[channel] = live
        except (HTTPError, URLError, RuntimeError, ValueError) as exc:
            LOG.error("Twitch-Status konnte nicht abgerufen werden: %s", exc)

        stopping.wait(interval)

    for browser in browsers.values():
        browser.close()
    LOG.info("Monitor beendet.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as exc:
        logging.basicConfig(level=logging.ERROR, format="%(levelname)s %(message)s")
        LOG.error("%s", exc)
        raise SystemExit(1)
