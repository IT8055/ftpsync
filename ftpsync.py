#!/usr/bin/env python3
"""FTP Sync - synchronize a local folder with an FTP folder.

Stdlib only: tkinter, ftplib. Runs on Linux (and anywhere Python 3 + Tk is available).
"""
from __future__ import annotations

import ftplib
import json
import os
import queue
import shutil
import threading
import tkinter as tk
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Callable, Optional

__version__ = "0.2.0"

CONFIG_DIR = Path.home() / ".config" / "ftpsync"
CONFIG_PATH = CONFIG_DIR / "config.json"
MTIME_TOLERANCE_SEC = 2.0


# --------------------------------------------------------------------------
# FTP backend
# --------------------------------------------------------------------------

@dataclass
class Entry:
    name: str
    is_dir: bool
    size: int
    mtime: float  # unix timestamp, 0 if unknown


class FTPClient:
    def __init__(self):
        self.ftp: Optional[ftplib.FTP] = None
        self._has_mlsd: Optional[bool] = None
        self._lock = threading.Lock()

    def _conn(self) -> ftplib.FTP:
        if self.ftp is None:
            raise RuntimeError("Not connected")
        return self.ftp

    def connect(self, host: str, port: int, user: str, password: str, use_tls: bool):
        self.disconnect()
        if use_tls:
            tls = ftplib.FTP_TLS()
            tls.connect(host, port, timeout=30)
            tls.login(user, password)
            tls.prot_p()
            tls.set_pasv(True)
            self.ftp = tls
        else:
            plain = ftplib.FTP()
            plain.connect(host, port, timeout=30)
            plain.login(user, password)
            plain.set_pasv(True)
            self.ftp = plain
        self._has_mlsd = None

    def disconnect(self):
        if self.ftp is not None:
            try:
                self.ftp.quit()
            except Exception:
                try:
                    self.ftp.close()
                except Exception:
                    pass
            self.ftp = None

    def is_connected(self) -> bool:
        return self.ftp is not None

    def pwd(self) -> str:
        return self._conn().pwd()

    def welcome(self) -> str:
        return (self._conn().getwelcome() or "").strip()

    def _check_mlsd(self):
        if self._has_mlsd is not None:
            return
        try:
            feats = self._conn().sendcmd("FEAT")
            self._has_mlsd = "MLSD" in feats.upper()
        except Exception:
            self._has_mlsd = False

    def listdir(self, path: str) -> list[Entry]:
        with self._lock:
            self._check_mlsd()
            ftp = self._conn()
            entries: list[Entry] = []
            if self._has_mlsd:
                try:
                    for name, facts in ftp.mlsd(path, ["type", "size", "modify"]):
                        if name in (".", ".."):
                            continue
                        typ = facts.get("type", "")
                        if typ in ("cdir", "pdir"):
                            continue
                        is_dir = typ == "dir"
                        size = int(facts.get("size", 0) or 0)
                        mtime = parse_ftp_time(facts.get("modify", ""))
                        entries.append(Entry(name, is_dir, size, mtime))
                    return entries
                except ftplib.error_perm:
                    self._has_mlsd = False
            # LIST fallback
            lines: list[str] = []
            ftp.cwd(path)
            ftp.retrlines("LIST", lines.append)
            for ln in lines:
                e = parse_list_line(ln)
                if e is not None:
                    entries.append(e)
            return entries

    def mtime(self, path: str) -> float:
        with self._lock:
            try:
                resp = self._conn().sendcmd(f"MDTM {path}")
                ts = resp.split(" ", 1)[1].strip() if " " in resp else resp.strip()
                return parse_ftp_time(ts)
            except Exception:
                return 0.0

    def size(self, path: str) -> int:
        with self._lock:
            try:
                return self._conn().size(path) or 0
            except Exception:
                return 0

    def upload(self, local: Path, remote: str):
        with self._lock:
            ftp = self._conn()
            with open(local, "rb") as f:
                ftp.storbinary(f"STOR {remote}", f, blocksize=65536)

    def download(self, remote: str, local: Path):
        local.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            ftp = self._conn()
            with open(local, "wb") as f:
                ftp.retrbinary(f"RETR {remote}", f.write, blocksize=65536)

    def ensure_remote_dir(self, remote: str):
        with self._lock:
            if not remote or remote == "/":
                return
            ftp = self._conn()
            parts = [p for p in remote.split("/") if p]
            cur = ""
            for p in parts:
                cur += "/" + p
                try:
                    ftp.cwd(cur)
                except ftplib.error_perm:
                    try:
                        ftp.mkd(cur)
                    except ftplib.error_perm:
                        try:
                            ftp.cwd(cur)
                        except ftplib.error_perm:
                            raise

    def remove_file(self, remote: str):
        with self._lock:
            self._conn().delete(remote)

    def remove_dir(self, remote: str):
        with self._lock:
            self._conn().rmd(remote)

    def remove_tree(self, remote: str):
        """Recursively delete a remote directory."""
        try:
            entries = self.listdir(remote)
        except Exception:
            entries = []
        for e in entries:
            child = remote.rstrip("/") + "/" + e.name if remote != "/" else "/" + e.name
            if e.is_dir:
                self.remove_tree(child)
            else:
                self.remove_file(child)
        self.remove_dir(remote)

    def rename(self, src: str, dst: str):
        with self._lock:
            self._conn().rename(src, dst)


def parse_ftp_time(s: str) -> float:
    """Parse YYYYMMDDHHMMSS[.fff] (UTC, per RFC 3659) to unix timestamp."""
    if not s:
        return 0.0
    s = s.strip()
    if "." in s:
        s = s.split(".", 1)[0]
    s = s[:14]
    if len(s) != 14 or not s.isdigit():
        return 0.0
    try:
        return datetime.strptime(s, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return 0.0


def parse_list_line(line: str) -> Optional[Entry]:
    parts = line.split(None, 8)
    if len(parts) < 9:
        return None
    perms = parts[0]
    if perms.startswith("d"):
        is_dir = True
    elif perms[0] in "-l":
        is_dir = False
    else:
        return None
    try:
        size = int(parts[4])
    except ValueError:
        size = 0
    name = parts[8]
    if name in (".", "..") or name.startswith(". ") or name.startswith(".. "):
        return None
    if " -> " in name:
        name = name.split(" -> ", 1)[0]
    return Entry(name, is_dir, size, 0.0)


# --------------------------------------------------------------------------
# Diff engine
# --------------------------------------------------------------------------

@dataclass
class FileInfo:
    relpath: str
    is_dir: bool
    size: int
    mtime: float


@dataclass
class SyncOp:
    action: str  # upload | download | delete-remote | delete-local | mkdir-remote | mkdir-local
    relpath: str
    is_dir: bool
    size: int
    reason: str  # new | size-differs | newer | extraneous


def walk_local(root: Path) -> dict[str, FileInfo]:
    out: dict[str, FileInfo] = {}
    if not root.exists():
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        d = Path(dirpath)
        for name in dirnames:
            full = d / name
            try:
                st = full.stat()
            except OSError:
                continue
            rel = str(full.relative_to(root)).replace(os.sep, "/")
            out[rel] = FileInfo(rel, True, 0, st.st_mtime)
        for name in filenames:
            full = d / name
            try:
                st = full.stat()
            except OSError:
                continue
            rel = str(full.relative_to(root)).replace(os.sep, "/")
            out[rel] = FileInfo(rel, False, st.st_size, st.st_mtime)
    return out


def walk_remote(client: FTPClient, root: str,
                progress: Optional[Callable[[str], None]] = None) -> dict[str, FileInfo]:
    out: dict[str, FileInfo] = {}
    stack = [("", root.rstrip("/") or "/")]
    while stack:
        rel_prefix, abs_path = stack.pop()
        if progress:
            progress(abs_path)
        try:
            entries = client.listdir(abs_path)
        except ftplib.error_perm:
            continue
        for e in entries:
            rel = (rel_prefix + "/" + e.name).lstrip("/") if rel_prefix else e.name
            child_abs = (abs_path.rstrip("/") + "/" + e.name) if abs_path != "/" else "/" + e.name
            if e.is_dir:
                out[rel] = FileInfo(rel, True, 0, e.mtime)
                stack.append((rel, child_abs))
            else:
                mtime = e.mtime
                if mtime == 0.0:
                    mtime = client.mtime(child_abs)
                out[rel] = FileInfo(rel, False, e.size, mtime)
    return out


def compute_diff(local: dict[str, FileInfo],
                 remote: dict[str, FileInfo],
                 direction: str,
                 delete_extraneous: bool) -> list[SyncOp]:
    if direction == "local->remote":
        src, dst = local, remote
        copy_op, mkdir_op, delete_op = "upload", "mkdir-remote", "delete-remote"
    else:
        src, dst = remote, local
        copy_op, mkdir_op, delete_op = "download", "mkdir-local", "delete-local"

    ops: list[SyncOp] = []
    for rel in sorted(src.keys(), key=lambda r: r.count("/")):
        info = src[rel]
        if not info.is_dir:
            continue
        d = dst.get(rel)
        if d is None or not d.is_dir:
            ops.append(SyncOp(mkdir_op, rel, True, 0, "new"))

    for rel in sorted(src.keys()):
        info = src[rel]
        if info.is_dir:
            continue
        d = dst.get(rel)
        if d is None or d.is_dir:
            ops.append(SyncOp(copy_op, rel, False, info.size, "new"))
            continue
        if d.size != info.size:
            ops.append(SyncOp(copy_op, rel, False, info.size, "size-differs"))
        elif info.mtime > 0 and d.mtime > 0 and (info.mtime - d.mtime) > MTIME_TOLERANCE_SEC:
            ops.append(SyncOp(copy_op, rel, False, info.size, "newer"))

    if delete_extraneous:
        ex_files = [r for r, i in dst.items() if r not in src and not i.is_dir]
        ex_dirs = [r for r, i in dst.items() if r not in src and i.is_dir]
        for rel in sorted(ex_files, key=lambda r: (-r.count("/"), r)):
            ops.append(SyncOp(delete_op, rel, False, 0, "extraneous"))
        for rel in sorted(ex_dirs, key=lambda r: (-r.count("/"), r)):
            ops.append(SyncOp(delete_op, rel, True, 0, "extraneous"))

    return ops


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

def load_config() -> dict:
    if not CONFIG_PATH.exists():
        return {"profiles": {}, "last_profile": None}
    try:
        return json.loads(CONFIG_PATH.read_text())
    except Exception:
        return {"profiles": {}, "last_profile": None}


def save_config(cfg: dict):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2))
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass


# --------------------------------------------------------------------------
# GUI helpers
# --------------------------------------------------------------------------

def fmt_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    for unit in ("KB", "MB", "GB", "TB"):
        n_f = n / 1024
        if n_f < 1024:
            return f"{n_f:.1f} {unit}"
        n = int(n_f)
    return f"{n} PB"


def fmt_mtime(ts: float) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def fmt_side(info: Optional[FileInfo]) -> str:
    if info is None:
        return "—"
    if info.is_dir:
        return "(folder)"
    parts = []
    if info.size:
        parts.append(fmt_size(info.size))
    if info.mtime:
        parts.append(fmt_mtime(info.mtime))
    return " · ".join(parts) if parts else "(file)"


def join_remote(base: str, name: str) -> str:
    if base.endswith("/"):
        return base + name
    return base + "/" + name


def parent_remote(path: str) -> str:
    if path in ("", "/"):
        return "/"
    p = path.rstrip("/")
    idx = p.rfind("/")
    if idx <= 0:
        return "/"
    return p[:idx]


# --------------------------------------------------------------------------
# Theme / styling
# --------------------------------------------------------------------------

# Subtle palette used for accents and row tagging.
PALETTE = {
    "bg":         "#f4f5f7",
    "panel":      "#ffffff",
    "border":     "#d8dbe0",
    "text":       "#1f2328",
    "muted":      "#6b7280",
    "accent":     "#2563eb",
    "accent_fg":  "#ffffff",
    "ok":         "#16a34a",
    "warn":       "#b45309",
    "err":        "#b91c1c",
    "row_upload":   "#eaf6ec",
    "row_download": "#eaf1fb",
    "row_delete":   "#fdecec",
    "row_mkdir":    "#f1eefa",
}


def apply_theme(root: tk.Tk):
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    root.configure(background=PALETTE["bg"])

    style.configure(".", background=PALETTE["bg"], foreground=PALETTE["text"],
                    font=("TkDefaultFont", 10))
    style.configure("TFrame", background=PALETTE["bg"])
    style.configure("TLabel", background=PALETTE["bg"], foreground=PALETTE["text"])
    style.configure("Muted.TLabel", background=PALETTE["bg"], foreground=PALETTE["muted"])
    style.configure("Section.TLabel", font=("TkDefaultFont", 10, "bold"),
                    foreground=PALETTE["text"])

    style.configure("TLabelframe", background=PALETTE["bg"], padding=8,
                    bordercolor=PALETTE["border"])
    style.configure("TLabelframe.Label", background=PALETTE["bg"],
                    foreground=PALETTE["text"], font=("TkDefaultFont", 10, "bold"))

    style.configure("TButton", padding=(10, 4))
    style.configure("Accent.TButton",
                    background=PALETTE["accent"], foreground=PALETTE["accent_fg"],
                    bordercolor=PALETTE["accent"], padding=(14, 6))
    style.map("Accent.TButton",
              background=[("active", "#1d4ed8"), ("disabled", "#9bb1e6")])

    style.configure("TEntry", padding=4, fieldbackground=PALETTE["panel"])
    style.configure("TCombobox", padding=4, fieldbackground=PALETTE["panel"])
    style.configure("TCheckbutton", background=PALETTE["bg"])
    style.configure("TRadiobutton", background=PALETTE["bg"])

    style.configure("Treeview", background=PALETTE["panel"],
                    fieldbackground=PALETTE["panel"],
                    foreground=PALETTE["text"], rowheight=24, borderwidth=0)
    style.configure("Treeview.Heading", font=("TkDefaultFont", 10, "bold"),
                    padding=(6, 4))
    style.map("Treeview", background=[("selected", "#cfe0ff")],
              foreground=[("selected", PALETTE["text"])])

    style.configure("Status.TFrame", background=PALETTE["panel"])
    style.configure("Status.TLabel", background=PALETTE["panel"],
                    foreground=PALETTE["muted"])
    style.configure("StatusOK.TLabel", background=PALETTE["panel"],
                    foreground=PALETTE["ok"], font=("TkDefaultFont", 10, "bold"))
    style.configure("StatusErr.TLabel", background=PALETTE["panel"],
                    foreground=PALETTE["err"], font=("TkDefaultFont", 10, "bold"))


# --------------------------------------------------------------------------
# Preview / confirmation dialog
# --------------------------------------------------------------------------

class PreviewDialog(tk.Toplevel):
    def __init__(self, parent: tk.Tk, ops: list[SyncOp], direction: str,
                 local_root: str, remote_root: str,
                 local_map: dict[str, FileInfo],
                 remote_map: dict[str, FileInfo]):
        super().__init__(parent)
        self.title("Confirm Sync")
        self.transient(parent)
        self.grab_set()
        self.geometry("1100x640")
        self.minsize(900, 480)
        self.configure(background=PALETTE["bg"])
        self.ops = ops
        self.confirmed_ops: Optional[list[SyncOp]] = None

        # ---- Header --------------------------------------------------
        header = ttk.Frame(self, padding=(14, 12))
        header.pack(fill="x")
        ttk.Label(header, text=f"Direction:  {direction}",
                  style="Section.TLabel").grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(header, text="Local:",  style="Muted.TLabel"
                  ).grid(row=1, column=0, sticky="w", pady=(4, 0))
        ttk.Label(header, text=local_root).grid(row=1, column=1, sticky="w", padx=(8, 0), pady=(4, 0))
        ttk.Label(header, text="Remote:", style="Muted.TLabel"
                  ).grid(row=2, column=0, sticky="w")
        ttk.Label(header, text=remote_root).grid(row=2, column=1, sticky="w", padx=(8, 0))

        counts = self._action_counts(ops)
        summary = f"{len(ops)} operation(s)"
        if counts:
            summary += "  —  " + ", ".join(f"{k}: {v}" for k, v in counts.items())
        ttk.Label(header, text=summary, style="Muted.TLabel"
                  ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(8, 0))

        ttk.Separator(self, orient="horizontal").pack(fill="x")

        # ---- Op tree -------------------------------------------------
        body = ttk.Frame(self, padding=(14, 8))
        body.pack(fill="both", expand=True)
        cols = ("action", "path", "local", "remote", "reason")
        self.tree = ttk.Treeview(body, columns=cols, show="tree headings",
                                 selectmode="extended")
        self.tree.heading("#0", text="")
        self.tree.heading("action", text="Action")
        self.tree.heading("path", text="Path")
        self.tree.heading("local", text="Local (size · modified)")
        self.tree.heading("remote", text="Remote (size · modified)")
        self.tree.heading("reason", text="Reason")
        self.tree.column("#0", width=42, anchor="center", stretch=False)
        self.tree.column("action", width=120, stretch=False)
        self.tree.column("path", width=320)
        self.tree.column("local", width=200, stretch=False)
        self.tree.column("remote", width=200, stretch=False)
        self.tree.column("reason", width=110, stretch=False)
        for tag, color in (("upload", PALETTE["row_upload"]),
                           ("download", PALETTE["row_download"]),
                           ("delete", PALETTE["row_delete"]),
                           ("mkdir", PALETTE["row_mkdir"])):
            self.tree.tag_configure(tag, background=color)
        vsb = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        ACTION_LABELS = {
            "upload": "↑ Upload",
            "download": "↓ Download",
            "delete-remote": "✕ Delete remote",
            "delete-local": "✕ Delete local",
            "mkdir-remote": "+ Mkdir remote",
            "mkdir-local": "+ Mkdir local",
        }
        self._checked: dict[str, bool] = {}
        for i, op in enumerate(ops):
            iid = f"op{i}"
            local_info = local_map.get(op.relpath)
            remote_info = remote_map.get(op.relpath)
            tag = ("upload" if op.action == "upload" else
                   "download" if op.action == "download" else
                   "delete" if op.action.startswith("delete") else
                   "mkdir")
            self.tree.insert("", "end", iid=iid, text="☑",
                             values=(ACTION_LABELS.get(op.action, op.action),
                                     op.relpath,
                                     fmt_side(local_info),
                                     fmt_side(remote_info),
                                     op.reason),
                             tags=(tag,))
            self._checked[iid] = True
        self.tree.bind("<Button-1>", self._on_click)
        self.tree.bind("<space>", self._on_space)

        if not ops:
            ttk.Label(self, text="Nothing to do — folders are already in sync.",
                      style="Muted.TLabel").pack(pady=4)

        # ---- Buttons -------------------------------------------------
        ttk.Separator(self, orient="horizontal").pack(fill="x")
        btns = ttk.Frame(self, padding=(14, 10))
        btns.pack(fill="x")
        ttk.Button(btns, text="Check All", command=self._check_all).pack(side="left")
        ttk.Button(btns, text="Uncheck All", command=self._uncheck_all
                   ).pack(side="left", padx=4)
        ttk.Button(btns, text="Toggle Selected", command=self._toggle_selected
                   ).pack(side="left")
        confirm_btn = ttk.Button(btns, text="Confirm and Sync",
                                 style="Accent.TButton", command=self._confirm)
        confirm_btn.pack(side="right", padx=(4, 0))
        if not ops:
            confirm_btn.config(state="disabled")
        ttk.Button(btns, text="Cancel", command=self._cancel).pack(side="right")

        self.bind("<Escape>", lambda _e: self._cancel())

    @staticmethod
    def _action_counts(ops: list[SyncOp]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for op in ops:
            counts[op.action] = counts.get(op.action, 0) + 1
        return counts

    def _toggle(self, iid: str):
        self._checked[iid] = not self._checked[iid]
        self.tree.item(iid, text="☑" if self._checked[iid] else "☐")

    def _on_click(self, event):
        region = self.tree.identify("region", event.x, event.y)
        if region != "tree":
            return
        iid = self.tree.identify_row(event.y)
        if iid:
            self._toggle(iid)

    def _on_space(self, _event):
        for iid in self.tree.selection():
            self._toggle(iid)

    def _check_all(self):
        for iid in self._checked:
            self._checked[iid] = True
            self.tree.item(iid, text="☑")

    def _uncheck_all(self):
        for iid in self._checked:
            self._checked[iid] = False
            self.tree.item(iid, text="☐")

    def _toggle_selected(self):
        for iid in self.tree.selection():
            self._toggle(iid)

    def _confirm(self):
        self.confirmed_ops = [op for i, op in enumerate(self.ops)
                              if self._checked[f"op{i}"]]
        if not self.confirmed_ops:
            if not messagebox.askyesno("Nothing selected",
                                       "No operations selected. Close anyway?",
                                       parent=self):
                return
        self.destroy()

    def _cancel(self):
        self.confirmed_ops = None
        self.destroy()


# --------------------------------------------------------------------------
# Progress dialog
# --------------------------------------------------------------------------

class SyncProgressDialog(tk.Toplevel):
    def __init__(self, parent: tk.Tk, total: int):
        super().__init__(parent)
        self.title("Synchronizing")
        self.transient(parent)
        self.grab_set()
        self.geometry("620x190")
        self.resizable(False, False)
        self.configure(background=PALETTE["bg"])
        self.cancelled = False

        frm = ttk.Frame(self, padding=14)
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text="Sync in progress",
                  style="Section.TLabel").pack(anchor="w")
        self.label = ttk.Label(frm, text="Starting...", style="Muted.TLabel")
        self.label.pack(anchor="w", pady=(2, 8))
        self.bar = ttk.Progressbar(frm, length=580, mode="determinate", maximum=total)
        self.bar.pack(fill="x")
        self.count_label = ttk.Label(frm, text=f"0 / {total}", style="Muted.TLabel")
        self.count_label.pack(anchor="w", pady=(6, 0))
        btn = ttk.Frame(frm)
        btn.pack(fill="x", pady=(10, 0))
        self.cancel_btn = ttk.Button(btn, text="Cancel", command=self._cancel)
        self.cancel_btn.pack(side="right")
        self.protocol("WM_DELETE_WINDOW", self._cancel)

    def _cancel(self):
        self.cancelled = True
        self.cancel_btn.config(state="disabled", text="Cancelling...")

    def update_progress(self, done: int, total: int, label: str):
        self.bar["value"] = done
        self.count_label.config(text=f"{done} / {total}")
        self.label.config(text=label)

    def finish(self):
        self.grab_release()
        self.destroy()


# --------------------------------------------------------------------------
# Main App
# --------------------------------------------------------------------------

class App(tk.Tk):
    def __init__(self):
        # className becomes the WM_CLASS, which matches StartupWMClass in the
        # .desktop entry so the desktop environment groups the running window
        # under the launcher icon (correct icon in the dock / taskbar).
        super().__init__(className="FtpSync")
        self.title(f"FTP Sync {__version__}")
        self.geometry("1240x780")
        self.minsize(960, 620)
        apply_theme(self)

        self.client = FTPClient()
        self.cfg = load_config()

        self.profile_var = tk.StringVar()
        self.host = tk.StringVar()
        self.port = tk.StringVar(value="21")
        self.user = tk.StringVar()
        self.password = tk.StringVar()
        self.use_tls = tk.BooleanVar(value=False)
        self.save_password = tk.BooleanVar(value=False)
        self.local_path = tk.StringVar(value=str(Path.home()))
        self.remote_path = tk.StringVar(value="/")
        self.direction = tk.StringVar(value="local->remote")
        self.delete_extraneous = tk.BooleanVar(value=False)
        self.status = tk.StringVar(value="Not connected")

        self._ui_q: queue.Queue = queue.Queue()
        self._set_window_icon()
        self._build_menu()
        self._build_ui()
        self._refresh_profile_list()
        self._load_last_profile()
        self._refresh_local()
        self._update_connection_indicator()
        self.after(80, self._drain_queue)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # Keyboard shortcuts
        self.bind_all("<Control-s>", lambda _e: self._save_profile())
        self.bind_all("<Control-q>", lambda _e: self._on_close())
        self.bind_all("<Control-k>", lambda _e: self._toggle_connection())
        self.bind_all("<Control-p>", lambda _e: self._preview_sync())
        self.bind_all("<F5>", lambda _e: self._refresh_remote())

    # ---- Icon -------------------------------------------------------------

    def _set_window_icon(self):
        """Set the title-bar / Alt-Tab / taskbar icon.

        The desktop launcher pulls its icon from the .desktop file
        (Icon=ftpsync, resolved via hicolor). This call only affects the
        live window. We try the repo layout first, then the freedesktop
        hicolor paths so the icon works whether the app is run from source
        or installed.
        """
        sizes = (16, 22, 24, 32, 48, 64, 128, 256, 512)
        repo = Path(__file__).resolve().parent / "icons"
        hicolor_user = Path.home() / ".local/share/icons/hicolor"
        hicolor_system = Path("/usr/share/icons/hicolor")
        sources: list[list[Path]] = []
        if repo.is_dir():
            sources.append([repo / f"ftpsync-{s}.png" for s in sizes])
        for base in (hicolor_user, hicolor_system):
            sources.append([base / f"{s}x{s}/apps/ftpsync.png" for s in sizes])

        for candidate_paths in sources:
            existing = [p for p in candidate_paths if p.is_file()]
            if not existing:
                continue
            try:
                photos = [tk.PhotoImage(file=str(p)) for p in existing]
            except tk.TclError:
                continue
            if not photos:
                continue
            try:
                self.iconphoto(True, *photos)
                self._icon_photos = photos  # keep refs to prevent GC
                return
            except tk.TclError:
                continue

    # ---- Menu -------------------------------------------------------------

    def _build_menu(self):
        menubar = tk.Menu(self)

        m_file = tk.Menu(menubar, tearoff=0)
        m_file.add_command(label="Save Sync Profile",
                           accelerator="Ctrl+S", command=self._save_profile)
        m_file.add_command(label="Save Sync Profile As...",
                           command=self._save_profile_as)
        m_file.add_command(label="Delete Profile", command=self._delete_profile)
        m_file.add_separator()
        m_file.add_command(label="Quit", accelerator="Ctrl+Q",
                           command=self._on_close)
        menubar.add_cascade(label="File", menu=m_file)

        m_conn = tk.Menu(menubar, tearoff=0)
        m_conn.add_command(label="Connect", accelerator="Ctrl+K",
                           command=self._connect)
        m_conn.add_command(label="Disconnect", command=self._disconnect)
        menubar.add_cascade(label="Connection", menu=m_conn)

        m_sync = tk.Menu(menubar, tearoff=0)
        m_sync.add_command(label="Preview Sync...", accelerator="Ctrl+P",
                           command=self._preview_sync)
        menubar.add_cascade(label="Sync", menu=m_sync)

        m_local = tk.Menu(menubar, tearoff=0)
        m_local.add_command(label="New Folder...",
                            command=self._local_new_folder)
        m_local.add_separator()
        m_local.add_command(label="Rename Selected...",
                            command=self._local_rename)
        m_local.add_command(label="Delete Selected",
                            command=self._local_delete)
        m_local.add_separator()
        m_local.add_command(label="Refresh",
                            command=self._refresh_local)
        menubar.add_cascade(label="Local", menu=m_local)

        m_remote = tk.Menu(menubar, tearoff=0)
        m_remote.add_command(label="New Folder...",
                             command=self._remote_new_folder)
        m_remote.add_command(label="Upload File Here...",
                             command=self._remote_upload_file)
        m_remote.add_separator()
        m_remote.add_command(label="Rename Selected...",
                             command=self._remote_rename)
        m_remote.add_command(label="Delete Selected",
                             command=self._remote_delete)
        m_remote.add_separator()
        m_remote.add_command(label="Refresh", accelerator="F5",
                             command=self._refresh_remote)
        menubar.add_cascade(label="Remote", menu=m_remote)

        m_help = tk.Menu(menubar, tearoff=0)
        m_help.add_command(label="About FTP Sync", command=self._about)
        menubar.add_cascade(label="Help", menu=m_help)

        self.config(menu=menubar)

    # ---- UI construction --------------------------------------------------

    def _build_ui(self):
        outer = ttk.Frame(self, padding=(12, 10, 12, 4))
        outer.pack(fill="x")

        # Profile + connection grouped frame
        prof = ttk.LabelFrame(outer, text="Sync Profile")
        prof.pack(fill="x")

        row1 = ttk.Frame(prof)
        row1.pack(fill="x", pady=(0, 6))
        ttk.Label(row1, text="Profile:").pack(side="left")
        self.profile_combo = ttk.Combobox(row1, textvariable=self.profile_var,
                                          width=24, state="readonly")
        self.profile_combo.pack(side="left", padx=(6, 4))
        self.profile_combo.bind("<<ComboboxSelected>>",
                                lambda _e: self._apply_profile())
        ttk.Button(row1, text="Save", command=self._save_profile
                   ).pack(side="left", padx=2)
        ttk.Button(row1, text="Save As...",
                   command=self._save_profile_as).pack(side="left", padx=2)
        ttk.Button(row1, text="Delete",
                   command=self._delete_profile).pack(side="left", padx=2)
        ttk.Label(row1,
                  text="Profiles save the FTP connection plus the local & remote folder paths.",
                  style="Muted.TLabel").pack(side="left", padx=(14, 0))

        row2 = ttk.Frame(prof)
        row2.pack(fill="x")
        ttk.Label(row2, text="Host:").pack(side="left")
        ttk.Entry(row2, textvariable=self.host, width=22
                  ).pack(side="left", padx=(4, 8))
        ttk.Label(row2, text="Port:").pack(side="left")
        ttk.Entry(row2, textvariable=self.port, width=6
                  ).pack(side="left", padx=(4, 8))
        ttk.Label(row2, text="User:").pack(side="left")
        ttk.Entry(row2, textvariable=self.user, width=16
                  ).pack(side="left", padx=(4, 8))
        ttk.Label(row2, text="Password:").pack(side="left")
        ttk.Entry(row2, textvariable=self.password, width=16, show="•"
                  ).pack(side="left", padx=(4, 8))
        ttk.Checkbutton(row2, text="FTPS (TLS)",
                        variable=self.use_tls).pack(side="left", padx=(4, 6))
        ttk.Checkbutton(row2, text="Remember password",
                        variable=self.save_password).pack(side="left", padx=4)
        self.disconnect_btn = ttk.Button(row2, text="Disconnect",
                                         command=self._disconnect, state="disabled")
        self.disconnect_btn.pack(side="right")
        self.connect_btn = ttk.Button(row2, text="Connect",
                                      style="Accent.TButton",
                                      command=self._connect)
        self.connect_btn.pack(side="right", padx=6)

        # ---- Two-pane browser ------------------------------------------------
        panes_outer = ttk.Frame(self, padding=(12, 4))
        panes_outer.pack(fill="both", expand=True)
        paned = ttk.PanedWindow(panes_outer, orient="horizontal")
        paned.pack(fill="both", expand=True)

        local_frame = ttk.LabelFrame(paned, text="Local")
        paned.add(local_frame, weight=1)
        self._build_local_pane(local_frame)

        remote_frame = ttk.LabelFrame(paned, text="Remote (FTP)")
        paned.add(remote_frame, weight=1)
        self._build_remote_pane(remote_frame)

        # ---- Action bar ------------------------------------------------------
        action_outer = ttk.Frame(self, padding=(12, 4))
        action_outer.pack(fill="x")
        action = ttk.LabelFrame(action_outer, text="Sync")
        action.pack(fill="x")
        inner = ttk.Frame(action)
        inner.pack(fill="x")
        ttk.Label(inner, text="Direction:").pack(side="left")
        ttk.Radiobutton(inner, text="Local → FTP", variable=self.direction,
                        value="local->remote").pack(side="left", padx=4)
        ttk.Radiobutton(inner, text="FTP → Local", variable=self.direction,
                        value="remote->local").pack(side="left", padx=4)
        ttk.Checkbutton(inner,
                        text="Delete extraneous files in destination",
                        variable=self.delete_extraneous
                        ).pack(side="left", padx=14)
        ttk.Button(inner, text="Preview Sync",
                   style="Accent.TButton",
                   command=self._preview_sync).pack(side="right")

        # ---- Status bar ------------------------------------------------------
        ttk.Separator(self, orient="horizontal").pack(fill="x", side="bottom")
        status = ttk.Frame(self, style="Status.TFrame", padding=(10, 4))
        status.pack(fill="x", side="bottom")
        self.conn_indicator = ttk.Label(status, text="●  Disconnected",
                                        style="StatusErr.TLabel")
        self.conn_indicator.pack(side="left")
        ttk.Separator(status, orient="vertical").pack(side="left", fill="y",
                                                      padx=10, pady=2)
        ttk.Label(status, textvariable=self.status, style="Status.TLabel"
                  ).pack(side="left")

    def _build_local_pane(self, parent):
        bar = ttk.Frame(parent)
        bar.pack(fill="x")
        ttk.Button(bar, text="↑ Up", command=self._local_up
                   ).pack(side="left")
        ttk.Entry(bar, textvariable=self.local_path
                  ).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(bar, text="Go", command=self._refresh_local
                   ).pack(side="left")
        ttk.Button(bar, text="Browse...", command=self._browse_local
                   ).pack(side="left", padx=(6, 0))

        actions = ttk.Frame(parent)
        actions.pack(fill="x", pady=(6, 0))
        ttk.Button(actions, text="+ New Folder",
                   command=self._local_new_folder).pack(side="left")
        ttk.Button(actions, text="Rename",
                   command=self._local_rename).pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="Delete",
                   command=self._local_delete).pack(side="left", padx=4)

        self.local_tree = self._make_file_tree(parent)
        self.local_tree.bind("<Double-1>", self._local_double_click)
        self.local_tree.bind("<Return>", self._local_double_click)
        self.local_tree.bind("<Delete>", lambda _e: self._local_delete())
        self.local_tree.bind("<F2>", lambda _e: self._local_rename())

        self.local_menu = tk.Menu(self, tearoff=0)
        self.local_menu.add_command(label="New Folder...",
                                    command=self._local_new_folder)
        self.local_menu.add_separator()
        self.local_menu.add_command(label="Rename...",
                                    command=self._local_rename)
        self.local_menu.add_command(label="Delete",
                                    command=self._local_delete)
        self.local_menu.add_separator()
        self.local_menu.add_command(label="Refresh",
                                    command=self._refresh_local)
        self.local_tree.bind("<Button-3>", self._show_local_menu)
        self.local_tree.bind("<Control-Button-1>", self._show_local_menu)

    def _build_remote_pane(self, parent):
        bar = ttk.Frame(parent)
        bar.pack(fill="x")
        ttk.Button(bar, text="↑ Up", command=self._remote_up
                   ).pack(side="left")
        ttk.Entry(bar, textvariable=self.remote_path
                  ).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(bar, text="Go", command=self._refresh_remote
                   ).pack(side="left")
        ttk.Button(bar, text="↻ Refresh", command=self._refresh_remote
                   ).pack(side="left", padx=(6, 0))

        actions = ttk.Frame(parent)
        actions.pack(fill="x", pady=(6, 0))
        ttk.Button(actions, text="+ New Folder",
                   command=self._remote_new_folder).pack(side="left")
        ttk.Button(actions, text="↑ Upload File",
                   command=self._remote_upload_file).pack(side="left", padx=4)
        ttk.Button(actions, text="Rename",
                   command=self._remote_rename).pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="Delete",
                   command=self._remote_delete).pack(side="left", padx=4)

        self.remote_tree = self._make_file_tree(parent)
        self.remote_tree.bind("<Double-1>", self._remote_double_click)
        self.remote_tree.bind("<Return>", self._remote_double_click)
        self.remote_tree.bind("<Delete>", lambda _e: self._remote_delete())
        self.remote_tree.bind("<F2>", lambda _e: self._remote_rename())

        # Right-click menu
        self.remote_menu = tk.Menu(self, tearoff=0)
        self.remote_menu.add_command(label="New Folder...",
                                     command=self._remote_new_folder)
        self.remote_menu.add_command(label="Upload File Here...",
                                     command=self._remote_upload_file)
        self.remote_menu.add_separator()
        self.remote_menu.add_command(label="Rename...",
                                     command=self._remote_rename)
        self.remote_menu.add_command(label="Delete",
                                     command=self._remote_delete)
        self.remote_menu.add_separator()
        self.remote_menu.add_command(label="Refresh",
                                     command=self._refresh_remote)
        self.remote_tree.bind("<Button-3>", self._show_remote_menu)
        self.remote_tree.bind("<Control-Button-1>", self._show_remote_menu)

    def _make_file_tree(self, parent) -> ttk.Treeview:
        wrap = ttk.Frame(parent)
        wrap.pack(fill="both", expand=True, pady=(8, 0))
        cols = ("size", "modified")
        tree = ttk.Treeview(wrap, columns=cols, show="tree headings",
                            selectmode="browse")
        tree.heading("#0", text="Name")
        tree.heading("size", text="Size")
        tree.heading("modified", text="Modified")
        tree.column("#0", width=320)
        tree.column("size", width=100, anchor="e", stretch=False)
        tree.column("modified", width=150, stretch=False)
        tree.tag_configure("dir", foreground="#1d4ed8")
        vsb = ttk.Scrollbar(wrap, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        return tree

    # ---- profiles ---------------------------------------------------------

    def _refresh_profile_list(self):
        names = sorted((self.cfg.get("profiles") or {}).keys())
        self.profile_combo["values"] = names
        if self.profile_var.get() not in names:
            self.profile_var.set("")

    def _load_last_profile(self):
        last = self.cfg.get("last_profile")
        profiles = self.cfg.get("profiles") or {}
        if last and last in profiles:
            self.profile_var.set(last)
            self._apply_profile()

    def _apply_profile(self):
        name = self.profile_var.get()
        prof = (self.cfg.get("profiles") or {}).get(name)
        if not prof:
            return
        self.host.set(prof.get("host", ""))
        self.port.set(str(prof.get("port", 21)))
        self.user.set(prof.get("user", ""))
        self.password.set(prof.get("password", ""))
        self.use_tls.set(bool(prof.get("use_tls", False)))
        self.save_password.set(bool(prof.get("password")))
        if prof.get("remote_path"):
            self.remote_path.set(prof["remote_path"])
        if prof.get("local_path"):
            self.local_path.set(prof["local_path"])
        self._refresh_local()
        self._set_status(
            f"Loaded profile '{name}'. Local: {self.local_path.get()}  "
            f"Remote: {self.remote_path.get()}"
        )

    def _save_profile(self):
        name = self.profile_var.get().strip()
        if not name:
            self._save_profile_as()
            return
        self._write_profile(name)

    def _save_profile_as(self):
        name = simpledialog.askstring("Save Sync Profile",
                                      "Profile name:", parent=self)
        if not name:
            return
        name = name.strip()
        if not name:
            return
        if name in (self.cfg.get("profiles") or {}):
            if not messagebox.askyesno("Overwrite profile?",
                                       f"A profile named '{name}' already exists. Overwrite it?",
                                       parent=self):
                return
        self._write_profile(name)

    def _write_profile(self, name: str):
        prof = {
            "host": self.host.get(),
            "port": int(self.port.get() or 21),
            "user": self.user.get(),
            "use_tls": self.use_tls.get(),
            "remote_path": self.remote_path.get(),
            "local_path": self.local_path.get(),
        }
        if self.save_password.get():
            prof["password"] = self.password.get()
        self.cfg.setdefault("profiles", {})[name] = prof
        self.cfg["last_profile"] = name
        save_config(self.cfg)
        self._refresh_profile_list()
        self.profile_var.set(name)
        self._set_status(
            f"Saved '{name}' — local: {prof['local_path']}  remote: {prof['remote_path']}"
        )

    def _delete_profile(self):
        name = self.profile_var.get()
        if not name:
            return
        if not messagebox.askyesno("Delete profile",
                                   f"Delete profile '{name}'?", parent=self):
            return
        (self.cfg.get("profiles") or {}).pop(name, None)
        if self.cfg.get("last_profile") == name:
            self.cfg["last_profile"] = None
        save_config(self.cfg)
        self.profile_var.set("")
        self._refresh_profile_list()
        self._set_status(f"Deleted profile '{name}'.")

    # ---- connection -------------------------------------------------------

    def _toggle_connection(self):
        if self.client.is_connected():
            self._disconnect()
        else:
            self._connect()

    def _connect(self):
        host = self.host.get().strip()
        if not host:
            messagebox.showerror("Connect", "Host is required.", parent=self)
            return
        try:
            port = int(self.port.get())
        except ValueError:
            messagebox.showerror("Connect", "Port must be a number.", parent=self)
            return
        self.connect_btn.config(state="disabled")
        self._set_status(f"Connecting to {host}:{port}...")

        def task():
            try:
                self.client.connect(host, port, self.user.get(),
                                    self.password.get(), self.use_tls.get())
                pwd = self.client.pwd()
                self._ui_q.put(("connected", pwd))
            except Exception as e:
                self._ui_q.put(("connect-error", str(e)))

        threading.Thread(target=task, daemon=True).start()

    def _on_connected(self, pwd: str):
        self.connect_btn.config(state="disabled")
        self.disconnect_btn.config(state="normal")
        self._update_connection_indicator()
        self._set_status(f"Connected. Server pwd: {pwd}")
        if not self.remote_path.get() or self.remote_path.get() == "/":
            self.remote_path.set(pwd or "/")
        self._refresh_remote()

    def _on_connect_error(self, msg: str):
        self.connect_btn.config(state="normal")
        self._update_connection_indicator()
        self._set_status("Connection failed.")
        messagebox.showerror("Connect failed", msg, parent=self)

    def _disconnect(self):
        self.client.disconnect()
        self.connect_btn.config(state="normal")
        self.disconnect_btn.config(state="disabled")
        for iid in self.remote_tree.get_children():
            self.remote_tree.delete(iid)
        self._update_connection_indicator()
        self._set_status("Disconnected.")

    def _update_connection_indicator(self):
        if self.client.is_connected():
            self.conn_indicator.config(text="●  Connected",
                                       style="StatusOK.TLabel")
        else:
            self.conn_indicator.config(text="●  Disconnected",
                                       style="StatusErr.TLabel")

    # ---- local browser ----------------------------------------------------

    def _browse_local(self):
        d = filedialog.askdirectory(initialdir=self.local_path.get()
                                    or str(Path.home()), parent=self)
        if d:
            self.local_path.set(d)
            self._refresh_local()

    def _refresh_local(self):
        path = Path(self.local_path.get())
        for iid in self.local_tree.get_children():
            self.local_tree.delete(iid)
        if not path.exists() or not path.is_dir():
            self._set_status(f"Local path does not exist: {path}")
            return
        try:
            entries = sorted(path.iterdir(),
                             key=lambda p: (not p.is_dir(), p.name.lower()))
        except PermissionError as e:
            self._set_status(f"Permission denied: {e}")
            return
        for p in entries:
            try:
                st = p.stat()
            except OSError:
                continue
            is_dir = p.is_dir()
            name = ("📁  " if is_dir else "    ") + p.name
            size_str = "" if is_dir else fmt_size(st.st_size)
            self.local_tree.insert("", "end", iid=str(p),
                                   text=name,
                                   values=(size_str, fmt_mtime(st.st_mtime)),
                                   tags=("dir" if is_dir else "file",))

    def _local_double_click(self, _event):
        sel = self.local_tree.selection()
        if not sel:
            return
        p = Path(sel[0])
        if p.is_dir():
            self.local_path.set(str(p))
            self._refresh_local()

    def _local_up(self):
        p = Path(self.local_path.get()).parent
        self.local_path.set(str(p))
        self._refresh_local()

    def _show_local_menu(self, event):
        iid = self.local_tree.identify_row(event.y)
        if iid:
            self.local_tree.selection_set(iid)
        try:
            self.local_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.local_menu.grab_release()

    def _local_selected(self) -> Optional[Path]:
        sel = self.local_tree.selection()
        if not sel:
            return None
        return Path(sel[0])

    def _local_new_folder(self):
        parent = Path(self.local_path.get())
        if not parent.is_dir():
            messagebox.showerror("New Folder",
                                 f"Not a directory: {parent}", parent=self)
            return
        name = simpledialog.askstring("New Folder",
                                      "New folder name:", parent=self)
        if not name:
            return
        name = name.strip()
        if not name or "/" in name or name in (".", ".."):
            messagebox.showerror("New Folder",
                                 "Name must not be empty or contain '/'.",
                                 parent=self)
            return
        target = parent / name
        try:
            target.mkdir()
        except FileExistsError:
            messagebox.showerror("New Folder",
                                 f"'{name}' already exists.", parent=self)
            return
        except OSError as e:
            messagebox.showerror("New Folder", str(e), parent=self)
            return
        self._set_status(f"Created {target} ✓")
        self._refresh_local()

    def _local_rename(self):
        p = self._local_selected()
        if p is None:
            messagebox.showinfo("Rename", "Select an item to rename.", parent=self)
            return
        old_name = p.name
        new_name = simpledialog.askstring("Rename",
                                          f"Rename '{old_name}' to:",
                                          initialvalue=old_name, parent=self)
        if not new_name:
            return
        new_name = new_name.strip()
        if not new_name or "/" in new_name or new_name in (".", ".."):
            return
        if new_name == old_name:
            return
        target = p.parent / new_name
        if target.exists():
            messagebox.showerror("Rename",
                                 f"'{new_name}' already exists.", parent=self)
            return
        try:
            p.rename(target)
        except OSError as e:
            messagebox.showerror("Rename", str(e), parent=self)
            return
        self._set_status(f"Renamed → {target} ✓")
        self._refresh_local()

    def _local_delete(self):
        p = self._local_selected()
        if p is None:
            messagebox.showinfo("Delete", "Select an item to delete.", parent=self)
            return
        is_dir = p.is_dir()
        kind = "folder (and all its contents)" if is_dir else "file"
        if not messagebox.askyesno(
                "Delete",
                f"Permanently delete local {kind}:\n\n{p}\n\nThis cannot be undone.",
                parent=self, icon="warning"):
            return
        try:
            if is_dir:
                shutil.rmtree(p)
            else:
                p.unlink()
        except OSError as e:
            messagebox.showerror("Delete", str(e), parent=self)
            return
        self._set_status(f"Deleted {p} ✓")
        self._refresh_local()

    # ---- remote browser ---------------------------------------------------

    def _refresh_remote(self):
        if not self.client.is_connected():
            self._set_status("Connect to an FTP server first.")
            return
        path = self.remote_path.get() or "/"
        self._set_status(f"Listing remote {path}...")
        for iid in self.remote_tree.get_children():
            self.remote_tree.delete(iid)

        def task():
            try:
                entries = self.client.listdir(path)
                self._ui_q.put(("remote-list", path, entries))
            except Exception as e:
                self._ui_q.put(("remote-list-error", str(e)))

        threading.Thread(target=task, daemon=True).start()

    def _on_remote_list(self, path: str, entries: list[Entry]):
        for iid in self.remote_tree.get_children():
            self.remote_tree.delete(iid)
        entries_sorted = sorted(entries,
                                key=lambda e: (not e.is_dir, e.name.lower()))
        for e in entries_sorted:
            full = join_remote(path, e.name)
            name = ("📁  " if e.is_dir else "    ") + e.name
            size_str = "" if e.is_dir else fmt_size(e.size)
            self.remote_tree.insert("", "end", iid=full,
                                    text=name,
                                    values=(size_str, fmt_mtime(e.mtime)),
                                    tags=("dir" if e.is_dir else "file",))
        self._set_status(f"Remote: {path}  ·  {len(entries)} item(s)")

    def _remote_double_click(self, _event):
        sel = self.remote_tree.selection()
        if not sel:
            return
        iid = sel[0]
        tags = self.remote_tree.item(iid, "tags")
        if "dir" in tags:
            self.remote_path.set(iid)
            self._refresh_remote()

    def _remote_up(self):
        self.remote_path.set(parent_remote(self.remote_path.get()))
        self._refresh_remote()

    def _show_remote_menu(self, event):
        # Select the row under cursor, if any
        iid = self.remote_tree.identify_row(event.y)
        if iid:
            self.remote_tree.selection_set(iid)
        try:
            self.remote_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.remote_menu.grab_release()

    # ---- remote operations -----------------------------------------------

    def _require_connected(self) -> bool:
        if not self.client.is_connected():
            messagebox.showinfo("Not connected",
                                "Connect to the FTP server first.", parent=self)
            return False
        return True

    def _remote_selected(self) -> Optional[tuple[str, bool]]:
        """Return (full_remote_path, is_dir) of the selected remote item, if any."""
        sel = self.remote_tree.selection()
        if not sel:
            return None
        iid = sel[0]
        tags = self.remote_tree.item(iid, "tags")
        return iid, "dir" in tags

    def _run_remote_op(self, label: str, fn: Callable[[], None]):
        self._set_status(label + "...")

        def task():
            try:
                fn()
                self._ui_q.put(("remote-op-done", label, None))
            except Exception as e:
                self._ui_q.put(("remote-op-done", label, str(e)))

        threading.Thread(target=task, daemon=True).start()

    def _remote_new_folder(self):
        if not self._require_connected():
            return
        name = simpledialog.askstring("New Folder",
                                      "New folder name:", parent=self)
        if not name:
            return
        name = name.strip()
        if not name or "/" in name:
            messagebox.showerror("New Folder",
                                 "Name must not be empty or contain '/'.",
                                 parent=self)
            return
        parent = self.remote_path.get() or "/"
        full = join_remote(parent, name)
        self._run_remote_op(f"Creating {full}",
                            lambda: self.client.ensure_remote_dir(full))

    def _remote_upload_file(self):
        if not self._require_connected():
            return
        local_file = filedialog.askopenfilename(
            initialdir=self.local_path.get() or str(Path.home()),
            title="Choose a file to upload", parent=self)
        if not local_file:
            return
        lp = Path(local_file)
        target = join_remote(self.remote_path.get() or "/", lp.name)
        if not messagebox.askyesno("Upload File",
                                   f"Upload '{lp.name}' ({fmt_size(lp.stat().st_size)}) "
                                   f"to {target}?", parent=self):
            return
        self._run_remote_op(f"Uploading {lp.name}",
                            lambda: self.client.upload(lp, target))

    def _remote_rename(self):
        if not self._require_connected():
            return
        sel = self._remote_selected()
        if not sel:
            messagebox.showinfo("Rename", "Select an item to rename.", parent=self)
            return
        full, _is_dir = sel
        old_name = full.rsplit("/", 1)[-1] if "/" in full else full
        new_name = simpledialog.askstring("Rename",
                                          f"Rename '{old_name}' to:",
                                          initialvalue=old_name, parent=self)
        if not new_name:
            return
        new_name = new_name.strip()
        if not new_name or "/" in new_name or new_name == old_name:
            return
        parent = parent_remote(full)
        new_full = join_remote(parent, new_name)
        self._run_remote_op(f"Renaming {full} → {new_full}",
                            lambda: self.client.rename(full, new_full))

    def _remote_delete(self):
        if not self._require_connected():
            return
        sel = self._remote_selected()
        if not sel:
            messagebox.showinfo("Delete", "Select an item to delete.", parent=self)
            return
        full, is_dir = sel
        kind = "folder (and all its contents)" if is_dir else "file"
        if not messagebox.askyesno("Delete",
                                   f"Permanently delete remote {kind}:\n\n{full}\n\nThis cannot be undone.",
                                   parent=self, icon="warning"):
            return

        if is_dir:
            self._run_remote_op(f"Deleting {full}",
                                lambda: self.client.remove_tree(full))
        else:
            self._run_remote_op(f"Deleting {full}",
                                lambda: self.client.remove_file(full))

    def _on_remote_op_done(self, label: str, error: Optional[str]):
        if error:
            self._set_status(f"{label} failed.")
            messagebox.showerror("FTP error", error, parent=self)
        else:
            self._set_status(f"{label} ✓")
        self._refresh_remote()

    # ---- preview & sync ---------------------------------------------------

    def _preview_sync(self):
        if not self._require_connected():
            return
        local_root = Path(self.local_path.get())
        remote_root = self.remote_path.get() or "/"
        if not local_root.is_dir():
            messagebox.showerror("Local folder",
                                 f"Not a directory: {local_root}", parent=self)
            return
        self._set_status("Scanning folders...")

        def task():
            try:
                local = walk_local(local_root)
                remote = walk_remote(self.client, remote_root,
                                     progress=lambda p:
                                     self._ui_q.put(("status", f"Scanning {p}")))
                ops = compute_diff(local, remote, self.direction.get(),
                                   self.delete_extraneous.get())
                self._ui_q.put(("preview-ready", ops, local_root, remote_root,
                                local, remote))
            except Exception as e:
                self._ui_q.put(("preview-error", str(e)))

        threading.Thread(target=task, daemon=True).start()

    def _on_preview_ready(self, ops: list[SyncOp], local_root: Path,
                          remote_root: str,
                          local_map: dict[str, FileInfo],
                          remote_map: dict[str, FileInfo]):
        self._set_status(f"{len(ops)} operation(s) to perform.")
        direction = ("Local → FTP" if self.direction.get() == "local->remote"
                     else "FTP → Local")
        dlg = PreviewDialog(self, ops, direction, str(local_root),
                            remote_root, local_map, remote_map)
        self.wait_window(dlg)
        if not dlg.confirmed_ops:
            self._set_status("Sync cancelled.")
            return
        self._run_sync(dlg.confirmed_ops, local_root, remote_root)

    def _run_sync(self, ops: list[SyncOp], local_root: Path, remote_root: str):
        prog = SyncProgressDialog(self, total=len(ops))
        results = {"done": 0, "errors": []}

        def task():
            for i, op in enumerate(ops, 1):
                if prog.cancelled:
                    break
                self._ui_q.put(("progress", i - 1, len(ops),
                                f"{op.action} {op.relpath}"))
                try:
                    self._apply_op(op, local_root, remote_root)
                except Exception as e:
                    results["errors"].append(f"{op.action} {op.relpath}: {e}")
                results["done"] = i
            self._ui_q.put(("progress", results["done"], len(ops), "Done."))
            self._ui_q.put(("sync-done", results, prog))

        threading.Thread(target=task, daemon=True).start()

    def _apply_op(self, op: SyncOp, local_root: Path, remote_root: str):
        local_full = local_root / op.relpath
        remote_full = (remote_root.rstrip("/") + "/" + op.relpath
                       if remote_root != "/" else "/" + op.relpath)
        if op.action == "mkdir-remote":
            self.client.ensure_remote_dir(remote_full)
        elif op.action == "mkdir-local":
            local_full.mkdir(parents=True, exist_ok=True)
        elif op.action == "upload":
            self.client.ensure_remote_dir(parent_remote(remote_full))
            self.client.upload(local_full, remote_full)
        elif op.action == "download":
            self.client.download(remote_full, local_full)
        elif op.action == "delete-remote":
            if op.is_dir:
                self.client.remove_dir(remote_full)
            else:
                self.client.remove_file(remote_full)
        elif op.action == "delete-local":
            if op.is_dir:
                try:
                    local_full.rmdir()
                except OSError:
                    pass
            else:
                try:
                    local_full.unlink()
                except FileNotFoundError:
                    pass

    def _on_sync_done(self, results: dict, prog: SyncProgressDialog):
        prog.finish()
        n = results["done"]
        errs = results["errors"]
        if errs:
            msg = f"Completed {n} operation(s) with {len(errs)} error(s):\n\n"
            msg += "\n".join(errs[:20])
            if len(errs) > 20:
                msg += f"\n... and {len(errs) - 20} more."
            messagebox.showwarning("Sync finished with errors", msg, parent=self)
        else:
            messagebox.showinfo("Sync complete",
                                f"{n} operation(s) completed successfully.",
                                parent=self)
        self._set_status(f"Sync complete — {n} ops, {len(errs)} error(s).")
        self._refresh_local()
        if self.client.is_connected():
            self._refresh_remote()

    # ---- About ------------------------------------------------------------

    def _about(self):
        messagebox.showinfo(
            "About FTP Sync",
            f"FTP Sync {__version__}\n\n"
            "A lightweight FTP / FTPS folder synchronization tool.\n\n"
            "Profiles save the FTP connection plus the local and remote\n"
            "folder paths. Right-click the remote pane for management actions.",
            parent=self,
        )

    # ---- queue & misc -----------------------------------------------------

    def _set_status(self, msg: str):
        self.status.set(msg)

    def _drain_queue(self):
        try:
            while True:
                item = self._ui_q.get_nowait()
                kind = item[0]
                if kind == "connected":
                    self._on_connected(item[1])
                elif kind == "connect-error":
                    self._on_connect_error(item[1])
                elif kind == "remote-list":
                    self._on_remote_list(item[1], item[2])
                elif kind == "remote-list-error":
                    self._set_status(f"Remote list error: {item[1]}")
                    messagebox.showerror("Remote list", item[1], parent=self)
                elif kind == "status":
                    self._set_status(item[1])
                elif kind == "preview-ready":
                    self._on_preview_ready(item[1], item[2], item[3],
                                           item[4], item[5])
                elif kind == "preview-error":
                    self._set_status("Preview failed.")
                    messagebox.showerror("Preview failed", item[1], parent=self)
                elif kind == "progress":
                    done, total, label = item[1], item[2], item[3]
                    for w in self.winfo_children():
                        if isinstance(w, SyncProgressDialog):
                            w.update_progress(done, total, label)
                            break
                elif kind == "sync-done":
                    self._on_sync_done(item[1], item[2])
                elif kind == "remote-op-done":
                    self._on_remote_op_done(item[1], item[2])
        except queue.Empty:
            pass
        self.after(80, self._drain_queue)

    def _on_close(self):
        self.cfg["last_profile"] = self.profile_var.get() or self.cfg.get("last_profile")
        try:
            save_config(self.cfg)
        except Exception:
            pass
        try:
            self.client.disconnect()
        except Exception:
            pass
        self.destroy()


def main():
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
