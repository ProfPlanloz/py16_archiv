"""Studio task panel: background verification, comparison and build profiles."""

import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from . import studio, streaming
from .formats import FILE_TYPES


class StudioTools(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=8)
        self.app = app
        self.busy = False
        self.cancel_event = threading.Event()
        self.events = queue.Queue()
        self.last_report = None
        self.buttons = []
        self.status = tk.StringVar(value='Ready. Select a Studio operation.')
        self.progress = tk.DoubleVar()
        self.elapsed = tk.StringVar(value='')
        row = ttk.Frame(self)
        row.pack(fill='x')
        for title, action in [
            ('Batch verify…', self.batch_dialog),
            ('Compare archives…', self.diff_dialog),
            ('Save report…', self.export_report),
        ]:
            b = ttk.Button(row, text=title, command=action)
            b.pack(side='left', padx=3, pady=3)
            self.buttons.append(b)
        profiles = ttk.LabelFrame(self, text='Build profiles', padding=6)
        profiles.pack(fill='x', pady=8)
        for title, action in [('Save current settings…', self.save_profile), ('Load settings…', self.load_profile)]:
            b = ttk.Button(profiles, text=title, command=action)
            b.pack(side='left', padx=3)
            self.buttons.append(b)
        ttk.Label(
            self,
            text='Profiles store metadata, entrypoint, compression and cache policy, not source files or passwords.',
            wraplength=670,
        ).pack(fill='x')
        status = ttk.Frame(self)
        status.pack(fill='x', pady=8)
        ttk.Label(status, textvariable=self.status, wraplength=560).pack(side='left', fill='x', expand=True)
        self.cancel_btn = ttk.Button(status, text='Cancel', command=self.request_cancel, state='disabled')
        self.cancel_btn.pack(side='right')
        ttk.Progressbar(self, variable=self.progress, maximum=100).pack(fill='x')
        ttk.Label(self, textvariable=self.elapsed).pack(anchor='e')
        body = ttk.Frame(self)
        body.pack(fill='both', expand=True, pady=6)
        self.tree = ttk.Treeview(body, columns=('status', 'detail'), show='tree headings', selectmode='browse')
        self.tree.heading('#0', text='Archive / member')
        self.tree.heading('status', text='Result')
        self.tree.heading('detail', text='Details')
        self.tree.column('#0', width=300)
        self.tree.column('status', width=100, stretch=False)
        self.tree.column('detail', width=270)
        bar = ttk.Scrollbar(body, command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        bar.pack(side='right', fill='y')
        self.tree.pack(side='left', fill='both', expand=True)
        self.tree.tag_configure('ok', foreground='#207638')
        self.tree.tag_configure('bad', foreground='#b03030')
        self.after(80, self.poll)

    def request_cancel(self):
        self.cancel_event.set()
        self.status.set('Cancellation requested…')
        self.cancel_btn.config(state='disabled')

    def start(self, operation):
        if self.busy:
            return
        self.busy = True
        self.cancel_event.clear()
        self.last_report = None
        self.tree.delete(*self.tree.get_children())
        self.progress.set(0)
        self.started = time.monotonic()
        self.status.set('Working…')
        for b in self.buttons:
            b.config(state='disabled')
        self.cancel_btn.config(state='normal')

        def worker():
            last = 0.0

            def progress(p):
                nonlocal last
                now = time.monotonic()
                if p >= 100 or now - last > 0.08:
                    self.events.put(('progress', p))
                    last = now

            try:
                result = operation(
                    progress,
                    lambda s: self.events.put(('status', s)),
                    self.cancel_event.is_set,
                    lambda row: self.events.put(('row', row)),
                )
                self.events.put(('done', result))
            except streaming.Cancelled:
                self.events.put(('cancelled', None))
            except Exception as exc:
                self.events.put(('error', str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def poll(self):
        for _ in range(500):
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == 'progress':
                self.progress.set(value)
            elif kind == 'status' and not self.cancel_event.is_set():
                self.status.set(value)
            elif kind == 'row':
                self.tree.insert(
                    '',
                    'end',
                    text=value['path'],
                    values=(
                        ('OK' if value['valid'] else 'FAIL'),
                        f"{value['file_count']} files, {value['total_bytes']:,} bytes"
                        if value['valid']
                        else value['error'],
                    ),
                    tags=('ok' if value['valid'] else 'bad',),
                )
            elif kind in ('done', 'cancelled', 'error'):
                self.busy = False
                for b in self.buttons:
                    b.config(state='normal')
                self.cancel_btn.config(state='disabled')
                if kind == 'done':
                    self.last_report = value
                    self.progress.set(100)
                    if value['operation'] == 'compare':
                        for group in ('added', 'removed', 'changed', 'unchanged'):
                            parent = self.tree.insert(
                                '',
                                'end',
                                text=group.capitalize(),
                                values=(len(value[group]), ''),
                                open=group != 'unchanged',
                            )
                            for path in value[group]:
                                self.tree.insert(parent, 'end', text=path, values=(group, ''))
                        self.status.set('Identical' if value['identical'] else 'Differences found')
                    else:
                        self.status.set(
                            f"Finished: {sum(r['valid'] for r in value['results'])}/{len(value['results'])} archives valid"
                        )
                elif kind == 'cancelled':
                    self.status.set('Cancelled. Completed results remain visible; no report saved.')
                else:
                    self.status.set('Error: ' + value)
        if self.busy:
            self.elapsed.set(f'{time.monotonic() - self.started:.1f} s elapsed')
        self.after(80, self.poll)

    def batch_dialog(self):
        paths = filedialog.askopenfilenames(parent=self, title='Select archives to verify', filetypes=FILE_TYPES)
        if paths:
            self.run_batch(paths)

    def run_batch(self, paths):
        self.start(
            lambda progress, status, cancel, report: {
                'operation': 'batch-verify',
                'results': studio.batch_verify(
                    paths, report=report, progress_cb=progress, status_cb=status, cancel=cancel
                ),
            }
        )

    def diff_dialog(self):
        old = filedialog.askopenfilename(parent=self, title='Old archive', filetypes=FILE_TYPES)
        if not old:
            return
        new = filedialog.askopenfilename(parent=self, title='New archive', filetypes=FILE_TYPES)
        if new:
            self.run_diff(old, new)

    def run_diff(self, old, new):
        def operation(progress, status, cancel, report):
            status('Comparing archive contents and metadata…')
            streaming.check_cancel(cancel)
            result = studio.compare(old, new)
            streaming.check_cancel(cancel)
            return {'operation': 'compare', 'old': old, 'new': new, **result}

        self.start(operation)

    def export_report(self):
        if self.last_report is None:
            messagebox.showinfo('Studio report', 'Complete an operation first.', parent=self)
            return
        path = filedialog.asksaveasfilename(
            parent=self, defaultextension='.json', filetypes=[('JSON report', '*.json')]
        )
        if path:
            try:
                studio.save_report(path, self.last_report, overwrite=True)
            except Exception as exc:
                messagebox.showerror('Report error', str(exc), parent=self)

    def current_profile(self):
        a = self.app
        return {
            'version': 1,
            'author': a.entry_author.get(),
            'note': a.entry_note.get(),
            'links': [s.strip() for s in a.entry_links.get().split(',') if s.strip()],
            'autorun': a.entry_autorun.get(),
            'archive_compression': a.archive_compression.get(),
            'sfx_compression': a.sfx_compression.get(),
            'exclude_cache': a.skip_cache.get(),
        }

    def apply_profile(self, data):
        if str(self.app.entry_autorun.cget('state')) == 'disabled':
            raise ValueError('Wait for the current archive operation to finish')
        studio.validate_profile(data)
        a = self.app
        for field, value in [
            (a.entry_author, data['author']),
            (a.entry_note, data['note']),
            (a.entry_links, ', '.join(data['links'])),
        ]:
            field.delete(0, 'end')
            field.insert(0, value)
        a.entry_autorun.set(data['autorun'])
        a.archive_compression.set(data['archive_compression'])
        a.sfx_compression.set(data['sfx_compression'])
        a.skip_cache.set(data['exclude_cache'])

    def save_profile(self):
        path = filedialog.asksaveasfilename(
            parent=self, defaultextension='.p16profile', filetypes=[('Build profile', '*.p16profile')]
        )
        if path:
            try:
                studio.save_profile(path, self.current_profile(), overwrite=True)
            except Exception as exc:
                messagebox.showerror('Profile error', str(exc), parent=self)

    def load_profile(self):
        path = filedialog.askopenfilename(
            parent=self, filetypes=[('Build profile', '*.p16profile'), ('JSON', '*.json')]
        )
        if path:
            try:
                data = studio.load_profile(path)
                if messagebox.askyesno(
                    'Load profile',
                    'Replace current build settings? Selected source files remain unchanged.',
                    parent=self,
                ):
                    self.apply_profile(data)
            except Exception as exc:
                messagebox.showerror('Profile error', str(exc), parent=self)
