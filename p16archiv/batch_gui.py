"""Tkinter batch queue and preferences. Workers never touch Tk widgets."""

import queue
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
from . import batch, studio, formats
from .settings import Settings


class BatchTools(ttk.Frame):
    def __init__(self, parent, app, settings=None):
        super().__init__(parent, padding=6)
        self.app = app
        self.settings = settings or Settings()
        self.jobs = []
        self.busy = False
        self.results = {}
        self.events = queue.Queue()
        self.cancel_event = threading.Event()
        self.last_report = None
        self.buttons = []
        self.status = tk.StringVar(value='Ready. Add independent jobs to the queue.')
        self.progress = tk.DoubleVar()
        self.action = tk.StringVar(value='pack')
        self.method = tk.StringVar(value=self.settings.data['archive_compression'].lower())
        self.target = tk.StringVar(value='p16archiv')
        self.exclude = tk.BooleanVar(value=self.settings.data['exclude_cache'])
        self.stop = tk.BooleanVar(value=self.settings.data['batch_stop_on_error'])
        self.pages = ttk.Notebook(self)
        self.pages.pack(fill='both', expand=True)
        self.queue_tab = ttk.Frame(self.pages, padding=5)
        self.prefs = ttk.Frame(self.pages, padding=5)
        self.pages.add(self.queue_tab, text='Task queue')
        self.pages.add(self.prefs, text='Settings & history')
        row = ttk.Frame(self.queue_tab)
        row.pack(fill='x')
        for label, var, values in [
            ('Operation', self.action, batch.ACTIONS),
            ('Output format', self.target, formats.FORMATS),
            ('Compression', self.method, batch.MODES),
        ]:
            ttk.Label(row, text=label).pack(side='left', padx=2)
            ttk.Combobox(row, textvariable=var, values=values, state='readonly', width=13).pack(side='left', padx=2)
        row = ttk.Frame(self.queue_tab)
        row.pack(fill='x', pady=4)
        ttk.Checkbutton(row, text='Exclude Python caches when packing', variable=self.exclude).pack(side='left')
        ttk.Checkbutton(row, text='Stop on first error', variable=self.stop).pack(side='left', padx=8)

        def toolbar(parent, items):
            row = ttk.Frame(parent)
            row.pack(fill='x', pady=3)
            for label, fn in items:
                b = ttk.Button(row, text=label, command=fn)
                b.pack(side='left', padx=2)
                self.buttons.append(b)
            return row

        toolbar(
            self.queue_tab,
            [
                ('Add files…', self.add_files),
                ('Add project folder…', self.add_folder),
                ('Remove', self.remove),
                ('Up', lambda: self.move(-1)),
                ('Down', lambda: self.move(1)),
                ('Clear', self.clear),
            ],
        )
        toolbar(
            self.queue_tab,
            [
                ('Load plan…', self.load),
                ('Save plan…', self.save),
                ('Run queue', self.start),
                ('Save report…', self.export_report),
            ],
        )
        self.cancel_button = ttk.Button(
            self.queue_tab, text='Cancel running queue', command=self.cancel, state='disabled'
        )
        self.cancel_button.pack(anchor='e')
        body = ttk.Frame(self.queue_tab)
        body.pack(fill='both', expand=True)
        self.tree = ttk.Treeview(
            body, columns=('action', 'source', 'output', 'status'), show='headings', selectmode='extended'
        )
        for k, w in [('action', 85), ('source', 225), ('output', 225), ('status', 105)]:
            self.tree.heading(k, text=k.title())
            self.tree.column(k, width=w, minwidth=60)
        vertical = ttk.Scrollbar(body, command=self.tree.yview)
        self.tree.configure(yscrollcommand=vertical.set)
        vertical.pack(side='right', fill='y')
        self.tree.pack(side='left', fill='both', expand=True)
        scroll = ttk.Scrollbar(self.queue_tab, orient='horizontal', command=self.tree.xview)
        self.tree.configure(xscrollcommand=scroll.set)
        scroll.pack(fill='x')
        ttk.Progressbar(self.queue_tab, variable=self.progress, maximum=100).pack(fill='x', pady=5)
        ttk.Label(self.queue_tab, textvariable=self.status, wraplength=680).pack(fill='x')
        self.detail = tk.StringVar(value='Select a completed job to see details.')
        ttk.Label(self.queue_tab, textvariable=self.detail, wraplength=680).pack(fill='x')
        self.tree.bind('<<TreeviewSelect>>', self.show_details)
        ttk.Label(
            self.queue_tab,
            text='No overwrites. Jobs are independent; completed outputs remain after errors or cancellation. External formats use memory and may not cancel mid-job.',
            wraplength=680,
        ).pack(fill='x', pady=4)
        self.pref_vars = {}
        opts = ttk.LabelFrame(self.prefs, text='Persistent defaults', padding=5)
        opts.pack(fill='x')
        for key, label, values in [
            ('archive_compression', 'Archive compression', ('AUTO', 'STORE', 'ZLIB', 'LZMA', 'BZIP2')),
            ('sfx_compression', 'SFX compression', ('AUTO', 'STORE', 'ZLIB')),
        ]:
            row = ttk.Frame(opts)
            row.pack(fill='x')
            ttk.Label(row, text=label).pack(side='left')
            v = tk.StringVar(value=self.settings.data[key])
            self.pref_vars[key] = v
            ttk.Combobox(row, textvariable=v, values=values, state='readonly', width=12).pack(side='right')
        for key, label in [
            ('exclude_cache', 'Exclude Python caches'),
            ('batch_stop_on_error', 'Stop batch on first error'),
            ('remember_recent', 'Remember Explorer archive paths'),
            ('remember_history', 'Remember batch operation history'),
        ]:
            v = tk.BooleanVar(value=self.settings.data[key])
            self.pref_vars[key] = v
            ttk.Checkbutton(opts, text=label, variable=v).pack(anchor='w')
        toolbar(opts, [('Save defaults', self.save_settings), ('Reset settings…', self.reset)])
        ttk.Label(self.prefs, text=str(self.settings.path), wraplength=680).pack(anchor='w')
        if self.settings.error:
            self.status.set('Settings not loaded: ' + self.settings.error)
        recent = ttk.LabelFrame(self.prefs, text='Recent Explorer archives', padding=4)
        recent.pack(fill='both', expand=True, pady=4)
        self.recent_list = tk.Listbox(recent, height=5)
        self.recent_list.pack(fill='both', expand=True)
        toolbar(recent, [('Open selected', self.open_recent), ('Clear recent', lambda: self.clear_history('recent'))])
        history = ttk.LabelFrame(self.prefs, text='Local batch history (latest 100 jobs)', padding=4)
        history.pack(fill='both', expand=True)
        self.history_list = tk.Listbox(history, height=6)
        self.history_list.pack(fill='both', expand=True)
        toolbar(
            history,
            [('Clear history', lambda: self.clear_history('history')), ('Export history…', self.export_history)],
        )
        self.refresh_history()
        self.after(80, self.poll)

    def refresh_history(self):
        self.recent_list.delete(0, 'end')
        self.history_list.delete(0, 'end')
        for p in self.settings.data['recent']:
            self.recent_list.insert('end', p)
        for r in self.settings.data['history']:
            self.history_list.insert('end', f"{r['time']}  {r['action']}  {r['status']}  {r['source']}")

    def persist(self):
        try:
            self.settings.save()
        except Exception as exc:
            self.status.set('Settings not saved: ' + str(exc))
            return False
        return True

    def remember(self, path):
        if path and self.settings.data['remember_recent']:
            self.settings.recent(path)
            self.persist()
            self.refresh_history()

    def apply_settings(self):
        d = self.settings.data
        self.app.archive_compression.set(d['archive_compression'])
        self.app.sfx_compression.set(d['sfx_compression'])
        self.app.skip_cache.set(d['exclude_cache'])
        self.method.set(d['archive_compression'].lower())
        self.exclude.set(d['exclude_cache'])
        self.stop.set(d['batch_stop_on_error'])

    def save_settings(self):
        if self.busy:
            return
        self.settings.data.update({k: v.get() for k, v in self.pref_vars.items()})
        if not self.settings.data['remember_recent']:
            self.settings.data['recent'] = []
        if not self.settings.data['remember_history']:
            self.settings.data['history'] = []
        if self.persist():
            self.apply_settings()
            self.status.set('Defaults saved and applied.')
        self.refresh_history()

    def reset(self):
        if self.busy or not messagebox.askyesno(
            'Reset settings', 'Replace local settings and clear recent paths and history?', parent=self
        ):
            return
        try:
            self.settings.reset()
            for k, v in self.pref_vars.items():
                v.set(self.settings.data[k])
            self.apply_settings()
            self.refresh_history()
            self.status.set('Defaults restored.')
        except Exception as exc:
            self.error(exc)

    def clear_history(self, key):
        if self.busy:
            return
        self.settings.data[key] = []
        self.persist()
        self.refresh_history()

    def export_history(self):
        self.write_report(self.settings.data['history'])

    def open_recent(self):
        selected = self.recent_list.curselection()
        if selected and self.app.explorer.confirm_discard():
            self.app.notebook.select(self.app.explorer)
            self.app.explorer.open_path(self.settings.data['recent'][selected[0]])

    def error(self, exc):
        messagebox.showerror('Batch operations', str(exc), parent=self)

    def show_details(self, event=None):
        selected = self.tree.selection()
        row = self.results.get(selected[0]) if len(selected) == 1 else None
        self.detail.set(
            (row.get('error') or row.get('reason') or str(row.get('result', {})))[:600]
            if row
            else 'Select a completed job to see details.'
        )

    def refresh(self):
        self.results = {}
        self.detail.set('Select a completed job to see details.')
        self.tree.delete(*self.tree.get_children())
        for i, j in enumerate(self.jobs):
            self.tree.insert('', 'end', iid=str(i), values=(j.action, j.source, j.output, 'Queued'))

    def add_sources(self, sources):
        if self.busy or not sources:
            return
        action = self.action.get()
        dest = None
        if action != 'verify':
            dest = filedialog.askdirectory(parent=self, title='Select existing output directory')
            if not dest:
                return
        try:
            new = batch.make_jobs(
                action,
                sources,
                dest,
                target_format=self.target.get(),
                method=self.method.get(),
                exclude_cache=self.exclude.get(),
            )
            self.jobs = batch.preflight(self.jobs + new)
            self.refresh()
        except Exception as exc:
            self.error(exc)

    def add_files(self):
        self.add_sources(
            filedialog.askopenfilenames(
                parent=self,
                filetypes=[('All files', '*')] if self.action.get() in ('pack', 'sign') else formats.FILE_TYPES,
            )
        )

    def add_folder(self):
        if self.action.get() != 'pack':
            return self.error('Project folders can be added to pack jobs only.')
        p = filedialog.askdirectory(parent=self, title='Select project folder')
        if p:
            self.add_sources([p])

    def remove(self):
        if self.busy:
            return
        sel = {int(i) for i in self.tree.selection()}
        self.jobs = [j for i, j in enumerate(self.jobs) if i not in sel]
        self.refresh()

    def move(self, delta):
        if self.busy:
            return
        sel = self.tree.selection()
        if len(sel) != 1:
            return
        i = int(sel[0])
        n = i + delta
        if 0 <= n < len(self.jobs):
            self.jobs[i], self.jobs[n] = self.jobs[n], self.jobs[i]
            self.refresh()
            self.tree.selection_set(str(n))

    def clear(self):
        if not self.busy:
            self.jobs = []
            self.refresh()

    def load(self):
        p = filedialog.askopenfilename(parent=self, filetypes=[('Batch plan', '*.p16batch'), ('All files', '*')])
        if p:
            try:
                jobs = batch.load_plan(p)
                if self.jobs and not messagebox.askyesno('Load plan', 'Replace the current queue?', parent=self):
                    return
                self.jobs = jobs
                self.refresh()
                self.status.set('Plan loaded. Review jobs before running.')
            except Exception as exc:
                self.error(exc)

    def save(self):
        p = filedialog.asksaveasfilename(
            parent=self, defaultextension='.p16batch', filetypes=[('Batch plan', '*.p16batch')]
        )
        if p:
            try:
                batch.save_plan(p, self.jobs)
                self.status.set('Plan saved.')
            except Exception as exc:
                self.error(exc)

    def write_report(self, data):
        p = filedialog.asksaveasfilename(parent=self, defaultextension='.json', filetypes=[('JSON report', '*.json')])
        if p:
            try:
                studio.save_report(p, data)
                self.status.set('Report saved.')
            except Exception as exc:
                self.error(exc)

    def export_report(self):
        if self.last_report is None:
            return self.error('Run a queue first.')
        self.write_report(self.last_report)

    def cancel(self):
        self.cancel_event.set()
        self.cancel_button.configure(state='disabled')
        self.status.set('Cancellation requested…')

    def start(self):
        if self.busy:
            return
        private = None
        password = None
        try:
            jobs = batch.preflight(self.jobs)
        except Exception as exc:
            return self.error(exc)
        if any(j.action == 'sign' for j in jobs):
            private = filedialog.askopenfilename(parent=self, title='Select encrypted Ed25519 private key')
            if not private:
                return
            password = simpledialog.askstring('Private key password', 'Password (not saved):', show='*', parent=self)
            if not password:
                return
        try:
            jobs = batch.preflight(jobs, private)
        except Exception as exc:
            return self.error(exc)
        if not messagebox.askyesno(
            'Run queue',
            f'Run {len(jobs)} independent jobs? Existing outputs will not be overwritten. External export loses native metadata.',
            parent=self,
        ):
            return
        self.busy = True
        self.cancel_event.clear()
        self.last_report = None
        self.refresh()
        self.progress.set(0)
        for b in self.buttons:
            b.configure(state='disabled')
        self.cancel_button.configure(state='normal')
        stop = self.stop.get()
        self.status.set('Running queue…')

        def worker():
            last = 0.0

            def progress(p):
                nonlocal last
                now = time.monotonic()
                if p >= 100 or now - last >= 0.08:
                    self.events.put(('progress', p))
                    last = now

            try:
                result = batch.run_jobs(
                    jobs,
                    private_key=private,
                    password=password.encode('utf-8') if password else None,
                    stop_on_error=stop,
                    report=lambda r: self.events.put(('row', r)),
                    progress_cb=progress,
                    status_cb=lambda s: self.events.put(('status', s)),
                    cancel=self.cancel_event.is_set,
                )
                self.events.put(('done', result))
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
                key = str(value['index'] - 1)
                self.results[key] = value
                self.tree.set(key, 'status', value['status'])
                self.settings.record(value)
                self.show_details()
            elif kind in ('done', 'error'):
                self.busy = False
                self.cancel_button.configure(state='disabled')
                for b in self.buttons:
                    b.configure(state='normal')
                if kind == 'done':
                    self.last_report = value
                    count = sum(r['status'] == 'ok' for r in value['results'])
                    self.status.set(
                        f"Finished: {count}/{len(value['results'])} succeeded"
                        + (' (cancelled)' if value['cancelled'] else '')
                    )
                else:
                    self.status.set('Queue error: ' + value)
                if self.settings.data['remember_history']:
                    self.persist()
                self.refresh_history()
        self.after(80, self.poll)
