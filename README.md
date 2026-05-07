# FTP Sync

A lightweight FTP / FTPS folder synchronization GUI for Linux.

Built with Python's standard library only — `tkinter` for the interface,
`ftplib` for the protocol. No PyPI dependencies; the only system package
required is `python3-tk`.

## Features

- **Two-pane file browser** — local on the left, remote (FTP) on the right
- **Synchronization** in either direction (Local → FTP or FTP → Local)
- **Preview before sync** — every operation listed with both local and
  remote sizes / modified dates, color-coded by action, with checkboxes
  so you can deselect individual operations before confirming
- **Sync profiles** — save the FTP connection plus the local and remote
  folder pair, optionally including the password
- **Remote management** — create folders, rename, delete, and upload
  individual files via toolbar buttons, the menubar, or right-click
- **FTPS (TLS)** support
- **Background workers** — the UI never blocks during scans, transfers,
  or remote operations
- **Keyboard shortcuts** — `Ctrl+S` save profile, `Ctrl+P` preview sync,
  `Ctrl+K` toggle connection, `F5` refresh remote, `F2` rename,
  `Delete` delete

## Install

Clone the repo and run the installer:

```bash
git clone https://github.com/IT8055/ftpsync.git
cd ftpsync
./install.sh
```

The installer will:

1. Detect your package manager (`apt` / `dnf` / `pacman` / `zypper` /
   `apk`) and install `python3-tk` if it isn't already present
   (one `sudo` prompt).
2. Copy `ftpsync.py` to `~/.local/share/ftpsync/`.
3. Install icons into `~/.local/share/icons/hicolor/<size>/apps/`.
4. Create a launcher at `~/.local/bin/ftpsync` and a desktop entry at
   `~/.local/share/applications/ftpsync.desktop` so the app appears in
   your applications menu.

Everything except the system Tk package goes into your user home — no
root needed for the app itself.

## Run

From a terminal:

```bash
ftpsync
```

…or look for **FTP Sync** in your applications menu under
*Network / File Transfer*.

## Uninstall

```bash
./uninstall.sh
```

Removes the app files, launcher, desktop entry, and icons. You'll be
asked whether to also delete saved profiles in `~/.config/ftpsync`.
The system `python3-tk` package is left alone.

## How it works

- File comparison uses size and mtime with a 2-second tolerance (covers
  FAT and FTP rounding).
- Listing prefers `MLSD` (RFC 3659, gives reliable UTC mtimes) and
  falls back to `LIST` parsing plus per-file `MDTM` when the server
  doesn't support it.
- Sync operations run on a worker thread; UI updates flow back through
  a queue.
- Profiles live in `~/.config/ftpsync/config.json` (mode `0600`).
  Passwords are stored in plaintext only when **Remember password** is
  ticked.

## Requirements

- Linux (tested on Ubuntu 24.04)
- Python 3.9+
- `python3-tk` (installed automatically by `install.sh`)

## License

MIT — see [LICENSE](LICENSE).
