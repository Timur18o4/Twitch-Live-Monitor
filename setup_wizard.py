#!/usr/bin/env python3
"""Lokaler, auf Loopback begrenzter Einrichtungsassistent."""

from __future__ import annotations

import html
import hmac
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


VERSION = "1.0.0"
TOKEN_URL = "https://id.twitch.tv/oauth2/token"
STREAMS_URL = "https://api.twitch.tv/helix/streams"
USERS_URL = "https://api.twitch.tv/helix/users"
CONFIG_DIR = Path.home() / ".config" / "twitch-live-browser"
CONFIG_FILE = CONFIG_DIR / "config.env"
MAX_CHANNELS = 20


PAGE = r"""<!doctype html>
<html lang="de">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>Twitch-Live-Monitor einrichten</title>
<style>
:root{color-scheme:dark;--bg:#111018;--panel:#1b1924;--line:#373341;--text:#f6f4f8;--muted:#b8b4c2;--accent:#a970ff;--good:#72d59b;--bad:#ff8c8c}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(circle at 90% 0,#372354 0,transparent 38%),var(--bg);color:var(--text);font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{width:min(850px,94vw);margin:36px auto 60px}.brand{color:var(--accent);font-weight:800;letter-spacing:.08em;text-transform:uppercase;font-size:.78rem}h1{font-size:clamp(2rem,6vw,3rem);line-height:1.08;margin:.5rem 0}p{color:var(--muted)}.card{background:var(--panel);border:1px solid var(--line);border-radius:18px;padding:24px;margin:18px 0;box-shadow:0 18px 48px #0003}.step{display:flex;gap:12px;align-items:center;margin-bottom:14px}.number{width:34px;height:34px;display:grid;place-items:center;border-radius:50%;background:#352849;color:#d4b9ff;font-weight:700}h2{font-size:1.15rem;margin:0}.sub{margin:4px 0 16px}.row{display:flex;gap:12px;align-items:center;margin:10px 0}.channels{display:grid;gap:9px}.channel{display:flex;gap:10px}.channel input{flex:1}.remove{width:42px;padding:0;background:#292632;color:#ddd}.platforms{display:grid;gap:10px}.platform{display:flex;gap:12px;align-items:flex-start;border:1px solid var(--line);border-radius:12px;padding:13px;cursor:pointer}.platform:has(input:checked){border-color:var(--accent);background:#241d31}.platform input{margin-top:6px;accent-color:var(--accent)}.platform strong{display:block}.platform small{display:block;color:var(--muted)}label.field{display:block;font-weight:650;margin:15px 0 6px}input,textarea{width:100%;padding:12px 13px;border-radius:10px;border:1px solid #484351;background:#100f15;color:var(--text);font:inherit}input:focus,textarea:focus{outline:2px solid #a970ff80;border-color:var(--accent)}input[type=radio]{width:auto}.hint{font-size:.9rem;color:var(--muted)}.security{border-left:3px solid var(--accent);padding:9px 13px;background:#17141d;border-radius:4px;color:var(--muted)}button{border:0;border-radius:11px;background:var(--accent);color:#160e20;font:700 1rem system-ui;padding:13px 18px;cursor:pointer}button.secondary{background:#302a39;color:var(--text)}button:disabled{opacity:.55;cursor:wait}.actions{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-top:20px}.message{display:none;margin-top:16px;padding:13px;border-radius:10px}.message.visible{display:block}.message.good{background:#153223;color:#bdffd7}.message.bad{background:#391b20;color:#ffd1d1}.message.warn{background:#342b17;color:#ffe5a6}.token-help a{color:#c7a4ff}.footer{font-size:.84rem;color:#827d8b;text-align:center;margin-top:20px}
</style></head><body>
<main>
<div class="brand">Twitch-Live-Monitor · Version __VERSION__</div>
<h1>Deine Live-Kanäle einrichten</h1>
<p>Der Assistent richtet den Hintergrunddienst auf diesem Gerät ein. Zugangsdaten werden lokal gespeichert und nicht an eine Website übertragen.</p>
<form id="setup">
<section class="card"><div class="step"><span class="number">1</span><h2>Zielgerät</h2></div>
<p class="sub">Die Installation erfolgt auf diesem Gerät. Erkannt: <strong>__DETECTED__</strong> · __DISTRO__ · __ARCH__ · __BROWSER__</p>
<p class="hint">Unterstützt werden Raspberry Pi OS Desktop sowie Debian- und Ubuntu-Desktops mit systemd. Andere Linux-Desktops mit systemd sind experimentell. Windows, macOS und Systeme ohne grafische Sitzung werden nicht unterstützt.</p></section>

<section class="card"><div class="step"><span class="number">2</span><h2>Zu beobachtende Kanäle</h2></div>
<p class="sub">Für jeden Kanal, der live geht, öffnet sich ein eigenes Browserfenster. Maximal 20 Kanäle; mehrere gleichzeitig geöffnete Streams brauchen entsprechend mehr Arbeitsspeicher und Grafikleistung.</p>
<div id="channels" class="channels"></div><div class="actions"><button type="button" id="add" class="secondary">+ Kanal hinzufügen</button></div>
</section>

<section class="card"><div class="step"><span class="number">3</span><h2>Twitch-Anwendung</h2></div>
<p class="sub">Der Dienst erstellt mit deiner Client ID und deinem Client Secret selbstständig ein App-Zugriffstoken. Es sind keine Benutzerrechte oder Twitch-Anmeldung erforderlich.</p>
<label class="field" for="clientId">Client ID</label><input id="clientId" autocomplete="off" required maxlength="200" value="__CLIENT_ID__" placeholder="Client ID aus der Twitch Developer Console">
<label class="field" for="clientSecret">Client Secret</label><input id="clientSecret" type="password" autocomplete="new-password" maxlength="500" placeholder="__SECRET_PLACEHOLDER__">
<p class="hint token-help">Falls du noch keine Anwendung hast: <a href="https://dev.twitch.tv/console/apps" target="_blank" rel="noopener noreferrer">Twitch Developer Console öffnen</a>. Erstelle eine vertrauliche Anwendung und kopiere Client ID und Client Secret hierher.</p>
<div class="security">Die Zugangsdaten bleiben auf diesem Gerät in <code>~/.config/twitch-live-browser/config.env</code> mit nur für deinen Benutzer lesbaren Dateirechten. Der Assistent prüft die Verbindung und speichert keinen App-Token.</div>
<div class="actions"><button type="submit" id="save">Verbindung prüfen und einrichten</button></div><div id="message" class="message" role="status" aria-live="polite"></div>
</section></form>
<p class="footer">Einrichtung läuft nur lokal unter 127.0.0.1. Nach Abschluss wird dieser Einrichtungsserver beendet.</p>
</main>
<script>
const setupNonce=__NONCE__;const initialChannels=__CHANNELS__;const channels=document.getElementById('channels');
function updateAddButton(){document.getElementById('add').disabled=channels.children.length>=20}
function addChannel(value=''){if(channels.children.length>=20)return;const row=document.createElement('div');row.className='channel';const input=document.createElement('input');input.type='text';input.maxLength=25;input.autocomplete='off';input.placeholder='Twitch-Login, z. B. mein_kanal';input.value=value;input.setAttribute('aria-label','Twitch-Kanal');const remove=document.createElement('button');remove.type='button';remove.className='remove';remove.textContent='×';remove.setAttribute('aria-label','Kanal entfernen');remove.onclick=()=>{row.remove();if(!channels.children.length)addChannel();updateAddButton()};row.append(input,remove);channels.append(row);updateAddButton()}
initialChannels.forEach(addChannel);if(!initialChannels.length)addChannel();document.getElementById('add').onclick=()=>addChannel();
document.getElementById('setup').addEventListener('submit',async event=>{event.preventDefault();const button=document.getElementById('save'),message=document.getElementById('message');button.disabled=true;message.className='message visible';message.textContent='Twitch-Verbindung wird geprüft und der Dienst eingerichtet …';
const body={nonce:setupNonce,channels:[...channels.querySelectorAll('input')].map(x=>x.value),clientId:document.getElementById('clientId').value.trim(),clientSecret:document.getElementById('clientSecret').value};
try{const response=await fetch('/api/setup',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),credentials:'same-origin'});const result=await response.json();if(!response.ok||!result.ok)throw new Error(result.error||'Einrichtung fehlgeschlagen.');message.className=result.warning?'message visible warn':'message visible good';message.textContent=result.warning||`Fertig. ${result.channels.length} Kanäle sind eingerichtet: ${result.channels.join(', ')}. Der Dienst startet automatisch bei der nächsten Desktop-Anmeldung.`;document.getElementById('clientSecret').value='';button.textContent='Eingerichtet';}catch(error){message.className='message visible bad';message.textContent=error.message||'Einrichtung fehlgeschlagen. Prüfe die Verbindung und Eingaben.';button.disabled=false;}});
</script></body></html>"""


class SetupError(Exception):
    pass


def read_config() -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        for raw_line in CONFIG_FILE.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            values[name.strip()] = value.strip()
    except OSError:
        pass
    return values


def platform_info() -> dict[str, Any]:
    try:
        release = platform.freedesktop_os_release()
    except (AttributeError, OSError):
        release = {}
    try:
        model = Path("/proc/device-tree/model").read_text(encoding="utf-8").rstrip("\x00\n")
    except OSError:
        model = ""
    distro_id = release.get("ID", "linux").lower()
    like = release.get("ID_LIKE", "").lower()
    if "raspberry pi" in model.lower():
        detected = "Raspberry Pi"
    elif "raspbian" in distro_id or "raspbian" in like:
        detected = "Raspberry Pi OS"
    elif distro_id in {"debian", "ubuntu", "linuxmint", "pop"} or "debian" in like or "ubuntu" in like:
        detected = release.get("PRETTY_NAME", "Debian/Ubuntu") + " Desktop"
    else:
        detected = release.get("PRETTY_NAME", platform.platform())
    browser = shutil.which("chromium") or shutil.which("chromium-browser")
    browser_label = "Chromium verfügbar" if browser else ("Firefox verfügbar · eingeschränkte Playerprüfung" if shutil.which("firefox") or shutil.which("firefox-esr") else "Kein unterstützter Browser gefunden")
    return {
        "detected": model or detected,
        "architecture": platform.machine(),
        "browser": browser_label,
        "distro": release.get("PRETTY_NAME", detected),
    }


def validate_login_channels(raw_channels: Any) -> list[str]:
    if not isinstance(raw_channels, list):
        raise SetupError("Gib mindestens einen Twitch-Kanal ein.")
    channels: list[str] = []
    for item in raw_channels:
        if not isinstance(item, str):
            continue
        channel = item.strip().lower()
        if not channel:
            continue
        if not re.fullmatch(r"[a-z0-9_]{1,25}", channel):
            raise SetupError(f"„{channel[:32]}“ ist kein gültiger Twitch-Login. Nutze nur Buchstaben, Zahlen und Unterstriche.")
        if channel not in channels:
            channels.append(channel)
    if not channels:
        raise SetupError("Gib mindestens einen Twitch-Kanal ein.")
    if len(channels) > MAX_CHANNELS:
        raise SetupError(f"Es können höchstens {MAX_CHANNELS} Kanäle eingerichtet werden.")
    return channels


def verify_app(client_id: str, client_secret: str, channels: list[str]) -> None:
    if not client_id or not client_secret:
        raise SetupError("Client ID und Client Secret sind erforderlich.")
    if any(char in client_id + client_secret for char in "\r\n\x00"):
        raise SetupError("Client ID oder Client Secret enthält ungültige Zeichen.")
    form = urllib.parse.urlencode({
        "client_id": client_id,
        "client_secret": client_secret,
        "grant_type": "client_credentials",
    }).encode("utf-8")
    token_request = urllib.request.Request(
        TOKEN_URL,
        data=form,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(token_request, timeout=15) as response:
            token_payload = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code in {400, 401}:
            raise SetupError("Twitch hat die Zugangsdaten abgelehnt. Prüfe Client ID und Client Secret.") from None
        raise SetupError(f"Twitch konnte nicht erreicht werden (HTTP {exc.code}).") from None
    except (urllib.error.URLError, TimeoutError, ValueError):
        raise SetupError("Twitch konnte nicht erreicht werden. Prüfe Internetverbindung und Systemzeit.") from None

    token = token_payload.get("access_token")
    if not isinstance(token, str) or not token:
        raise SetupError("Twitch hat kein App-Zugriffstoken zurückgegeben.")

    user_query = urllib.parse.urlencode([("login", channel) for channel in channels])
    user_request = urllib.request.Request(
        f"{USERS_URL}?{user_query}",
        headers={"Client-Id": client_id, "Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(user_request, timeout=15) as response:
            users_payload = json.load(response)
    except urllib.error.HTTPError as exc:
        raise SetupError(f"Twitch konnte die Kanäle nicht prüfen (HTTP {exc.code}).") from None
    except (urllib.error.URLError, TimeoutError, ValueError):
        raise SetupError("Die Kanäle konnten nicht geprüft werden. Prüfe Internetverbindung und Systemzeit.") from None

    users = users_payload.get("data", [])
    if not isinstance(users, list):
        raise SetupError("Twitch hat eine unerwartete Antwort zur Kanalliste zurückgegeben.")
    found = {
        str(user.get("login", "")).lower()
        for user in users
        if isinstance(user, dict)
    }
    missing = [channel for channel in channels if channel not in found]
    if missing:
        raise SetupError("Diese Twitch-Kanäle wurden nicht gefunden: " + ", ".join(missing))

    query = urllib.parse.urlencode([("user_login", channel) for channel in channels])
    request = urllib.request.Request(
        f"{STREAMS_URL}?{query}",
        headers={"Client-Id": client_id, "Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise SetupError("Twitch hat die Client ID und das erzeugte Token nicht akzeptiert.") from None
        raise SetupError(f"Twitch konnte die Kanäle nicht prüfen (HTTP {exc.code}).") from None
    except (urllib.error.URLError, TimeoutError, ValueError):
        raise SetupError("Die Kanäle konnten nicht geprüft werden. Prüfe Internetverbindung und Systemzeit.") from None


def save_config(client_id: str, client_secret: str, channels: list[str]) -> None:
    old = read_config()
    secret = client_secret or old.get("TWITCH_CLIENT_SECRET", "")
    if not secret:
        raise SetupError("Client Secret fehlt.")
    try:
        interval = max(10, int(old.get("CHECK_INTERVAL_SECONDS", "15")))
    except ValueError:
        interval = 15
    CONFIG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    CONFIG_DIR.chmod(0o700)
    lines = [
        "# Lokal erzeugt. Nicht veröffentlichen oder weitergeben.",
        f"TWITCH_CLIENT_ID={client_id}",
        f"TWITCH_CLIENT_SECRET={secret}",
        f"TWITCH_CHANNELS={','.join(channels)}",
        f"CHECK_INTERVAL_SECONDS={interval}",
        "",
    ]
    temporary = CONFIG_DIR / "config.env.new"
    temporary.write_text("\n".join(lines), encoding="utf-8")
    temporary.chmod(0o600)
    temporary.replace(CONFIG_FILE)
    CONFIG_FILE.chmod(0o600)


def restart_service() -> str | None:
    try:
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True, timeout=15, capture_output=True)
        environment_keys = [
            key for key in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS")
            if os.environ.get(key)
        ]
        if environment_keys:
            subprocess.run(
                ["systemctl", "--user", "import-environment", *environment_keys],
                check=False,
                timeout=10,
                capture_output=True,
            )
        subprocess.run(["systemctl", "--user", "restart", "twitch-live-browser.service"], check=True, timeout=20, capture_output=True)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return "Die Einstellungen wurden sicher gespeichert. Der Dienst konnte nicht gestartet werden. Melde dich an der grafischen Oberfläche an und starte ~/.local/share/twitch-live-browser/start-from-desktop.sh."
    return None


class SetupServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def run_setup() -> int:
    info = platform_info()
    saved = read_config()
    nonce = secrets.token_urlsafe(32)
    page = PAGE.replace("__VERSION__", VERSION)
    page = page.replace("__DETECTED__", html.escape(str(info["detected"])))
    page = page.replace("__DISTRO__", html.escape(str(info["distro"])))
    page = page.replace("__ARCH__", html.escape(str(info["architecture"])))
    page = page.replace("__BROWSER__", html.escape(str(info["browser"])))
    page = page.replace("__CLIENT_ID__", html.escape(saved.get("TWITCH_CLIENT_ID", ""), quote=True))
    page = page.replace(
        "__SECRET_PLACEHOLDER__",
        "Gespeichertes Secret bleibt erhalten, wenn leer" if saved.get("TWITCH_CLIENT_SECRET") else "Secret aus der Developer Console",
    )
    page = page.replace("__NONCE__", json.dumps(nonce))
    old_channels = saved.get("TWITCH_CHANNELS", saved.get("TWITCH_CHANNEL", "")).split(",")
    old_channels = [value.strip().lower() for value in old_channels if value.strip()]
    page = page.replace("__CHANNELS__", json.dumps(old_channels, ensure_ascii=True).replace("<", "\\u003c"))
    result: dict[str, Any] = {"success": False}

    class Handler(BaseHTTPRequestHandler):
        server_version = "TwitchSetup/1.0"

        def log_message(self, _format: str, *_args: object) -> None:
            return

        def send_json(self, status: int, value: dict[str, Any]) -> None:
            body = json.dumps(value, ensure_ascii=True).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def local_host(self) -> bool:
            host = self.headers.get("Host", "").lower()
            return host.startswith("127.0.0.1:") or host.startswith("localhost:")

        def do_GET(self) -> None:
            if not self.local_host() or self.path != "/":
                self.send_error(404)
                return
            body = page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            if not self.local_host() or self.path != "/api/setup":
                self.send_error(404)
                return
            if self.headers.get_content_type() != "application/json":
                self.send_json(415, {"ok": False, "error": "Ungültiges Anfrageformat."})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length < 1 or length > 64 * 1024:
                    raise SetupError("Die Anfrage ist zu groß oder leer.")
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict) or not hmac.compare_digest(str(payload.get("nonce", "")), nonce):
                    raise SetupError("Die lokale Sitzung ist abgelaufen. Lade die Seite neu.")
                channels = validate_login_channels(payload.get("channels"))
                client_id = str(payload.get("clientId", "")).strip()
                provided_secret = str(payload.get("clientSecret", "")).strip()
                client_secret = provided_secret or read_config().get("TWITCH_CLIENT_SECRET", "")
                verify_app(client_id, client_secret, channels)
                save_config(client_id, provided_secret, channels)
                warning = restart_service()
                result.update({"success": True, "channels": channels})
                self.send_json(200, {"ok": True, "channels": channels, "warning": warning})
            except SetupError as exc:
                self.send_json(400, {"ok": False, "error": str(exc)})
            except (ValueError, TypeError, UnicodeDecodeError):
                self.send_json(400, {"ok": False, "error": "Eingaben konnten nicht gelesen werden."})
            except Exception:
                self.send_json(500, {"ok": False, "error": "Die lokale Einrichtung ist fehlgeschlagen. Prüfe das Terminal."})
            finally:
                if result.get("success"):
                    threading.Thread(target=self.server.shutdown, daemon=True).start()

    server = SetupServer(("127.0.0.1", 0), Handler)
    address, port = server.server_address
    url = f"http://{address}:{port}/"
    print(f"Einrichtungsseite: {url}")
    print("Der Assistent ist ausschließlich auf diesem Gerät erreichbar.")
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("Einrichtung abgebrochen; gespeicherte Zugangsdaten bleiben unverändert.")
        return 130
    finally:
        server.server_close()
    return 0 if result.get("success") else 1


if __name__ == "__main__":
    raise SystemExit(run_setup())
