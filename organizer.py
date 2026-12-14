#!/usr/bin/env python3
"""
Smart Organizer
===============
A dark-mode desktop tool that sorts the loose files in a folder into category
sub-folders (Images, Documents, Videos, Audio, Archives, Installers, Code,
Others) -- safely.

Safety guarantees
-----------------
* Dry run first: preview exactly what would move without touching anything.
* Never overwrites: name clashes get "_1", "_2", ... appended.
* Hidden files, sub-folders, symlinks and in-progress downloads are ignored.
* Every run is recorded in  <folder>/.smart_organizer/manifest.json  so
  "Undo Last Organize" can put each file back exactly where it was and remove
  the category folders it created (only if they are empty again).

Uses ONLY the Python standard library (tkinter, os, shutil, pathlib, json,
datetime, ...). Run with:  python organizer.py
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import tkinter as tk
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

# =============================================================================
# Configuration
# =============================================================================

APP_NAME = "Smart Organizer"

# Manifest lives in a hidden folder inside the target folder, so it is never
# picked up by the organizer itself and can't clash with a user's own
# "manifest.json" files.
MANIFEST_DIR = ".smart_organizer"
MANIFEST_NAME = "manifest.json"

# Category -> file extensions (lower-case, with the leading dot).
CATEGORY_EXTENSIONS: dict[str, set[str]] = {
    "Images": {
        ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".svg",
        ".ico", ".heic", ".heif", ".avif", ".raw", ".cr2", ".nef", ".arw", ".psd",
    },
    "Documents": {
        ".pdf", ".doc", ".docx", ".txt", ".rtf", ".odt", ".ods", ".odp", ".xls",
        ".xlsx", ".ppt", ".pptx", ".csv", ".md", ".epub", ".mobi", ".pages",
        ".numbers", ".key", ".tex",
    },
    "Videos": {
        ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v", ".mpg",
        ".mpeg", ".3gp",
    },
    "Audio": {
        ".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".wma", ".opus", ".aiff",
        ".mid", ".midi",
    },
    "Archives": {
        ".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".zst", ".lz",
        ".cab",
    },
    "Installers": {
        ".exe", ".msi", ".msix", ".dmg", ".pkg", ".deb", ".rpm", ".apk", ".appimage",
        ".iso",
    },
    "Code": {
        ".py", ".pyw", ".ipynb", ".js", ".mjs", ".jsx", ".ts", ".tsx", ".vue", ".html",
        ".htm", ".css", ".scss", ".java", ".kt", ".c", ".h", ".cpp", ".hpp", ".cs",
        ".go", ".rs", ".php", ".rb", ".swift", ".lua", ".r", ".sh", ".bat", ".ps1",
        ".sql", ".json", ".xml", ".yaml", ".yml", ".toml", ".ini",
    },
}
FALLBACK_CATEGORY = "Others"
CATEGORY_ORDER = list(CATEGORY_EXTENSIONS) + [FALLBACK_CATEGORY]

# Reverse lookup: extension -> category (built once).
EXTENSION_TO_CATEGORY = {
    ext: cat for cat, exts in CATEGORY_EXTENSIONS.items() for ext in exts
}

# Files that are probably still being written -- moving them would corrupt them.
SKIP_EXTENSIONS = {".crdownload", ".part", ".partial", ".download", ".opdownload", ".tmp"}

# Harmless files that OS file managers drop into folders; ignored when deciding
# whether a category folder is "empty" during undo.
JUNK_FILES = {".ds_store", "thumbs.db", "desktop.ini"}

# The script itself must never move itself if it sits in the chosen folder.
try:
    SCRIPT_PATH = Path(__file__).resolve()
except NameError:  # pragma: no cover - interactive use
    SCRIPT_PATH = None

# =============================================================================
# Theme
# =============================================================================

BG = "#12141a"          # window background
CARD = "#1c202a"        # cards
CARD_BORDER = "#2a2f3c"
CONSOLE_BG = "#0d0f14"  # log console
TEXT = "#e6e9f0"
MUTED = "#8a93a6"
DIM = "#5d6578"
ACCENT = "#5b8cff"
AMBER = "#f0b35a"
GREEN = "#5fd38d"
RED = "#ff6b6b"

# Button palettes: (normal bg, hover bg, pressed bg, text colour)
BUTTON_STYLES = {
    "primary":   (ACCENT,    "#7aa2ff", "#4673e0", "#0b1020"),
    "secondary": ("#2a2f3c", "#343b4b", "#232834", TEXT),
    "warning":   ("#3a3020", "#4a3d26", "#2f261a", AMBER),
}


# =============================================================================
# Core logic (no GUI code below this line until the "GUI" section)
# =============================================================================

@dataclass
class Move:
    """One planned file move."""
    src: Path
    dst: Path
    category: str


def is_hidden(entry: os.DirEntry) -> bool:
    """Hidden = dot-file everywhere, plus the Hidden/System attributes on Windows."""
    if entry.name.startswith("."):
        return True
    if os.name == "nt":
        try:
            attrs = entry.stat(follow_symlinks=False).st_file_attributes
            return bool(attrs & (0x2 | 0x4))  # FILE_ATTRIBUTE_HIDDEN | _SYSTEM
        except (OSError, AttributeError):
            return False
    return False


def categorize(filename: str) -> str:
    """Pick the category for a file name based on its (case-insensitive) extension."""
    return EXTENSION_TO_CATEGORY.get(Path(filename).suffix.lower(), FALLBACK_CATEGORY)


def split_name(name: str) -> tuple[str, str]:
    """Split a file name into (stem, suffix), keeping '.tar.gz'-style suffixes together."""
    p = Path(name)
    stem, suffix = p.stem, p.suffix
    if stem.lower().endswith(".tar") and suffix:
        stem, suffix = stem[:-4], ".tar" + suffix
    return stem, suffix


def unique_destination(dest_dir: Path, name: str, reserved: set[str]) -> Path:
    """
    Return a path inside `dest_dir` that does not exist yet.
    If `name` is taken, try  name_1.ext, name_2.ext, ...
    `reserved` holds lower-cased paths already promised to other planned moves
    (so a dry run predicts the real result, and case-insensitive disks are safe).
    """
    stem, suffix = split_name(name)
    candidate = dest_dir / name
    counter = 0
    while os.path.lexists(candidate) or str(candidate).lower() in reserved:
        counter += 1
        candidate = dest_dir / f"{stem}_{counter}{suffix}"
    return candidate


def scan_folder(root: Path) -> tuple[list[Path], int]:
    """
    List the regular, visible files directly inside `root` (no recursion).
    Returns (files, number_of_ignored_items).
    """
    files: list[Path] = []
    ignored = 0
    with os.scandir(root) as it:
        for entry in it:
            try:
                if (
                    is_hidden(entry)
                    or not entry.is_file(follow_symlinks=False)   # sub-folders, symlinks, sockets...
                    or Path(entry.name).suffix.lower() in SKIP_EXTENSIONS
                    or (SCRIPT_PATH is not None and Path(entry.path).resolve() == SCRIPT_PATH)
                ):
                    ignored += 1
                else:
                    files.append(Path(entry.path))
            except OSError:
                ignored += 1
    files.sort(key=lambda p: p.name.lower())
    return files, ignored


def plan_moves(root: Path) -> tuple[list[Move], int]:
    """Build the full move plan (used by both the dry run and the real run)."""
    files, ignored = scan_folder(root)
    reserved: set[str] = set()
    plan: list[Move] = []
    for src in files:
        category = categorize(src.name)
        dst = unique_destination(root / category, src.name, reserved)
        reserved.add(str(dst).lower())
        plan.append(Move(src, dst, category))
    return plan, ignored


# ----- manifest ---------------------------------------------------------------

def manifest_path(root: Path) -> Path:
    return root / MANIFEST_DIR / MANIFEST_NAME


def rel(root: Path, path: Path) -> str:
    """Path relative to the organized folder, always with forward slashes."""
    return path.relative_to(root).as_posix()


def safe_join(root: Path, relative: str) -> Path:
    """
    Join a manifest path onto `root`, refusing anything that would escape it
    (protects against a hand-edited or corrupted manifest).
    """
    candidate = Path(os.path.normpath(root / relative))
    base = os.path.normpath(root)
    if os.path.commonpath([base, str(candidate)]) != base:
        raise ValueError(f"path escapes the folder: {relative}")
    return candidate


def load_manifest(root: Path) -> dict:
    """Read the manifest. Missing file -> empty history. Corrupt file -> ValueError."""
    path = manifest_path(root)
    if not path.exists():
        return {"version": 1, "runs": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("runs"), list):
            raise ValueError("unexpected structure")
        return data
    except (OSError, ValueError) as exc:  # JSONDecodeError is a ValueError
        raise ValueError(f"manifest is unreadable ({exc})") from exc


def save_manifest(root: Path, data: dict) -> Path:
    """Write the manifest atomically (temp file + replace) so it can't be half-written."""
    path = manifest_path(root)
    path.parent.mkdir(exist_ok=True)
    if os.name == "nt":  # best effort: hide the folder in Explorer too
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(str(path.parent), 0x2)
        except Exception:
            pass
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
    return path


def delete_manifest(root: Path) -> None:
    """Remove the manifest and its hidden folder once there is nothing left to undo."""
    path = manifest_path(root)
    try:
        path.unlink()
        path.parent.rmdir()
    except OSError:
        pass


def remove_dir_if_empty(directory: Path) -> bool:
    """rmdir that tolerates OS junk files (.DS_Store etc.). Returns True if removed."""
    try:
        for child in directory.iterdir():
            if child.name.lower() in JUNK_FILES and child.is_file():
                child.unlink()
        directory.rmdir()  # fails if anything real is left
        return True
    except OSError:
        return False


# =============================================================================
# GUI
# =============================================================================

class FlatButton(tk.Label):
    """
    A flat, themed button. (A Label is used instead of tk.Button because native
    buttons ignore background colours on macOS.)
    """

    def __init__(self, master, text, command, style="secondary", font=None):
        self._normal, self._hover, self._pressed, fg = BUTTON_STYLES[style]
        super().__init__(master, text=text, bg=self._normal, fg=fg, font=font,
                         padx=18, pady=9, cursor="hand2")
        self._fg = fg
        self._command = command
        self._enabled = True
        self.bind("<Enter>", lambda e: self._enabled and self.config(bg=self._hover))
        self.bind("<Leave>", lambda e: self._enabled and self.config(bg=self._normal))
        self.bind("<ButtonPress-1>", lambda e: self._enabled and self.config(bg=self._pressed))
        self.bind("<ButtonRelease-1>", self._on_release)

    def _on_release(self, event):
        if not self._enabled:
            return
        self.config(bg=self._hover)
        # Only fire if the pointer is still over the button (standard click behaviour).
        if 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height():
            self._command()

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        if enabled:
            self.config(bg=self._normal, fg=self._fg, cursor="hand2")
        else:
            self.config(bg="#20242e", fg=DIM, cursor="arrow")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.geometry("880x680")
        self.minsize(660, 520)
        self.configure(bg=BG)

        self.folder: Path | None = None
        self.busy = False

        self._init_fonts()
        self._init_styles()
        self._build_ui()
        self._refresh_buttons()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self.log("Welcome. Select a folder, then run a Dry Run to preview the result.", "dim")

    # ------------------------------------------------------------------ setup

    def _init_fonts(self) -> None:
        """Pick the nicest installed UI + monospace fonts for this OS."""
        available = set(tkfont.families())

        def pick(*names, default):
            return next((n for n in names if n in available), default)

        ui = pick("Segoe UI", "SF Pro Text", "Helvetica Neue", "Ubuntu", "Noto Sans",
                  "DejaVu Sans", default="Helvetica")
        mono = pick("Cascadia Mono", "Consolas", "Menlo", "SF Mono", "DejaVu Sans Mono",
                    "Liberation Mono", default="Courier")
        self.f_title = (ui, 20, "bold")
        self.f_sub = (ui, 10)
        self.f_label = (ui, 9, "bold")
        self.f_body = (ui, 10)
        self.f_btn = (ui, 10, "bold")
        self.f_mono = (mono, 10)
        self.f_mono_bold = (mono, 10, "bold")

    def _init_styles(self) -> None:
        """Dark scrollbar (ttk's 'clam' theme is the one that honours colours everywhere)."""
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(
            "Dark.Vertical.TScrollbar",
            background="#2a2f3c", troughcolor=CONSOLE_BG, bordercolor=CONSOLE_BG,
            lightcolor="#2a2f3c", darkcolor="#2a2f3c", arrowcolor=MUTED, gripcount=0,
        )
        style.map("Dark.Vertical.TScrollbar", background=[("active", "#3a4152")])

    def _card(self, parent) -> tk.Frame:
        return tk.Frame(parent, bg=CARD, highlightthickness=1,
                        highlightbackground=CARD_BORDER, highlightcolor=CARD_BORDER)

    def _build_ui(self) -> None:
        outer = tk.Frame(self, bg=BG)
        outer.pack(fill="both", expand=True, padx=22, pady=18)

        # --- header
        head = tk.Frame(outer, bg=BG)
        head.pack(fill="x")
        tk.Label(head, text=APP_NAME, font=self.f_title, bg=BG, fg=TEXT).pack(anchor="w")
        tk.Label(head, text="Sort loose files into tidy folders - preview first, undo anytime.",
                 font=self.f_sub, bg=BG, fg=MUTED).pack(anchor="w")

        # --- folder card
        folder_card = self._card(outer)
        folder_card.pack(fill="x", pady=(16, 10))
        inner = tk.Frame(folder_card, bg=CARD)
        inner.pack(fill="x", padx=16, pady=14)
        left = tk.Frame(inner, bg=CARD)
        left.pack(side="left", fill="x", expand=True)
        tk.Label(left, text="TARGET FOLDER", font=self.f_label, bg=CARD, fg=MUTED).pack(anchor="w")
        self.path_var = tk.StringVar(value="No folder selected")
        self.path_label = tk.Label(left, textvariable=self.path_var, font=self.f_mono,
                                   bg=CARD, fg=TEXT, anchor="w", justify="left")
        self.path_label.pack(anchor="w", fill="x", pady=(3, 0))
        self.btn_select = FlatButton(inner, "Select Folder", self.select_folder, "secondary", self.f_btn)
        self.btn_select.pack(side="right", padx=(12, 0))

        # --- actions card
        actions_card = self._card(outer)
        actions_card.pack(fill="x", pady=(0, 10))
        row = tk.Frame(actions_card, bg=CARD)
        row.pack(fill="x", padx=16, pady=14)
        self.btn_dry = FlatButton(row, "Dry Run (Preview)", self.dry_run, "secondary", self.f_btn)
        self.btn_dry.pack(side="left")
        self.btn_org = FlatButton(row, "Organize Now", self.organize, "primary", self.f_btn)
        self.btn_org.pack(side="left", padx=(10, 0))
        self.btn_undo = FlatButton(row, "Undo Last Organize", self.undo, "warning", self.f_btn)
        self.btn_undo.pack(side="left", padx=(10, 0))
        self.undo_info = tk.Label(row, text="", font=self.f_sub, bg=CARD, fg=DIM)
        self.undo_info.pack(side="left", padx=(14, 0))

        # Thin progress bar (a filled frame sized with place()).
        self.progress = tk.Frame(actions_card, bg="#12141a", height=3)
        self.progress.pack(fill="x")
        self.progress_fill = tk.Frame(self.progress, bg=ACCENT)
        self.progress_fill.place(x=0, y=0, relheight=1, relwidth=0)

        # --- log card
        log_card = self._card(outer)
        log_card.pack(fill="both", expand=True)
        log_head = tk.Frame(log_card, bg=CARD)
        log_head.pack(fill="x", padx=16, pady=(12, 8))
        tk.Label(log_head, text="ACTIVITY LOG", font=self.f_label, bg=CARD, fg=MUTED).pack(side="left")
        clear = tk.Label(log_head, text="Clear", font=self.f_sub, bg=CARD, fg=MUTED, cursor="hand2")
        clear.pack(side="right")
        clear.bind("<Button-1>", lambda e: self.clear_log())
        clear.bind("<Enter>", lambda e: clear.config(fg=TEXT))
        clear.bind("<Leave>", lambda e: clear.config(fg=MUTED))

        body = tk.Frame(log_card, bg=CONSOLE_BG)
        body.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        self.console = tk.Text(
            body, bg=CONSOLE_BG, fg="#c9d1e0", font=self.f_mono, wrap="word", relief="flat",
            borderwidth=0, highlightthickness=0, padx=12, pady=10, state="disabled",
            insertbackground=TEXT, selectbackground="#2d3b5e",
        )
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.console.yview,
                               style="Dark.Vertical.TScrollbar")
        self.console.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.console.pack(side="left", fill="both", expand=True)

        # Colour tags for log levels.
        self.console.tag_configure("ok", foreground=GREEN)
        self.console.tag_configure("warn", foreground=AMBER)
        self.console.tag_configure("err", foreground=RED)
        self.console.tag_configure("info", foreground="#7aa7ff")
        self.console.tag_configure("dim", foreground=DIM)
        self.console.tag_configure("head", foreground=TEXT, font=self.f_mono_bold)
        self.console.tag_configure("time", foreground="#454c5e")

        # --- status bar
        self.status_var = tk.StringVar(value="Ready")
        tk.Label(outer, textvariable=self.status_var, font=self.f_sub, bg=BG, fg=MUTED,
                 anchor="w").pack(fill="x", pady=(8, 0))

    # ---------------------------------------------------------------- helpers

    def log(self, message: str, tag: str = "") -> None:
        """Append a timestamped line to the console and keep it scrolled to the bottom."""
        self.console.configure(state="normal")
        # Keep memory bounded on huge folders: drop the oldest 1000 lines past 6000.
        if int(self.console.index("end-1c").split(".")[0]) > 6000:
            self.console.delete("1.0", "1001.0")
        self.console.insert("end", datetime.now().strftime("%H:%M:%S  "), "time")
        self.console.insert("end", message + "\n", tag)
        self.console.configure(state="disabled")
        self.console.see("end")

    def clear_log(self) -> None:
        self.console.configure(state="normal")
        self.console.delete("1.0", "end")
        self.console.configure(state="disabled")

    @staticmethod
    def _shorten(text: str, limit: int = 78) -> str:
        if len(text) <= limit:
            return text
        half = (limit - 1) // 2
        return text[:half] + "…" + text[-half:]

    def _set_progress(self, fraction: float) -> None:
        self.progress_fill.place_configure(relwidth=max(0.0, min(1.0, fraction)))

    def _undo_runs(self) -> list:
        """Runs stored in the current folder's manifest (empty list if none/unreadable)."""
        if not self.folder:
            return []
        try:
            return load_manifest(self.folder)["runs"]
        except ValueError:
            return []

    def _refresh_buttons(self) -> None:
        """Enable/disable buttons according to the current state."""
        has_folder = self.folder is not None and not self.busy
        runs = self._undo_runs() if not self.busy else []
        self.btn_select.set_enabled(not self.busy)
        self.btn_dry.set_enabled(has_folder)
        self.btn_org.set_enabled(has_folder)
        self.btn_undo.set_enabled(has_folder and bool(runs))
        if runs:
            last = runs[-1]
            self.undo_info.config(
                text=f"last run: {len(last.get('moves', []))} files · {last.get('timestamp', '?')}")
        else:
            self.undo_info.config(text="")

    def _begin_busy(self, status: str) -> None:
        self.busy = True
        self.status_var.set(status)
        self._set_progress(0)
        self._refresh_buttons()

    def _end_busy(self, status: str) -> None:
        self.busy = False
        self.status_var.set(status)
        self._set_progress(0)
        self._refresh_buttons()

    def _run_batched(self, items, step, done, batch: int = 20) -> None:
        """
        Process `items` a few at a time via after(), so the window stays
        responsive and the log updates live. Calls done() when finished.
        """
        items = list(items)
        total = len(items)
        index = 0

        def tick():
            nonlocal index
            end = min(index + batch, total)
            while index < end:
                step(items[index])
                index += 1
            self._set_progress(index / total if total else 1)
            if index < total:
                self.after(1, tick)
            else:
                done()

        tick()

    def _on_close(self) -> None:
        if self.busy:
            messagebox.showinfo(APP_NAME, "Please wait until the current operation finishes.")
            return
        self.destroy()

    # -------------------------------------------------------- folder selection

    def select_folder(self) -> None:
        initial = str(self.folder) if self.folder else str(Path.home())
        chosen = filedialog.askdirectory(title="Choose a folder to organize",
                                         initialdir=initial, mustexist=True)
        if not chosen:           # dialog cancelled
            return
        path = Path(chosen).resolve()
        if path == Path(path.anchor):
            messagebox.showwarning(APP_NAME, "Please choose a regular folder, not a drive root.")
            return
        self.folder = path
        self.path_var.set(self._shorten(str(path)))
        self.status_var.set("Folder selected")
        self.log(f"Selected folder: {path}", "info")
        self._refresh_buttons()

    # ----------------------------------------------------------------- dry run

    def dry_run(self) -> None:
        if not self.folder or self.busy:
            return
        try:
            plan, ignored = plan_moves(self.folder)
        except OSError as exc:
            self.log(f"Cannot read folder: {exc}", "err")
            return

        self.log(f"── Dry run: {self.folder} ──", "head")
        if ignored:
            self.log(f"Ignoring {ignored} item(s): hidden files, sub-folders, partial downloads.", "dim")
        if not plan:
            self.log("Nothing to organize - no loose files found.", "warn")
            return

        counts: dict[str, int] = {}
        for mv in plan:
            counts[mv.category] = counts.get(mv.category, 0) + 1

        self._begin_busy("Previewing...")

        def step(mv: Move):
            note = f"   (renamed to {mv.dst.name})" if mv.dst.name != mv.src.name else ""
            self.log(f"{mv.src.name}  →  {mv.category}/{mv.dst.name if note else mv.src.name}{note}",
                     "warn" if note else "")

        def done():
            summary = " · ".join(f"{c} {counts[c]}" for c in CATEGORY_ORDER if c in counts)
            self.log(f"Would move {len(plan)} file(s):  {summary}", "info")
            self.log("Dry run only - nothing was moved.", "ok")
            self._end_busy(f"Preview complete: {len(plan)} file(s) would be moved")

        self._run_batched(plan, step, done)

    # ---------------------------------------------------------------- organize

    def organize(self) -> None:
        if not self.folder or self.busy:
            return
        root = self.folder
        try:
            plan, ignored = plan_moves(root)
        except OSError as exc:
            self.log(f"Cannot read folder: {exc}", "err")
            return
        if not plan:
            self.log("Nothing to organize - no loose files found.", "warn")
            messagebox.showinfo(APP_NAME, "There are no loose files to organize in this folder.")
            return
        if not messagebox.askyesno(
            APP_NAME,
            f"Move {len(plan)} file(s) into category folders inside:\n\n{root}\n\n"
            "Nothing is overwritten, and you can undo this afterwards.\n\nContinue?",
        ):
            self.log("Organize cancelled.", "dim")
            return

        # Load existing history first so a corrupt manifest never blocks organizing.
        try:
            history = load_manifest(root)
        except ValueError as exc:
            backup = manifest_path(root).with_name(
                f"manifest.corrupt-{datetime.now():%Y%m%d-%H%M%S}.json")
            try:
                manifest_path(root).replace(backup)
                self.log(f"Old manifest was unreadable ({exc}); kept as {backup.name}.", "warn")
            except OSError:
                self.log(f"Old manifest was unreadable ({exc}).", "warn")
            history = {"version": 1, "runs": []}

        run = {
            "timestamp": datetime.now().isoformat(sep=" ", timespec="seconds"),
            "root": str(root),
            "moves": [],          # [{"src": "a.jpg", "dst": "Images/a.jpg"}, ...] relative to root
            "created_dirs": [],   # category folders this run created (removed on undo if empty)
        }
        stats = {"moved": 0, "errors": 0}

        self.log(f"── Organizing: {root} ──", "head")
        self._begin_busy("Organizing...")

        def step(mv: Move):
            try:
                dest_dir = mv.dst.parent
                if not dest_dir.exists():
                    dest_dir.mkdir()
                    run["created_dirs"].append(rel(root, dest_dir))
                elif not dest_dir.is_dir():
                    raise OSError(f"'{dest_dir.name}' exists but is not a folder")
                dst = mv.dst
                # The disk may have changed since planning - never overwrite, ever.
                if os.path.lexists(dst):
                    dst = unique_destination(dest_dir, mv.src.name, set())
                shutil.move(str(mv.src), str(dst))
                run["moves"].append({"src": rel(root, mv.src), "dst": rel(root, dst)})
                stats["moved"] += 1
                renamed = f"  (renamed to {dst.name})" if dst.name != mv.src.name else ""
                self.log(f"{mv.src.name}  →  {mv.category}/{dst.name}{renamed}",
                         "warn" if renamed else "ok")
            except Exception as exc:  # keep going; report per-file problems
                stats["errors"] += 1
                self.log(f"Could not move {mv.src.name}: {exc}", "err")

        def done():
            if run["moves"]:
                history["runs"].append(run)
                try:
                    save_manifest(root, history)
                except OSError as exc:
                    # Fall back to the temp directory so the moves can still be reverted by hand.
                    fallback = Path(tempfile.gettempdir()) / f"smart_organizer_manifest_{datetime.now():%Y%m%d-%H%M%S}.json"
                    try:
                        fallback.write_text(json.dumps(run, indent=2), encoding="utf-8")
                        self.log(f"Could not save manifest in folder ({exc}). Saved to {fallback}", "warn")
                    except OSError:
                        self.log(f"Could not save any manifest ({exc}). Undo will not be available!", "err")
            summary = f"Moved {stats['moved']} file(s)"
            if stats["errors"]:
                summary += f", {stats['errors']} error(s)"
            self.log(summary + ". Use 'Undo Last Organize' to revert.", "ok" if not stats["errors"] else "warn")
            self._end_busy(summary)

        self._run_batched(plan, step, done)

    # -------------------------------------------------------------------- undo

    def undo(self) -> None:
        if not self.folder or self.busy:
            return
        root = self.folder
        try:
            history = load_manifest(root)
        except ValueError as exc:
            self.log(f"Cannot undo: {exc}", "err")
            return
        if not history["runs"]:
            self.log("Nothing to undo in this folder.", "warn")
            self._refresh_buttons()
            return

        run = history["runs"][-1]
        moves = list(run.get("moves", []))
        if not messagebox.askyesno(
            APP_NAME,
            f"Restore {len(moves)} file(s) from the organize run of\n{run.get('timestamp', '?')}\n"
            "back to their original locations?",
        ):
            self.log("Undo cancelled.", "dim")
            return

        self.log(f"── Undoing organize from {run.get('timestamp', '?')} ──", "head")
        self._begin_busy("Restoring files...")
        stats = {"restored": 0, "missing": 0}
        failed: list[dict] = []

        def step(move: dict):
            try:
                src = safe_join(root, move["src"])   # where it came from
                dst = safe_join(root, move["dst"])   # where it is now
                if not os.path.lexists(dst):
                    stats["missing"] += 1
                    self.log(f"Skipped (no longer there): {move['dst']}", "warn")
                    return
                target = src
                if os.path.lexists(target):
                    # Something new took the original name - keep both, never overwrite.
                    target = unique_destination(src.parent, src.name, set())
                    self.log(f"{src.name} already exists; restoring as {target.name}", "warn")
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst), str(target))
                stats["restored"] += 1
                self.log(f"{move['dst']}  →  {rel(root, target)}", "ok")
            except Exception as exc:
                failed.append(move)
                self.log(f"Could not restore {move.get('dst', '?')}: {exc}", "err")

        def done():
            # Remove category folders this run created, but only if they are empty again.
            for name in reversed(run.get("created_dirs", [])):
                try:
                    directory = safe_join(root, name)
                except ValueError:
                    continue
                if directory.is_dir():
                    if remove_dir_if_empty(directory):
                        self.log(f"Removed empty folder: {name}", "dim")
                    else:
                        self.log(f"Kept folder (not empty): {name}", "dim")

            # Drop the run from history; keep it only if some files failed (so Undo can retry).
            try:
                if failed:
                    run["moves"] = list(reversed(failed))
                else:
                    history["runs"].pop()
                if history["runs"]:
                    save_manifest(root, history)
                else:
                    delete_manifest(root)
            except OSError as exc:
                self.log(f"Could not update manifest: {exc}", "err")

            summary = f"Restored {stats['restored']} file(s)"
            if stats["missing"]:
                summary += f", {stats['missing']} missing"
            if failed:
                summary += f", {len(failed)} failed (run Undo again to retry)"
            self.log(summary + ".", "ok" if not failed else "warn")
            self._end_busy(summary)

        self._run_batched(reversed(moves), step, done)


# =============================================================================
# Entry point
# =============================================================================

def main() -> None:
    # Crisp text on high-DPI Windows displays.
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    try:
        app = App()
    except tk.TclError as exc:
        print(f"{APP_NAME} needs a graphical display: {exc}", file=sys.stderr)
        sys.exit(1)
    app.mainloop()


if __name__ == "__main__":
    main()
