#!/usr/bin/env bash
# ftpsync installer for Linux.
#
# Installs:
#   - The Tk system dependency (python3-tk / python3-tkinter / tk) via the
#     detected package manager.
#   - The app to ~/.local/share/ftpsync
#   - A launcher at ~/.local/bin/ftpsync
#   - A desktop entry at ~/.local/share/applications/ftpsync.desktop
#
# All app files install to user-local locations (no root needed for them).
# Sudo is only used when installing the system Tk package.
#
# Usage: ./install.sh

set -euo pipefail

APP_NAME="ftpsync"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

PREFIX="${HOME}/.local"
APP_DIR="${PREFIX}/share/${APP_NAME}"
BIN_DIR="${PREFIX}/bin"
DESKTOP_DIR="${PREFIX}/share/applications"
ICONS_BASE="${PREFIX}/share/icons/hicolor"
LAUNCHER="${BIN_DIR}/${APP_NAME}"
DESKTOP_FILE="${DESKTOP_DIR}/${APP_NAME}.desktop"
ICON_SIZES=(16 22 24 32 48 64 128 256 512)

step() { printf "\n==> %s\n" "$*"; }
info() { printf "    %s\n" "$*"; }
warn() { printf "    WARNING: %s\n" "$*" >&2; }
fail() { printf "    ERROR: %s\n" "$*" >&2; exit 1; }

step "ftpsync installer (v0.1.0)"

# --- Sanity checks --------------------------------------------------------

[[ "$(uname -s)" == "Linux" ]] || warn "Not running on Linux. Continuing anyway."

if ! command -v python3 >/dev/null 2>&1; then
    fail "python3 is not installed. Install Python 3.9+ and rerun."
fi

PY_VER="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
info "Found python3 version ${PY_VER}"

[[ -f "${SCRIPT_DIR}/ftpsync.py" ]] || fail "ftpsync.py not found next to install.sh"

# --- 1. Tk system dependency ---------------------------------------------

step "Checking for tkinter"
if python3 -c "import tkinter" 2>/dev/null; then
    info "tkinter is available."
else
    info "tkinter is missing — it ships as a separate system package."
    if command -v apt-get >/dev/null 2>&1; then
        PKG="python3-tk"; INSTALL_CMD="sudo apt-get update && sudo apt-get install -y python3-tk"
    elif command -v dnf >/dev/null 2>&1; then
        PKG="python3-tkinter"; INSTALL_CMD="sudo dnf install -y python3-tkinter"
    elif command -v yum >/dev/null 2>&1; then
        PKG="python3-tkinter"; INSTALL_CMD="sudo yum install -y python3-tkinter"
    elif command -v pacman >/dev/null 2>&1; then
        PKG="tk"; INSTALL_CMD="sudo pacman -S --needed --noconfirm tk"
    elif command -v zypper >/dev/null 2>&1; then
        PKG="python3-tk"; INSTALL_CMD="sudo zypper --non-interactive install python3-tk"
    elif command -v apk >/dev/null 2>&1; then
        PKG="python3-tkinter"; INSTALL_CMD="sudo apk add python3-tkinter"
    else
        fail "Could not detect your package manager. Install Python Tk bindings manually, then rerun."
    fi
    info "About to run: ${INSTALL_CMD}"
    read -r -p "    Proceed? [Y/n] " ans
    case "${ans:-Y}" in
        n|N|no|NO) fail "Aborted. tkinter is required." ;;
    esac
    bash -c "${INSTALL_CMD}"
    if ! python3 -c "import tkinter" 2>/dev/null; then
        fail "tkinter is still not importable after installing ${PKG}."
    fi
    info "tkinter installed."
fi

# --- 2. Install app files ------------------------------------------------

step "Installing app files"
mkdir -p "${APP_DIR}" "${BIN_DIR}" "${DESKTOP_DIR}"
install -m 0644 "${SCRIPT_DIR}/ftpsync.py" "${APP_DIR}/ftpsync.py"
info "Copied ftpsync.py to ${APP_DIR}"

# --- 2b. Install icons into the freedesktop hicolor theme ---------------

step "Installing icons (freedesktop hicolor theme)"
icon_count=0
for sz in "${ICON_SIZES[@]}"; do
    src="${SCRIPT_DIR}/icons/ftpsync-${sz}.png"
    if [[ -f "${src}" ]]; then
        dst_dir="${ICONS_BASE}/${sz}x${sz}/apps"
        mkdir -p "${dst_dir}"
        install -m 0644 "${src}" "${dst_dir}/${APP_NAME}.png"
        icon_count=$((icon_count + 1))
    fi
done
if (( icon_count > 0 )); then
    info "Installed ${icon_count} icon size(s) to ${ICONS_BASE}"
    if command -v gtk-update-icon-cache >/dev/null 2>&1; then
        gtk-update-icon-cache --quiet "${ICONS_BASE}" 2>/dev/null || true
    fi
else
    warn "No icons found in ${SCRIPT_DIR}/icons/. Run 'python3 gen_icons.py' first."
fi

# --- 3. Launcher ---------------------------------------------------------

step "Creating launcher"
cat > "${LAUNCHER}" <<EOF
#!/usr/bin/env bash
# Auto-generated launcher for ftpsync. Do not edit.
exec python3 "${APP_DIR}/ftpsync.py" "\$@"
EOF
chmod +x "${LAUNCHER}"
info "Wrote ${LAUNCHER}"

# --- 4. Desktop entry ----------------------------------------------------

step "Creating desktop entry"
cat > "${DESKTOP_FILE}" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=FTP Sync
GenericName=FTP Folder Synchronizer
Comment=Synchronize a local folder with an FTP server
Exec=${LAUNCHER}
Icon=${APP_NAME}
Terminal=false
StartupNotify=true
StartupWMClass=FtpSync
Categories=Network;FileTransfer;Utility;
Keywords=ftp;ftps;sync;synchronize;backup;
EOF
chmod 0644 "${DESKTOP_FILE}"
info "Wrote ${DESKTOP_FILE}"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "${DESKTOP_DIR}" >/dev/null 2>&1 || true
fi

# --- 5. PATH check -------------------------------------------------------

case ":${PATH}:" in
    *":${BIN_DIR}:"*) ;;
    *)
        warn "${BIN_DIR} is not in your PATH."
        info "Add it by appending this line to your ~/.bashrc or ~/.profile:"
        info "    export PATH=\"\$HOME/.local/bin:\$PATH\""
        info "Then open a new terminal."
        ;;
esac

step "Done"
info "Run with:  ftpsync"
info "Or find 'FTP Sync' in your applications menu."
info "Uninstall: ./uninstall.sh"
