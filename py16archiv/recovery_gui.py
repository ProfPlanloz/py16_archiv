"""Opt-in recovery and cancellable streaming packing workspace."""

import json
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from dataclasses import asdict
from . import packing, recovery, streaming
from .fileio import atomic_output


class RecoveryTools(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=8)
        self.app = app
        self.busy = False
        self.last_report = None
        self.events = queue.Queue()
        self.cancel_event = threading.Event()
        self.status = tk.StringVar(value='Ready')
        self.progress = tk.DoubleVar()
        self.metrics = tk.StringVar(value='')
        self.mode = tk.StringVar(value='AUTO')
        ttk.Label(
            self,
            text='Recover complete native P16 file blocks by individual SHA-256. The original archive is never repaired in place. Recovery does not establish authenticity or completeness.',
            wraplength=650,
        ).pack(fill='x', pady=6)
        toolbar = ttk.Frame(self)
        toolbar.pack(fill='x')
        self.buttons = []
        for name, action in [
            ('Scan damaged archive…', self.scan_dialog),
            ('Repair to new archive…', self.repair_dialog),
            ('Pack current file list…', self.pack_dialog),
            ('Save JSON report…', self.save_report),
        ]:
            b = ttk.Button(toolbar, text=name, command=action)
            b.pack(side='top', fill='x', pady=2)
            self.buttons.append(b)
        row = ttk.Frame(self)
        row.pack(fill='x', pady=5)
        ttk.Label(row, text='Repair / pack compression:').pack(side='left')
        self.combo = ttk.Combobox(
            row, textvariable=self.mode, values=('AUTO', 'STORE', 'ZLIB', 'LZMA', 'BZIP2'), state='readonly', width=12
        )
        self.combo.pack(side='left', padx=5)
        self.cancel_button = ttk.Button(row, text='Cancel', command=self.cancel, state='disabled')
        self.cancel_button.pack(side='right')
        ttk.Label(self, textvariable=self.status, wraplength=650).pack(fill='x')
        ttk.Progressbar(self, variable=self.progress, maximum=100).pack(fill='x', pady=4)
        ttk.Label(self, textvariable=self.metrics, wraplength=650).pack(fill='x')
        body = ttk.Frame(self)
        body.pack(fill='both', expand=True, pady=8)
        self.tree = ttk.Treeview(body, columns=('result', 'detail'), show='tree headings')
        for key, title, width in [('#0', 'Member / block', 260), ('result', 'Result', 100), ('detail', 'Details', 280)]:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width)
        bar = ttk.Scrollbar(body, command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        self.tree.pack(fill='both', expand=True)
        self.after(80, self.poll)

    def cancel(self):
        self.cancel_event.set()
        self.status.set('Cancellation requested…')
        self.cancel_button.config(state='disabled')

    def start(self, operation):
        if self.busy:
            return
        self.busy = True
        self.last_report = None
        self.cancel_event.clear()
        self.progress.set(0)
        self.metrics.set('')
        self.status.set('Working…')
        self.tree.delete(*self.tree.get_children())
        for b in self.buttons:
            b.config(state='disabled')
        self.combo.config(state='disabled')
        self.cancel_button.config(state='normal')

        def worker():
            last = {}

            def send(kind, value):
                now = time.monotonic()
                if now - last.get(kind, 0) >= 0.08 or (kind == 'progress' and value >= 100):
                    self.events.put((kind, value))
                    last[kind] = now

            try:
                report = operation(
                    lambda p: send('progress', p),
                    lambda s: send('status', s),
                    self.cancel_event.is_set,
                    lambda m: send('metrics', m),
                )
                self.events.put(('done', report))
            except streaming.Cancelled:
                self.events.put(('cancelled', None))
            except Exception as exc:
                self.events.put(('error', str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def poll(self):
        for _ in range(100):
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == 'progress':
                self.progress.set(value)
            elif kind == 'status' and not self.cancel_event.is_set():
                self.status.set(value)
            elif kind == 'metrics':
                self.metrics.set(
                    f"Source read: {value['bytes']:,}/{value['total_bytes']:,} bytes | {value['bytes_per_second'] / 1048576:.2f} MiB/s | read ETA {value['read_eta_seconds']:.1f} s (not total build ETA)"
                )
            elif kind in ('done', 'cancelled', 'error'):
                self.busy = False
                for b in self.buttons:
                    b.config(state='normal')
                self.combo.config(state='readonly')
                self.cancel_button.config(state='disabled')
                if kind == 'done':
                    self.last_report = value
                    self.progress.set(100)
                    if 'members' in value:
                        for r in value['members']:
                            self.tree.insert(
                                '',
                                'end',
                                text=r['path'] or f"Block {r['index']}",
                                values=(r['status'], r.get('reason', f"{r.get('size', 0):,} bytes")),
                            )
                        self.status.set(
                            f"Recovered {value['recovered_count']}; rejected {value['rejected_count']}. Global integrity not established."
                            + (f" Saved: {value['output']}" if value['output'] else ' No output archive created.')
                        )
                    else:
                        self.status.set(f"Created and verified {value['output']} ({value['file_count']} files)")
                elif kind == 'cancelled':
                    self.status.set('Cancelled. No new archive published.')
                else:
                    self.status.set('Error: ' + value)
        self.after(80, self.poll)

    def run_recovery(self, source, target=None):
        mode = self.mode.get()
        self.start(
            lambda p, s, c, m: recovery.recover_file(
                source, target, compression=mode, progress_cb=p, status_cb=s, cancel=c
            )
        )

    def scan_dialog(self):
        source = filedialog.askopenfilename(parent=self, filetypes=[('P16 archive', '*.p16archiv'), ('All files', '*')])
        if source:
            self.run_recovery(source)

    def repair_dialog(self):
        source = filedialog.askopenfilename(parent=self, filetypes=[('P16 archive', '*.p16archiv'), ('All files', '*')])
        if not source:
            return
        target = filedialog.asksaveasfilename(
            parent=self, defaultextension='.p16archiv', filetypes=[('P16 archive', '*.p16archiv')]
        )
        if target:
            self.run_recovery(source, target)

    def pack_dialog(self):
        a = self.app
        entries = list(a.entries)
        if not entries:
            messagebox.showinfo('Streaming pack', 'Add files in Archive & Unpack first.', parent=self)
            return
        path = filedialog.asksaveasfilename(
            parent=self, defaultextension='.p16archiv', filetypes=[('P16 archive', '*.p16archiv')]
        )
        if not path:
            return
        author = a.entry_author.get()
        note = a.entry_note.get()
        links = a.entry_links.get().split(',')
        mode = self.mode.get()

        def operation(p, s, c, m):
            info = packing.pack_file(
                entries,
                path,
                author,
                note,
                links,
                compression=mode,
                deduplicate=True,
                progress_cb=p,
                status_cb=s,
                cancel=c,
                metrics_cb=m,
            )
            return {'output': path, **asdict(info)}

        self.start(operation)

    def save_report(self):
        if self.last_report is None:
            messagebox.showinfo('Report', 'Complete an operation first.', parent=self)
            return
        path = filedialog.asksaveasfilename(
            parent=self, defaultextension='.json', filetypes=[('JSON report', '*.json')]
        )
        if path:
            try:
                with atomic_output(path, overwrite=False) as out:
                    out.write(json.dumps(self.last_report, indent=2, ensure_ascii=True).encode('utf-8'))
            except Exception as exc:
                messagebox.showerror('Report error', str(exc), parent=self)
