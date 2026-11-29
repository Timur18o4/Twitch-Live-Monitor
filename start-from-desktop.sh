#!/bin/sh
set -eu

CONFIG_FILE="$HOME/.config/twitch-live-browser/config.env"
HAS_CLIENT_ID=no
HAS_CLIENT_SECRET=no
HAS_USER_TOKEN_PAIR=no
if [ -f "$CONFIG_FILE" ]; then
    if grep -Eq '^TWITCH_CLIENT_ID=[^[:space:]#]+$' "$CONFIG_FILE" && ! grep -Eq '^TWITCH_CLIENT_ID=(replace_with_|hier_eintragen_)' "$CONFIG_FILE"; then
        HAS_CLIENT_ID=yes
    fi
    if grep -Eq '^TWITCH_CLIENT_SECRET=[^[:space:]#]+$' "$CONFIG_FILE" && ! grep -Eq '^TWITCH_CLIENT_SECRET=(replace_with_|hier_eintragen_)' "$CONFIG_FILE"; then
        HAS_CLIENT_SECRET=yes
    fi
    if grep -Eq '^TWITCH_ACCESS_TOKEN=[^[:space:]#]+$' "$CONFIG_FILE" && grep -Eq '^TWITCH_REFRESH_TOKEN=[^[:space:]#]+$' "$CONFIG_FILE"; then
        HAS_USER_TOKEN_PAIR=yes
    fi
fi
if [ "$HAS_CLIENT_ID" != yes ] || { [ "$HAS_CLIENT_SECRET" != yes ] && [ "$HAS_USER_TOKEN_PAIR" != yes ]; }; then
    echo "Twitch-Zugangsdaten sind noch nicht eingerichtet; der Start wird übersprungen."
    exit 0
fi

# Übergibt nur die für das Browserfenster benötigten Sitzungswerte.
set --
[ -n "${DISPLAY:-}" ] && set -- "$@" DISPLAY
[ -n "${WAYLAND_DISPLAY:-}" ] && set -- "$@" WAYLAND_DISPLAY
[ -n "${XAUTHORITY:-}" ] && set -- "$@" XAUTHORITY
[ -n "${DBUS_SESSION_BUS_ADDRESS:-}" ] && set -- "$@" DBUS_SESSION_BUS_ADDRESS
if [ "$#" -gt 0 ]; then
    systemctl --user import-environment "$@" 2>/dev/null || true
fi
systemctl --user restart twitch-live-browser.service
