#!/usr/bin/env bash
# Removes ftpsync app files, launcher, and desktop entry.
# Leaves user config (~/.config/ftpsync) and the system Tk package alone.

set -euo pipefail

APP_NAME="ftpsync"
PREFIX="${HOME}/.local"
APP_DIR="${PREFIX}/share/${APP_NAME}"
LAUNCHER="${PREFIX}/bin/${APP_NAME}"
DESKTOP_FILE="${PREFIX}/share/applications/${APP_NAME}.desktop"
ICONS_BASE="${PREFIX}/share/icons/hicolor"
CONFIG_DIR="${HOME}/.config/${APP_NAME}"
ICON_SIZES=(16 22 24 32 48 64 128 256 512)

removed=0
remove_if_exists() {
    if [[ -e "$1" ]]; then
        rm -rf -- "$1"
        echo "  removed: $1"
        removed=$((removed + 1))
    fi
}

echo "==> Uninstalling ${APP_NAME}"
remove_if_exists "${APP_DIR}"
remove_if_exists "${LAUNCHER}"
remove_if_exists "${DESKTOP_FILE}"
for sz in "${ICON_SIZES[@]}"; do
    remove_if_exists "${ICONS_BASE}/${sz}x${sz}/apps/${APP_NAME}.png"
done

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "${PREFIX}/share/applications" >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache --quiet "${ICONS_BASE}" 2>/dev/null || true
fi

if [[ ${removed} -eq 0 ]]; then
    echo "  nothing to remove."
fi

if [[ -d "${CONFIG_DIR}" ]]; then
    echo
    echo "Config directory still present at: ${CONFIG_DIR}"
    read -r -p "Remove saved profiles too? [y/N] " ans
    case "${ans:-N}" in
        y|Y|yes|YES) rm -rf -- "${CONFIG_DIR}" && echo "  removed: ${CONFIG_DIR}" ;;
        *) echo "  kept: ${CONFIG_DIR}" ;;
    esac
fi

echo "==> Done."
