#!/usr/bin/env python3
"""Installiert den Twitch-Live-Monitor für den aktuellen Linux-Desktopbenutzer."""

from __future__ import annotations

import io
import os
import platform
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path


OWNER = "Timur18o4"
REPOSITORY = "Twitch-Live-Monitor"
VERSION = "1.0.0"
ARCHIVE_URL = (
    f"https://github.com/{OWNER}/{REPOSITORY}/archive/refs/tags/v{VERSION}.zip"
)
APP_DIR = Path.home() / ".local" / "share" / "twitch-live-browser"
CONFIG_DIR = Path.home() / ".config" / "twitch-live-browser"
UNIT_DIR = Path.home() / ".config" / "systemd" / "user"
AUTOSTART_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "autostart"
APP_FILES = {
    "monitor.py": 0o755,
    "setup_wizard.py": 0o755,
    "start-from-desktop.sh": 0o755,
    "twitch-live-browser.service": 0o644,
    "config.env.example": 0o600,
}


def os_release() -> dict[str, str]:
    try:
        return platform.freedesktop_os_release()
    except (AttributeError, OSError):
        return {}


def target_details() -> dict[str, str | bool]:
    details = os_release()
    try:
        model = Path("/proc/device-tree/model").read_text(encoding="utf-8").rstrip("\x00\n")
    except OSError:
        model = ""
    distro_id = details.get("ID", "linux").lower()
    like = details.get("ID_LIKE", "").lower()
    raspberry_pi_hardware = "raspberry pi" in model.lower()
    raspberry_pi_os = "raspbian" in distro_id or "raspbian" in like
    debian_like = distro_id in {"debian", "ubuntu", "raspbian", "linuxmint", "pop"} or "debian" in like or "ubuntu" in like
    if raspberry_pi_hardware:
        label = "Raspberry Pi"
    elif raspberry_pi_os:
        label = "Raspberry Pi OS"
    elif debian_like:
        label = "Debian/Ubuntu Desktop"
    else:
        label = "Linux-Desktop (experimentell)"
    return {
        "label": label,
        "model": model,
        "distro": details.get("PRETTY_NAME", platform.platform()),
        "architecture": platform.machine(),
    }


def require_supported_system() -> None:
    if sys.platform != "linux":
        raise SystemExit("Diese Version benötigt Linux mit einer grafischen Sitzung und systemd.")
    if sys.version_info < (3, 10):
        raise SystemExit("Python 3.10 oder neuer ist erforderlich.")
    if os.geteuid() == 0:
        raise SystemExit("Bitte als normaler Benutzer starten, nicht mit sudo. Für Chromium fragt der Assistent bei Bedarf nach sudo.")
    if not shutil.which("systemctl"):
        raise SystemExit("systemd/systemctl wurde nicht gefunden. Unterstützt werden Linux-Desktops mit systemd.")
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise SystemExit("Bitte install.py in einer grafischen Desktop-Sitzung starten. Eine SSH- oder Server-Sitzung ohne Bildschirm wird nicht unterstützt.")


def browser_paths() -> dict[str, str | None]:
    return {
        "chromium": shutil.which("chromium") or shutil.which("chromium-browser"),
        "firefox": shutil.which("firefox") or shutil.which("firefox-esr"),
    }


def install_chromium_if_requested() -> None:
    browsers = browser_paths()
    if browsers["chromium"]:
        return
    if browsers["firefox"]:
        answer = input(
            "Firefox ist vorhanden, Chromium jedoch nicht. Chromium ermöglicht die automatische Playerprüfung. "
            "Mit Firefox kann die Seite nur geöffnet werden. Chromium über apt installieren? [J/n] "
        ).strip().lower()
        if answer in {"n", "nein", "no"}:
            return
    else:
        answer = input("Chromium ist erforderlich und wurde nicht gefunden. Jetzt über apt installieren? [J/n] ").strip().lower()
        if answer in {"n", "nein", "no"}:
            raise SystemExit("Ohne Chromium oder Firefox kann kein Browserfenster geöffnet werden.")

    if not shutil.which("apt-get"):
        raise SystemExit("Kein apt-get gefunden. Installiere Chromium manuell und starte install.py erneut.")
    sudo = shutil.which("sudo")
    if not sudo:
        raise SystemExit("sudo wurde nicht gefunden. Installiere Chromium manuell und starte install.py erneut.")

    try:
        subprocess.run([sudo, "-v"], check=True)
        subprocess.run([sudo, "apt-get", "update"], check=True)
    except subprocess.CalledProcessError:
        raise SystemExit("Die Abhängigkeiten konnten nicht vorbereitet werden. Prüfe sudo und die Paketquellen.") from None

    installed = False
    for package in ("chromium", "chromium-browser"):
        result = subprocess.run([sudo, "apt-get", "install", "-y", package], check=False)
        if result.returncode == 0 and browser_paths()["chromium"]:
            installed = True
            break
    if not installed and not browser_paths()["firefox"]:
        raise SystemExit(
            "Chromium ließ sich über apt nicht installieren. Installiere Chromium oder Firefox mit dem Paketmanager deiner Distribution."
        )


def local_source_directory() -> Path | None:
    candidate = Path(__file__).resolve().parent
    if all((candidate / name).is_file() for name in APP_FILES):
        return candidate
    return None


def read_release_files() -> dict[str, bytes]:
    source = local_source_directory()
    if source:
        return {name: (source / name).read_bytes() for name in APP_FILES}

    try:
        with urllib.request.urlopen(ARCHIVE_URL, timeout=60) as response:
            payload = response.read()
    except (OSError, urllib.error.URLError):
        raise SystemExit(f"Version {VERSION} konnte nicht von GitHub geladen werden.") from None

    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            names = archive.namelist()
            roots = {name.split("/", 1)[0] for name in names if "/" in name}
            if len(roots) != 1:
                raise ValueError("Ungültiges Archiv")
            root = roots.pop()
            return {name: archive.read(f"{root}/{name}") for name in APP_FILES}
    except (OSError, KeyError, zipfile.BadZipFile, ValueError):
        raise SystemExit("Das GitHub-Archiv ist unvollständig oder konnte nicht gelesen werden.") from None


def write_installed_files(files: dict[str, bytes]) -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    APP_DIR.chmod(0o700)
    for name, data in files.items():
        target = APP_DIR / name
        temporary = target.with_suffix(target.suffix + ".new")
        temporary.write_bytes(data)
        temporary.chmod(APP_FILES[name])
        temporary.replace(target)

    UNIT_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    unit = files["twitch-live-browser.service"].decode("utf-8")
    unit = unit.replace("/usr/bin/python3", sys.executable)
    unit_path = UNIT_DIR / "twitch-live-browser.service"
    unit_path.write_text(unit, encoding="utf-8")
    unit_path.chmod(0o644)

    AUTOSTART_DIR.mkdir(parents=True, exist_ok=True)
    launcher = str(APP_DIR / "start-from-desktop.sh").replace("\\", "\\\\").replace('"', '\\"')
    desktop_entry = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Twitch-Live-Monitor\n"
        "Comment=Öffnet Live-Kanäle in eigenen Browserfenstern\n"
        f'Exec="{launcher}"\n'
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n"
    )
    desktop_path = AUTOSTART_DIR / "twitch-live-browser.desktop"
    desktop_path.write_text(desktop_entry, encoding="utf-8")
    desktop_path.chmod(0o644)


def main() -> int:
    require_supported_system()
    details = target_details()
    print(f"Zielgerät: {details['label']} · {details['distro']} · {details['architecture']}")
    if details["model"]:
        print(f"Gerät: {details['model']}")
    install_chromium_if_requested()
    files = read_release_files()
    write_installed_files(files)
    try:
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True, timeout=15)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        print("Hinweis: systemd konnte noch nicht neu geladen werden. Der Assistent versucht es nach dem Speichern erneut.")

    print("Programmdateien sind installiert. Die Zugangsdaten bleiben auf diesem Gerät.")
    print("Der lokale Einrichtungsassistent startet jetzt im Browser.")
    try:
        wizard = subprocess.run([sys.executable, str(APP_DIR / "setup_wizard.py")], check=False)
    except KeyboardInterrupt:
        print("Einrichtung beendet. Starte install.py später erneut, um fortzufahren.")
        return 130
    return wizard.returncode


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("Installation abgebrochen.")
        raise SystemExit(130)
