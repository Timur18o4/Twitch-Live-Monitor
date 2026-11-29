# Twitch-Live-Monitor

Ein kleiner Linux-Dienst, der mehrere Twitch-Kanäle überwacht. Sobald ein ausgewählter Kanal live geht, öffnet der Dienst dafür ein eigenes Browserfenster. Wenn der Kanal offline geht, schließt er das von ihm gestartete Fenster wieder.

Die Einrichtung läuft über eine deutschsprachige Webseite, die nur auf dem Gerät selbst erreichbar ist. Dort wählst du die Twitch-Kanäle aus und hinterlegst die Zugangsdaten deiner Twitch-Anwendung. Zugangsdaten werden nicht an eine Website gesendet.

## Funktionen

- Mehrere Twitch-Kanäle beobachten; pro live gehendem Kanal wird ein eigenes Browserfenster geöffnet.
- Kanäle vor dem Speichern über die Twitch-API auf gültige Logins prüfen.
- Twitch-App-Zugriffstoken automatisch erstellen und bei Bedarf erneuern. Für den Statusabruf sind keine Twitch-Benutzerrechte nötig.
- Chromium-Seite und Videoplayer überwachen. Bei erkannten Lade-, Decoder- oder Wiedergabefehlern versucht der Dienst begrenzt, die Seite oder den Browser neu zu starten.
- Eine eindeutige Twitch-Alters- oder Inhaltsabfrage wie „Ich bin 18 oder älter“ kann bestätigt werden. Eine persönliche Altersverifizierung, Anmeldung oder Ausweisprüfung wird nicht ausgefüllt oder umgangen.
- Dienststart bei der grafischen Anmeldung und lokaler systemd-Benutzerdienst.
- Keine Python-Pakete von Drittanbietern erforderlich.

Jeder gleichzeitig live befindliche Kanal verbraucht zusätzliche Browser-, Speicher- und Grafikressourcen. Auf einem Raspberry Pi solltest du nur die Kanäle eintragen, die du tatsächlich gleichzeitig ansehen möchtest. Maximal 20 Kanäle können konfiguriert werden.

## Unterstützte Geräte

- Raspberry Pi OS **mit Desktop und grafischer Sitzung** (empfohlen)
- Debian oder Ubuntu **mit Desktop und systemd**
- Andere Linux-Desktops mit systemd: experimentell

Benötigt werden Python 3.10 oder neuer, systemd, eine grafische Benutzersitzung und ein Browser. Chromium wird empfohlen, weil nur damit die automatische Playerprüfung funktioniert. Firefox kann die Kanalseite öffnen, bietet diesem Dienst aber keine Playerprüfung. Falls kein Browser gefunden wird, kann der Installer Chromium auf Debian-/Ubuntu-Systemen über `apt` installieren lassen.

Windows, macOS und reine Serverinstallationen ohne grafische Sitzung werden nicht unterstützt. Installiert wird immer auf dem Gerät, auf dem du den Installer ausführst; eine Ferninstallation auf einem anderen Rechner ist nicht Teil dieses Pakets.

## Twitch-Anwendung anlegen

1. Öffne die [Twitch Developer Console](https://dev.twitch.tv/console/apps) und erstelle eine Anwendung vom Typ **Confidential**.
2. Notiere **Client ID** und **Client Secret**.
3. Trage beide Werte im lokalen Einrichtungsassistenten ein.

Der Dienst verwendet den OAuth-Client-Credentials-Ablauf, um auf dem Gerät selbst ein App-Zugriffstoken für Twitch-API-Anfragen zu erzeugen. Es wird keine interaktive Anmeldung und kein Benutzer-Token benötigt. Gib dein Client Secret nur auf dem Gerät ein, auf dem der Dienst laufen soll.

## Schnellinstallation auf dem Zielgerät

Öffne auf dem Raspberry Pi oder Linux-Desktop ein Terminal in der grafischen Sitzung und führe diesen Befehl mit Python 3 aus:

```sh
python3 -c 'import urllib.request; code=urllib.request.urlopen("https://raw.githubusercontent.com/Timur18o4/Twitch-Live-Monitor/v1.0.0/install.py", timeout=30).read(); path="/tmp/twitch-live-monitor-install.py"; exec(compile(code, path, "exec"), {"__name__": "__main__", "__file__": path})'
```

Der Installer lädt die Programmdateien des festgelegten Releases von GitHub, prüft die Linux-, Python- und systemd-Voraussetzungen und bietet bei Bedarf die Chromium-Installation an. Danach öffnet sich der lokale Einrichtungsassistent im Browser. Der Dienst startet nach erfolgreicher Einrichtung sofort und bei künftigen Anmeldungen an der grafischen Oberfläche automatisch.

Die Installation kann auch aus einem geklonten Repository gestartet werden:

```sh
python3 install.py
```

Oder über den Shell-Aufruf:

```sh
./install.sh
```

## Einrichtungsassistent erneut öffnen

Um Kanäle oder Zugangsdaten später zu ändern, starte den lokalen Assistenten in einer grafischen Sitzung:

```sh
python3 ~/.local/share/twitch-live-browser/setup_wizard.py
```

Der Einrichtungsserver bindet nur an `127.0.0.1` und beendet sich nach dem Speichern. Die Konfiguration liegt unter `~/.config/twitch-live-browser/config.env`; der Ordner ist nur für deinen Benutzer zugänglich. Das Secret wird im Browser nicht wieder angezeigt. Wenn du das Secret-Feld leer lässt, bleibt ein bereits gespeichertes Secret erhalten.

## Dienst verwalten

Status anzeigen:

```sh
systemctl --user status twitch-live-browser.service
```

Protokoll verfolgen:

```sh
journalctl --user -u twitch-live-browser.service -f
```

Dienst anhalten:

```sh
systemctl --user stop twitch-live-browser.service
```

Dienst starten:

```sh
systemctl --user start twitch-live-browser.service
```

## Manuelle Konfiguration

Die Beispieldatei `config.env.example` enthält keine persönlichen Kanäle oder Zugangsdaten. Die wichtigsten Werte sind:

- `TWITCH_CLIENT_ID`: Client ID der Twitch-Anwendung
- `TWITCH_CLIENT_SECRET`: Client Secret der vertraulichen Twitch-Anwendung
- `TWITCH_CHANNELS`: durch Kommas getrennte Twitch-Logins
- `CHECK_INTERVAL_SECONDS`: Prüfintervall in Sekunden; Standard ist 15, Mindestwert 10

Der Einrichtungsassistent ist der empfohlene Weg, weil er die Twitch-Verbindung und alle Kanalnamen vor dem Speichern prüft.

## Deinstallation

Im geklonten Repository:

```sh
./uninstall.sh
```

Der Dienst und die Programmdateien werden entfernt. Konfiguration, Zugangsdaten und Browserprofile bleiben erhalten. Sie können anschließend manuell gelöscht werden, falls du sie nicht behalten möchtest.

## Datenschutz und Sicherheit

- Client Secret bleibt lokal in `~/.config/twitch-live-browser/config.env` und wird mit Dateirechten `0600` gespeichert.
- Der Webassistent hört ausschließlich auf `127.0.0.1`; er ist nicht im lokalen Netzwerk oder im Internet erreichbar.
- Der Monitor speichert das App-Zugriffstoken nicht dauerhaft.
- Zugangsdaten, Tokens und persönliche Kanalauswahl gehören nicht in GitHub. Die lokale Datei `config.env` ist in `.gitignore` eingetragen.
