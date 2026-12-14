"""Tkinter front-end for the .p16archiv toolkit.

The GUI is intentionally thin: every non-trivial operation is delegated to the
:mod:`p16archiv.archive`, :mod:`p16archiv.crypto` and :mod:`p16archiv.sfx`
modules and run on a background thread so the window stays responsive.
"""

from __future__ import annotations

import os
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk, simpledialog

from . import archive, crypto, sfx, __version__, streaming
from .studio_gui import StudioTools
from .batch_gui import BatchTools
from .recovery_gui import RecoveryTools
from .packing import pack_file
from .security_gui import SecurityManager
from .fileio import write_text, require_distinct
from .design_editor import DesignEditor
from .explorer_gui import ArchiveExplorer
from .uiqueue import UiQueue

# Optional drag & drop support.
try:
    from tkinterdnd2 import TkinterDnD, DND_FILES

    DND_AVAILABLE = True
except ImportError:
    TkinterDnD = None  # type: ignore
    DND_FILES = None  # type: ignore
    DND_AVAILABLE = False


class _NewPasswordDialog(simpledialog.Dialog):
    """Modal dialog asking for a new password twice and confirming they match.

    Result is exposed via :attr:`password` (``None`` if cancelled).
    """

    def __init__(self, parent, title="Set Password"):
        self.password = None
        super().__init__(parent, title)

    def body(self, master):
        tk.Label(master, text="Password:").grid(row=0, column=0, sticky="w", padx=4, pady=4)
        self.entry1 = tk.Entry(master, show="*", width=32)
        self.entry1.grid(row=0, column=1, padx=4, pady=4)

        tk.Label(master, text="Confirm:").grid(row=1, column=0, sticky="w", padx=4, pady=4)
        self.entry2 = tk.Entry(master, show="*", width=32)
        self.entry2.grid(row=1, column=1, padx=4, pady=4)
        return self.entry1  # initial focus

    def validate(self):
        p1 = self.entry1.get()
        p2 = self.entry2.get()
        if not p1:
            messagebox.showwarning("Password", "Password must not be empty.", parent=self)
            return False
        if p1 != p2:
            messagebox.showwarning("Password", "Passwords do not match.", parent=self)
            self.entry2.delete(0, tk.END)
            self.entry2.focus_set()
            return False
        return True

    def apply(self):
        self.password = self.entry1.get()


class P16ArchivCreator:
    """Main application window."""

    def __init__(self, root):
        self.root = root
        self.root.title(f"P16 Archive Studio v{__version__}")
        self.root.geometry("1000x850")
        self.root.minsize(720, 750)

        # Each entry is an (source_path, archive_name) tuple. The archive name
        # is the relative path stored inside the archive, preserving structure.
        self.entries = []
        # Worker threads only talk to this queue; the main thread drains it.
        self.ui = UiQueue()
        self.busy = False

        self.setup_ui()
        self.root.after(40, self._poll_ui)

    def _poll_ui(self):
        try:
            self.ui.drain()
        finally:
            try:
                self.root.after(40, self._poll_ui)
            except tk.TclError:
                pass  # window already destroyed

    def _close_window(self):
        if self.busy:
            # Closing now would stop the worker mid-write; let it finish first.
            self.status_var.set("Please wait for the running operation to finish.")
            return
        if (
            not self.studio_tools.busy
            and not self.security_manager.busy
            and not self.recovery_tools.busy
            and not self.batch_tools.busy
            and self.explorer.confirm_discard()
        ):
            self.root.destroy()

    # ------------------------------------------------------------------ UI ---
    def setup_ui(self):
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=5, pady=5)

        self.tab_main = tk.Frame(self.notebook)
        self.tab_manual = tk.Frame(self.notebook)
        self.notebook.add(self.tab_main, text="Archive & Unpack")
        self.notebook.add(self.tab_manual, text="PDF Manual (SFX-Cart)")
        self.design_editor = DesignEditor(self.notebook)
        self.notebook.add(self.design_editor, text="SFX Design Editor")
        self.explorer = ArchiveExplorer(self.notebook)
        self.notebook.add(self.explorer, text="Archive Explorer")
        self.studio_tools = StudioTools(self.notebook, self)
        self.notebook.add(self.studio_tools, text="Studio Tools")
        self.security_manager = SecurityManager(self.notebook)
        self.notebook.add(self.security_manager, text="Security Manager")
        self.recovery_tools = RecoveryTools(self.notebook, self)
        self.notebook.add(self.recovery_tools, text="Recovery & Streaming")
        self.batch_tools = BatchTools(self.notebook, self)
        self.notebook.add(self.batch_tools, text="Batch & Settings")
        self.explorer.on_archive = self.batch_tools.remember
        # All eight tabs remain reachable even on narrow screens.
        menu = tk.Menu(self.root)
        view = tk.Menu(menu, tearoff=False)
        for tab in self.notebook.tabs():
            view.add_command(label=self.notebook.tab(tab, 'text'), command=lambda t=tab: self.notebook.select(t))
        menu.add_cascade(label='View', menu=view)
        self.root.configure(menu=menu)
        self.notebook.enable_traversal()
        self.root.protocol("WM_DELETE_WINDOW", self._close_window)

        # --- Tab 1: main ---
        meta_frame = tk.LabelFrame(self.tab_main, text="Metadata (Header)", padx=10, pady=10)
        meta_frame.pack(fill="x", padx=10, pady=5)

        tk.Label(meta_frame, text="Author:").grid(row=0, column=0, sticky="w", pady=2)
        self.entry_author = tk.Entry(meta_frame, width=50)
        self.entry_author.insert(0, "john doe")
        self.entry_author.grid(row=0, column=1, sticky="ew", pady=2)

        tk.Label(meta_frame, text="Links (comma-separated):").grid(row=1, column=0, sticky="w", pady=2)
        self.entry_links = tk.Entry(meta_frame, width=50)
        self.entry_links.insert(0, "www.github.com/USER/REPO")
        self.entry_links.grid(row=1, column=1, sticky="ew", pady=2)

        tk.Label(meta_frame, text="Note:").grid(row=2, column=0, sticky="w", pady=2)
        self.entry_note = tk.Entry(meta_frame, width=50)
        self.entry_note.insert(0, "My test p16archive")
        self.entry_note.grid(row=2, column=1, sticky="ew", pady=2)

        tk.Label(meta_frame, text="Start file (optional):").grid(row=3, column=0, sticky="w", pady=2)
        self.entry_autorun = ttk.Combobox(meta_frame, width=42, values=("",))
        self.entry_autorun.set("")  # empty = extract only
        self.entry_autorun.grid(row=3, column=1, sticky="ew", pady=2)

        self.btn_detect = tk.Button(meta_frame, text="Detect", command=self.detect_starters)
        self.btn_detect.grid(row=3, column=2, padx=4)
        tk.Label(meta_frame, text=".py / .p16 / .pdf — blank: extract only", fg="#555").grid(
            row=4, column=1, sticky="w"
        )
        self.skip_cache = tk.BooleanVar(value=True)
        self.check_cache = tk.Checkbutton(
            meta_frame, text="Exclude Python caches in game SFX", variable=self.skip_cache
        )
        self.check_cache.grid(row=5, column=1, sticky="w")
        tk.Button(meta_frame, text="Edit SFX design", command=lambda: self.notebook.select(self.design_editor)).grid(
            row=5, column=2, padx=4
        )
        tk.Label(meta_frame, text="Archive compression:").grid(row=6, column=0, sticky="w", pady=2)
        self.archive_compression = ttk.Combobox(
            meta_frame, values=("AUTO", "STORE", "ZLIB", "LZMA", "BZIP2"), state="readonly", width=12
        )
        self.archive_compression.set("AUTO")
        self.archive_compression.grid(row=6, column=1, sticky="w")
        tk.Label(meta_frame, text="SFX compression:").grid(row=7, column=0, sticky="w", pady=2)
        self.sfx_compression = ttk.Combobox(meta_frame, values=("AUTO", "STORE", "ZLIB"), state="readonly", width=12)
        self.sfx_compression.set("AUTO")
        self.sfx_compression.grid(row=7, column=1, sticky="w")
        meta_frame.columnconfigure(1, weight=1)

        # File selection
        dnd_text = " (Drag & Drop active)" if DND_AVAILABLE else " (Drag & Drop inactive - see console)"
        file_frame = tk.LabelFrame(
            self.tab_main,
            text=f"Files (.txt, .json, .py, .md, .p16*){dnd_text}",
            padx=10,
            pady=10,
        )
        file_frame.pack(fill="both", expand=True, padx=10, pady=5)

        self.listbox_files = tk.Listbox(file_frame, selectmode=tk.MULTIPLE)
        self.listbox_files.pack(side="left", fill="both", expand=True)

        if DND_AVAILABLE:
            self.listbox_files.drop_target_register(DND_FILES)
            self.listbox_files.dnd_bind("<<Drop>>", self.drop_files)

        scrollbar = tk.Scrollbar(file_frame, orient="vertical")
        scrollbar.config(command=self.listbox_files.yview)
        scrollbar.pack(side="right", fill="y")
        self.listbox_files.config(yscrollcommand=scrollbar.set)

        # Packing buttons
        btn_frame = tk.Frame(self.tab_main, padx=10, pady=5)
        btn_frame.pack(fill="x")

        self.btn_add = tk.Button(btn_frame, text="Add Files", command=self.add_files, width=9)
        self.btn_add.pack(side="left", padx=2)
        self.btn_folder = tk.Button(btn_frame, text="Add Folder", command=self.add_folder)
        self.btn_folder.pack(side="left", padx=2)
        self.btn_clear = tk.Button(btn_frame, text="Clear List", command=self.clear_files, width=8)
        self.btn_clear.pack(side="left", padx=2)

        export_frame = tk.Frame(btn_frame)
        export_frame.pack(side="right")
        self.btn_sfx = tk.Button(
            export_frame,
            text="Save as SFX-Cart (.py)",
            command=self.generate_sfx_py,
            width=17,
            bg="#FF9800",
            fg="white",
        )
        self.btn_sfx.pack(side="left", padx=5)
        self.btn_pack = tk.Button(
            export_frame,
            text="Save as .p16archiv",
            command=self.generate_archive,
            width=17,
            bg="#4CAF50",
            fg="white",
        )
        self.btn_pack.pack(side="right", padx=5)

        # Unpacking
        unpack_frame = tk.LabelFrame(self.tab_main, text="Unpack Archive", padx=10, pady=10)
        unpack_frame.pack(fill="x", padx=10, pady=5)
        tk.Label(unpack_frame, text="Verify or safely unpack an archive.", fg="#555").pack(side="left")
        self.btn_unpack = tk.Button(
            unpack_frame,
            text="Unpack Archive",
            command=self.unpack_archive,
            width=20,
            bg="#2196F3",
            fg="white",
        )
        self.btn_unpack.pack(side="right", padx=5)
        self.btn_verify = tk.Button(unpack_frame, text="Verify Archive", command=self.verify_archive)
        self.btn_verify.pack(side="right", padx=5)

        # Cryptography
        crypto_frame = tk.LabelFrame(self.tab_main, text="Encryption (Hypercube7D)", padx=10, pady=10)
        crypto_frame.pack(fill="x", padx=10, pady=5)
        tk.Label(crypto_frame, text="Securely encrypt archive (.p16Xarc7d)", fg="#555").pack(side="left")
        self.btn_dec = tk.Button(
            crypto_frame,
            text="Decrypt",
            command=self.decrypt_archive,
            width=15,
            bg="#9C27B0",
            fg="white",
        )
        self.btn_dec.pack(side="right", padx=5)
        self.btn_enc = tk.Button(
            crypto_frame,
            text="Encrypt",
            command=self.encrypt_archive,
            width=15,
            bg="#673AB7",
            fg="white",
        )
        self.btn_enc.pack(side="right", padx=5)
        if not crypto.CRYPTO_AVAILABLE:
            tk.Label(crypto_frame, text="\u26a0\ufe0f Crypto modules missing!", fg="red").pack(side="right", padx=10)

        # Progress bar + status
        progress_frame = tk.Frame(self.tab_main, padx=10, pady=5)
        progress_frame.pack(fill="x", side="bottom")
        self.status_var = tk.StringVar(value="Ready.")
        tk.Label(progress_frame, textvariable=self.status_var, anchor="w", fg="#333").pack(fill="x")
        self.progress_var = tk.DoubleVar()
        self.progress_bar = ttk.Progressbar(progress_frame, variable=self.progress_var, maximum=100)
        self.progress_bar.pack(fill="x", pady=2)

        # --- Tab 2: PDF manual ---
        manual_info = (
            "Here you can customize the py-16 manual that is inserted during the generation of the SFX-Cart (.py).\n"
            "If you load the cart into py-16 and export it as a PDF (F7), "
            "this information will be printed on the cover."
        )
        tk.Label(self.tab_manual, text=manual_info, justify="left", wraplength=550, fg="#555").pack(
            padx=10, pady=10, anchor="w"
        )
        self.text_manual = tk.Text(self.tab_manual, wrap="word", font=("Courier New", 10))
        self.text_manual.pack(fill="both", expand=True, padx=10, pady=10)
        self.text_manual.insert("1.0", sfx.DEFAULT_MANUAL)
        self.batch_tools.apply_settings()

    # ------------------------------------------------------- threading glue ---
    def _set_ui_state(self, state):
        """Lock or unlock the controls to prevent re-entrant operations."""
        buttons = [
            self.btn_add,
            self.btn_clear,
            self.btn_sfx,
            self.btn_pack,
            self.btn_unpack,
            self.btn_verify,
            self.btn_enc,
            self.btn_dec,
            self.btn_folder,
            self.btn_detect,
            self.check_cache,
            self.entry_autorun,
        ]
        for btn in buttons:
            try:
                btn.config(state=state)
            except tk.TclError:
                pass
        self.listbox_files.config(state=state)
        for control in (self.archive_compression, self.sfx_compression):
            control.config(state="disabled" if state == "disabled" else "readonly")

    def safe_update_progress(self, value):
        # Any thread; coalesced so per-chunk callbacks cannot flood Tk.
        self.ui.set_value('progress', self.progress_var.set, value)

    def safe_update_status(self, text):
        self.ui.set_value('status', self.status_var.set, text)

    def _run_async(self, target):
        self.busy = True

        def run():
            try:
                target()
            finally:
                self.ui.post(setattr, self, 'busy', False)

        threading.Thread(target=run, daemon=True).start()

    # ----------------------------------------------------- file operations ---
    def _add_entry(self, src, arcname):
        """De-duplicate by source path and show the archive name in the list."""
        src = os.path.normpath(src)
        if any(src == existing for existing, _ in self.entries):
            return
        arcname = archive.norm_arcname(arcname)
        if not arcname:
            return
        self.entries.append((src, arcname))
        self.listbox_files.insert(tk.END, arcname)

    def _add_folder(self, folder, include_root=False):
        base = os.path.dirname(folder) if include_root else folder
        for root_dir, dirs, filenames in os.walk(folder):
            dirs.sort()
            for filename in sorted(filenames):
                full_path = os.path.normpath(os.path.join(root_dir, filename))
                self._add_entry(full_path, os.path.relpath(full_path, base))

    def add_folder(self):
        folder = filedialog.askdirectory(title="Select game / project folder")
        if folder:
            self._add_folder(folder)
            self._refresh_starters()

    def _refresh_starters(self):
        # Cheap update after adding files; static inspection happens on Detect.
        used, names = archive._UniqueNames(), []
        for _, name in self.entries:
            name = used.unique(name)
            used.add(name)
            if name.lower().endswith((".py", ".p16", ".pdf")) and not sfx.is_cache(name):
                names.append(name)
        self.entry_autorun.config(values=("", *names))

    def detect_starters(self):
        candidates = sfx.discover_entries(self.entries)
        self.entry_autorun.config(values=("", *(name for name, mode in candidates)))
        if len(candidates) == 1:
            self.entry_autorun.set(candidates[0][0])
        elif candidates:
            messagebox.showinfo("Start files", "Multiple candidates found. Select one from the start file list.")
        else:
            messagebox.showinfo(
                "Start files", "No conventional py16 starter or native cart found. Leave blank for extract only."
            )

    def drop_files(self, event):
        """Handle files and folders added via drag & drop."""
        # tk.splitlist handles paths with spaces that Tkinter wraps in {}.
        for item in self.root.tk.splitlist(event.data):
            item = os.path.normpath(item)
            if os.path.isfile(item):
                self._add_entry(item, os.path.basename(item))
            elif os.path.isdir(item):
                # Keep the relative path (including the dropped folder name) so
                # the directory structure survives the round trip.
                self._add_folder(item, include_root=True)
        self._refresh_starters()

    def add_files(self):
        filetypes = [
            ("Supported Files", "*.txt *.json *.py *.md *.p16*"),
            ("Text Files", "*.txt"),
            ("JSON Files", "*.json"),
            ("Python Files", "*.py"),
            ("Markdown Files", "*.md"),
            ("P16 Files", "*.p16*"),
            ("All Files", "*.*"),
        ]
        for file in filedialog.askopenfilenames(title="Select Files", filetypes=filetypes):
            self._add_entry(file, os.path.basename(file))
        self._refresh_starters()

    def clear_files(self):
        self.entries.clear()
        self.listbox_files.delete(0, tk.END)
        self.entry_autorun.set("")
        self._refresh_starters()

    # ------------------------------------------------------------- packing ---
    def generate_archive(self):
        if not self.entries:
            messagebox.showwarning("No Files", "Please add files first.")
            return

        author = self.entry_author.get().strip()
        note = self.entry_note.get().strip()
        links_raw = self.entry_links.get().split(",")
        entries_copy = list(self.entries)
        compression = self.archive_compression.get()

        save_path = filedialog.asksaveasfilename(
            title="Save archive as",
            defaultextension=".p16archiv",
            filetypes=[("P16 Archive", "*.p16archiv")],
        )
        if not save_path:
            return

        self._set_ui_state("disabled")
        self.progress_bar.config(mode="determinate")
        self.safe_update_progress(0)

        def task():
            try:
                pack_file(
                    entries_copy,
                    save_path,
                    author,
                    note,
                    links_raw,
                    compression=compression,
                    overwrite=True,
                    deduplicate=True,
                    progress_cb=self.safe_update_progress,
                    status_cb=self.safe_update_status,
                )
                self.safe_update_progress(100)
                self.ui.post(messagebox.showinfo, "Success", f"Archive saved:\n{save_path}")
            except Exception as exc:
                self.ui.post(messagebox.showerror, "Error", str(exc))
            finally:
                self.ui.post(self._set_ui_state, "normal")
                self.safe_update_status("Ready.")
                self.safe_update_progress(0)

        self._run_async(task)

    def generate_sfx_py(self):
        if not self.entries:
            messagebox.showwarning("No Files", "Please add files first.")
            return

        author = self.entry_author.get().strip()
        note = self.entry_note.get().strip()
        links_raw = self.entry_links.get().split(",")
        autorun_file = self.entry_autorun.get().strip()
        exclude_cache = self.skip_cache.get()
        compression = self.sfx_compression.get()
        try:
            design = self.design_editor.get_design()
        except ValueError as exc:
            messagebox.showerror("SFX Design", str(exc), parent=self.root)
            self.notebook.select(self.design_editor)
            return
        entries_copy = list(self.entries)
        raw_manual = self.text_manual.get("1.0", tk.END).strip()

        save_path = filedialog.asksaveasfilename(
            title="Save Self-Extracting Cart as",
            defaultextension=".py",
            filetypes=[("Python Cart", "*.py")],
        )
        if not save_path:
            return

        self._set_ui_state("disabled")
        self.progress_bar.config(mode="determinate")
        self.safe_update_progress(0)

        def task():
            try:
                content = archive.build_archive(
                    entries_copy,
                    author,
                    note,
                    links_raw,
                    progress_cb=self.safe_update_progress,
                    status_cb=self.safe_update_status,
                )
                self.safe_update_status("Generating SFX script...")
                script = sfx.build_sfx_script(
                    content,
                    autorun_file,
                    raw_manual,
                    exclude_cache=exclude_cache,
                    design=design,
                    compression=compression,
                )
                self.safe_update_status("Writing script to disk...")
                for source, _ in entries_copy:
                    require_distinct(source, save_path)
                write_text(save_path, script)
                self.safe_update_progress(100)
                self.ui.post(messagebox.showinfo, "Success", f"SFX-Cart saved:\n{save_path}")
            except Exception as exc:
                self.ui.post(messagebox.showerror, "Error", str(exc))
            finally:
                self.ui.post(self._set_ui_state, "normal")
                self.safe_update_status("Ready.")
                self.safe_update_progress(0)

        self._run_async(task)

    # ----------------------------------------------------------- unpacking ---
    def verify_archive(self):
        path = filedialog.askopenfilename(
            title="Select archive to verify", filetypes=[("P16 Archive", "*.p16archiv"), ("All Files", "*.*")]
        )
        if not path:
            return
        self._set_ui_state("disabled")
        self.safe_update_progress(0)

        def task():
            try:
                info = streaming.verify_file(
                    path, progress_cb=self.safe_update_progress, status_cb=self.safe_update_status
                )
                msg = (
                    f"Valid archive: {info.file_count} files, {info.total_bytes:,} bytes.\n"
                    f"Format: v{info.format_version}; packed payload: {info.packed_bytes:,} bytes (before Base64).\n"
                    f"All file hashes and global data hash verified.\nSHA-256: {info.data_hash}"
                )
                self.ui.post(messagebox.showinfo, "Verification passed", msg)
            except Exception as exc:
                self.ui.post(messagebox.showerror, "Verification failed", str(exc))
            finally:
                self.ui.post(self._set_ui_state, "normal")
                self.safe_update_status("Ready.")
                self.safe_update_progress(0)

        self._run_async(task)

    def unpack_archive(self):
        archive_path = filedialog.askopenfilename(
            title="Select archive to unpack",
            filetypes=[("P16 Archive", "*.p16archiv"), ("P16 Files", "*.p16*"), ("All Files", "*.*")],
        )
        if not archive_path:
            return

        dest_dir = filedialog.askdirectory(title="Select target folder for extracted files")
        if not dest_dir:
            return

        self._set_ui_state("disabled")
        self.progress_bar.config(mode="determinate")
        self.safe_update_progress(0)

        def task():
            try:
                self.safe_update_status("Reading archive file...")
                result = streaming.extract_file(
                    archive_path,
                    dest_dir,
                    progress_cb=self.safe_update_progress,
                    status_cb=self.safe_update_status,
                )

                msg = f"{result.extracted} new files extracted; {result.reused} identical files reused.\n{dest_dir}"
                if result.integrity_failures:
                    msg += "\n\n\u26a0\ufe0f Integrity check failed (skipped):\n - " + "\n - ".join(
                        result.integrity_failures
                    )
                if result.blocked_paths:
                    msg += "\n\n\U0001f6d1 Unsafe paths blocked (path traversal):\n - " + "\n - ".join(
                        result.blocked_paths
                    )

                if result.had_warnings:
                    self.ui.post(messagebox.showwarning, "Completed with warnings", msg)
                else:
                    self.ui.post(messagebox.showinfo, "Success", msg)
            except Exception as exc:
                self.ui.post(messagebox.showerror, "Error", f"The archive could not be processed:\n{exc}")
            finally:
                self.ui.post(self._set_ui_state, "normal")
                self.safe_update_status("Ready.")
                self.safe_update_progress(0)

        self._run_async(task)

    # -------------------------------------------------------- cryptography ---
    def encrypt_archive(self):
        if not crypto.CRYPTO_AVAILABLE:
            messagebox.showerror("Error", "The Hypercube7D crypto modules could not be loaded.")
            return

        in_path = filedialog.askopenfilename(title="Select archive to encrypt")
        if not in_path:
            return
        password = _NewPasswordDialog(self.root, title="Set Encryption Password").password
        if not password:
            return
        out_path = filedialog.asksaveasfilename(
            title="Save encrypted archive as",
            defaultextension=".p16Xarc7d",
            filetypes=[("P16 Encrypted Archive", "*.p16Xarc7d")],
        )
        if not out_path:
            return

        self._set_ui_state("disabled")
        self.progress_bar.config(mode="determinate")
        self.safe_update_progress(0)
        self.safe_update_status("Encrypting archive...")

        def task():
            try:
                crypto.encrypt_file(in_path, out_path, password, progress_cb=self.safe_update_progress)
                self.safe_update_progress(100)
                self.ui.post(messagebox.showinfo, "Success", f"Archive encrypted:\n{out_path}")
            except Exception as exc:
                self.ui.post(messagebox.showerror, "Error", f"Encryption failed:\n{exc}")
            finally:
                self.ui.post(self._set_ui_state, "normal")
                self.safe_update_status("Ready.")
                self.safe_update_progress(0)

        self._run_async(task)

    def decrypt_archive(self):
        if not crypto.CRYPTO_AVAILABLE:
            messagebox.showerror("Error", "The Hypercube7D crypto modules could not be loaded.")
            return

        in_path = filedialog.askopenfilename(
            title="Select archive to decrypt",
            filetypes=[("P16 Encrypted Archive", "*.p16Xarc7d"), ("All Files", "*.*")],
        )
        if not in_path:
            return
        password = simpledialog.askstring("Password", "Please enter the password:", show="*")
        if not password:
            return
        out_path = filedialog.asksaveasfilename(
            title="Save decrypted archive as",
            defaultextension=".p16archiv",
            filetypes=[("P16 Archive", "*.p16archiv")],
        )
        if not out_path:
            return

        self._set_ui_state("disabled")
        self.progress_bar.config(mode="determinate")
        self.safe_update_progress(0)
        self.safe_update_status("Decrypting archive...")

        def task():
            try:
                crypto.decrypt_file(in_path, out_path, password, progress_cb=self.safe_update_progress)
                self.safe_update_progress(100)
                self.ui.post(messagebox.showinfo, "Success", f"Archive decrypted:\n{out_path}")
            except crypto.DecryptionError:
                self.ui.post(messagebox.showerror, "Access denied", "Incorrect password or corrupted file.")
            except Exception as exc:
                self.ui.post(messagebox.showerror, "Error", f"An error occurred:\n{exc}")
            finally:
                self.ui.post(self._set_ui_state, "normal")
                self.safe_update_status("Ready.")
                self.safe_update_progress(0)

        self._run_async(task)


def launch():
    """Create the root window and run the application."""
    if DND_AVAILABLE:
        root = TkinterDnD.Tk()
    else:
        root = tk.Tk()
        print("\n--- INFO ---")
        print("The module 'tkinterdnd2' is not installed. Drag & Drop is disabled.")
        print("To enable it, open your terminal/CMD and type:")
        print("    pip install tkinterdnd2")
        print("------------\n")

    P16ArchivCreator(root)
    root.mainloop()
