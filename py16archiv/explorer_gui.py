"""Tkinter Archive Explorer: a searchable working copy, with safe save/extract."""

import os
import posixpath
import queue
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

from .explorer import ArchiveDocument, preview
from .formats import FILE_TYPES, format_for


class MetadataDialog(simpledialog.Dialog):
    def __init__(self, parent, meta):
        self.meta = meta
        super().__init__(parent, 'Archive metadata')

    def body(self, master):
        ttk.Label(master, text='Author').grid(row=0, column=0, sticky='nw', padx=4, pady=4)
        self.author = ttk.Entry(master, width=48)
        self.author.insert(0, self.meta.author)
        self.author.grid(row=0, column=1, sticky='ew', padx=4, pady=4)
        ttk.Label(master, text='Note').grid(row=1, column=0, sticky='nw', padx=4, pady=4)
        self.note = tk.Text(master, width=48, height=5, wrap='word')
        self.note.insert('1.0', self.meta.note)
        self.note.grid(row=1, column=1, padx=4, pady=4)
        ttk.Label(master, text='Links\n(one per line)').grid(row=2, column=0, sticky='nw', padx=4, pady=4)
        self.links = tk.Text(master, width=48, height=5, wrap='word')
        self.links.insert('1.0', '\n'.join(self.meta.links))
        self.links.grid(row=2, column=1, padx=4, pady=4)
        ttk.Label(master, text='Created: ' + self.meta.creation_date).grid(row=3, column=1, sticky='w')
        return self.author

    def apply(self):
        self.result = (
            self.author.get(),
            self.note.get('1.0', 'end-1c'),
            [s.strip() for s in self.links.get('1.0', 'end-1c').splitlines() if s.strip()],
        )


class ArchiveExplorer(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent, padding=8)
        self.document = None
        self.on_archive = lambda path: None
        self.busy = False
        self.buttons = []
        self.status = tk.StringVar(value='Open a P16, ZIP or TAR archive to inspect it.')
        self.summary = tk.StringVar(value='No archive open')
        self.query = tk.StringVar()
        self.mode = tk.StringVar(value='AUTO')
        self.preview_title = tk.StringVar(value='Select a file for a read-only preview.')
        self._visible = {}
        self._build_ui()
        self.query.trace_add('write', lambda *_: self.refresh())
        self._controls()

    def _button(self, parent, label, cmd, needs_document=True):
        b = ttk.Button(parent, text=label, command=cmd)
        b.pack(side='left', padx=(0, 4), pady=2)
        self.buttons.append((b, needs_document))
        return b

    def _build_ui(self):
        toolbar = ttk.Frame(self)
        toolbar.pack(fill='x')
        self._button(toolbar, 'Open archive', self.open_dialog, False)
        self._button(toolbar, 'Save', self.save_current)
        self._button(toolbar, 'Save As…', self.save_as)
        self._button(toolbar, 'Verify source', self.verify)
        self._button(toolbar, 'Close', self.close_archive)
        tools = ttk.Frame(self)
        tools.pack(fill='x')
        self._button(tools, 'Add files', self.add_files)
        self._button(tools, 'Add folder', self.add_folder)
        self._button(tools, 'Rename / move', self.rename)
        self._button(tools, 'Remove', self.remove)
        self._button(tools, 'Metadata…', self.metadata)
        tools2 = ttk.Frame(self)
        tools2.pack(fill='x')
        self._button(tools2, 'Extract selected', self.extract_selected)
        self._button(tools2, 'Extract all', self.extract_all)
        ttk.Label(tools2, text='Save compression:').pack(side='left', padx=(6, 3))
        self.compression = ttk.Combobox(
            tools2, textvariable=self.mode, values=('AUTO', 'STORE', 'ZLIB', 'LZMA', 'BZIP2'), state='readonly', width=8
        )
        self.compression.pack(side='left')
        self._button(tools2, 'Recompress…', self.save_as)
        search = ttk.Frame(self)
        search.pack(fill='x', pady=(6, 3))
        ttk.Label(search, text='Search paths:').pack(side='left', padx=(0, 4))
        self.search_entry = ttk.Entry(search, textvariable=self.query)
        self.search_entry.pack(side='left', fill='x', expand=True)
        self._button(search, 'Clear', lambda: self.query.set(''))
        ttk.Label(self, textvariable=self.summary, wraplength=680, justify='left').pack(fill='x', pady=4)
        panes = ttk.Panedwindow(self, orient='vertical')
        panes.pack(fill='both', expand=True)
        tree_frame = ttk.Frame(panes)
        panes.add(tree_frame, weight=3)
        self.tree = ttk.Treeview(tree_frame, columns=('original', 'packed', 'codec', 'ratio'), selectmode='extended')
        self.tree.heading('#0', text='Name / directory')
        self.tree.column('#0', width=250, minwidth=120)
        for name, title, width in [
            ('original', 'Original (B)', 100),
            ('packed', 'Packed (B)', 100),
            ('codec', 'Codec', 75),
            ('ratio', 'Saved', 65),
        ]:
            self.tree.heading(name, text=title)
            self.tree.column(name, width=width, minwidth=55, anchor='e' if name != 'codec' else 'center', stretch=False)
        sy = ttk.Scrollbar(tree_frame, orient='vertical', command=self.tree.yview)
        sx = ttk.Scrollbar(tree_frame, orient='horizontal', command=self.tree.xview)
        self.tree.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
        self.tree.grid(row=0, column=0, sticky='nsew')
        sy.grid(row=0, column=1, sticky='ns')
        sx.grid(row=1, column=0, sticky='ew')
        tree_frame.rowconfigure(0, weight=1)
        tree_frame.columnconfigure(0, weight=1)
        self.tree.bind('<<TreeviewSelect>>', lambda _: self.show_preview())
        preview_frame = ttk.LabelFrame(panes, text='File preview (read-only)', padding=4)
        panes.add(preview_frame, weight=2)
        ttk.Label(preview_frame, textvariable=self.preview_title, wraplength=670, justify='left').pack(fill='x', pady=3)
        text_frame = ttk.Frame(preview_frame)
        text_frame.pack(fill='both', expand=True)
        self.preview = tk.Text(text_frame, height=9, wrap='none', font='TkFixedFont', state='disabled')
        y = ttk.Scrollbar(text_frame, command=self.preview.yview)
        x = ttk.Scrollbar(text_frame, orient='horizontal', command=self.preview.xview)
        self.preview.configure(yscrollcommand=y.set, xscrollcommand=x.set)
        self.preview.grid(row=0, column=0, sticky='nsew')
        y.grid(row=0, column=1, sticky='ns')
        x.grid(row=1, column=0, sticky='ew')
        text_frame.rowconfigure(0, weight=1)
        text_frame.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(self, mode='indeterminate')
        self.progress.pack(fill='x', pady=(6, 2))
        ttk.Label(self, textvariable=self.status, wraplength=680, justify='left').pack(fill='x')

    def _controls(self):
        for b, needs_doc in self.buttons:
            b.configure(state='disabled' if self.busy or (needs_doc and self.document is None) else 'normal')
        self.search_entry.configure(state='disabled' if self.busy or self.document is None else 'normal')
        self.compression.configure(state='disabled' if self.busy or self.document is None else 'readonly')

    def _task(self, label, fn, done):
        if self.busy:
            return
        self.busy = True
        self.status.set(label)
        self._controls()
        self.progress.start(12)
        results = queue.Queue()

        def work():
            try:
                results.put((True, fn()))
            except Exception as exc:
                results.put((False, exc))

        def poll():
            try:
                ok, value = results.get_nowait()
            except queue.Empty:
                self.after(40, poll)
                return
            self.busy = False
            self.progress.stop()
            self._controls()
            if ok:
                done(value)
            else:
                self.status.set('Failed: ' + str(value))
                messagebox.showerror('Archive Explorer', str(value), parent=self)

        threading.Thread(target=work, daemon=True).start()
        self.after(40, poll)

    def confirm_discard(self):
        if self.busy:
            messagebox.showinfo('Archive Explorer', 'An archive operation is in progress.', parent=self)
            return False
        return not (self.document and self.document.dirty) or messagebox.askyesno(
            'Unsaved changes', 'Discard unsaved archive changes?', parent=self
        )

    def open_dialog(self):
        path = filedialog.askopenfilename(parent=self, title='Open archive', filetypes=FILE_TYPES)
        if path and self.confirm_discard():
            self.open_path(path)

    def open_path(self, path):
        self._task('Opening and verifying archive…', lambda: ArchiveDocument.open(path), self._opened)

    def _opened(self, doc):
        self.document = doc
        self.mode.set('STORE' if doc.info.format_version == 1 else 'AUTO')
        self.query.set('')
        self.refresh()
        self._controls()
        self.status.set('Archive verified. Edits are kept in memory until saved.')
        self.on_archive(doc.source)

    def close_archive(self):
        if self.confirm_discard():
            self.document = None
            self.query.set('')
            self.refresh()
            self._controls()
            self.status.set('No archive open.')

    def refresh(self):
        # Do not rebuild from a document while a worker is modifying it.
        if self.busy:
            return
        opened = {
            i
            for i in self._visible
            if self._visible[i][0] == 'dir' and self.tree.exists(i) and self.tree.item(i, 'open')
        }
        selected = self.tree.selection()
        children = self.tree.get_children()
        if children:
            self.tree.delete(*children)
        self._visible = {}
        doc = self.document
        if doc is None:
            self.summary.set('No archive open')
            self.show_preview()
            return
        records = doc.matching(self.query.get())
        # Folder rows are implicit; they are not stored as archive entries.
        for rec in sorted(records, key=lambda r: r.path.casefold()):
            parent = ''
            parts = rec.path.split('/')
            for i, part in enumerate(parts[:-1], 1):
                path = '/'.join(parts[:i])
                iid = 'd:' + path
                if not self.tree.exists(iid):
                    self.tree.insert(
                        parent,
                        'end',
                        iid=iid,
                        text=part + '/',
                        open=(iid in opened or bool(self.query.get()) or not opened),
                    )
                    self._visible[iid] = ('dir', path)
                parent = iid
            iid = 'f:' + rec.path
            packed = rec.packed_size
            saved = '—' if packed is None or not rec.contents else f'{(1 - packed / len(rec.contents)) * 100:.1f}%'
            self.tree.insert(
                parent,
                'end',
                iid=iid,
                text=parts[-1],
                values=(
                    f'{len(rec.contents):,}',
                    '—' if packed is None else f'{packed:,}',
                    rec.compression.upper() if packed is not None or doc.source_format != 'p16archiv' else 'NEW',
                    saved,
                ),
            )
            self._visible[iid] = ('file', rec.path)
        remaining = [i for i in selected if self.tree.exists(i)]
        if remaining:
            self.tree.selection_set(remaining)
        total = sum(len(r.contents) for r in doc.records)
        packed = sum(r.packed_size or 0 for r in doc.records)
        pending = sum(r.packed_size is None for r in doc.records)
        packed_label = (
            'unknown per member' if pending and doc.source_format.startswith('tar.') else f'{packed:,} packed bytes'
        )
        format_label = (
            f'P16 v{doc.info.format_version}' if doc.source_format == 'p16archiv' else doc.source_format.upper()
        )
        self.summary.set(
            f'{os.path.basename(doc.source or "Archive")} {"* UNSAVED" if doc.dirty else "— verified"}\n'
            f'{len(records)}/{len(doc.records)} files shown · {total:,} original bytes · {packed_label}'
            f'{" (excluding unknown sizes)" if pending else ""} · Source format {format_label}\nAuthor: {doc.metadata.author}'
        )
        self.show_preview()

    def _selected_names(self):
        names = set()
        visible_files = [path for kind, path in self._visible.values() if kind == 'file']
        for iid in self.tree.selection():
            if iid not in self._visible:
                continue
            kind, path = self._visible[iid]
            if kind == 'file':
                names.add(path)
            else:
                names.update(p for p in visible_files if p.startswith(path + '/'))
        return names

    def show_preview(self):
        if self.busy:
            return
        names = self._selected_names()
        self.preview.configure(state='normal')
        self.preview.delete('1.0', 'end')
        if self.document and len(names) == 1:
            rec = self.document.get(next(iter(names)))
            kind, value = preview(rec)
            self.preview_title.set(f'{rec.path} — {kind} · {len(rec.contents):,} bytes\nSHA-256: {rec.stored_hash}')
            self.preview.insert('1.0', value)
        elif names:
            self.preview_title.set(
                f'{len(names)} files selected. Folder selection includes matching visible files only.'
            )
        else:
            self.preview_title.set('Select a file for a read-only preview.')
        self.preview.configure(state='disabled')

    def _prefix(self):
        current = self.tree.selection()
        default = ''
        if len(current) == 1:
            kind, path = self._visible[current[0]]
            default = path if kind == 'dir' else posixpath.dirname(path)
        return simpledialog.askstring(
            'Archive directory',
            'Destination directory inside archive (blank = root):',
            initialvalue=default,
            parent=self,
        )

    def _add(self, entries):
        self._task(
            'Reading new files…',
            lambda: self.document.add(entries),
            lambda _: self._changed('Files added. Save to publish changes.'),
        )

    def add_files(self):
        paths = filedialog.askopenfilenames(parent=self, title='Add files')
        if not paths:
            return
        prefix = self._prefix()
        if prefix is not None:
            self._add([(p, (prefix + '/' if prefix else '') + os.path.basename(p)) for p in paths])

    def add_folder(self):
        folder = filedialog.askdirectory(parent=self, title='Add folder')
        if not folder:
            return
        prefix = self._prefix()
        if prefix is None:
            return

        def work():
            entries = []
            if os.path.islink(folder):
                raise ValueError('Symbolic-link source folders are not supported')

            def onerror(exc):
                raise exc

            for root, dirs, files in os.walk(folder, onerror=onerror):
                if any(os.path.islink(os.path.join(root, d)) for d in dirs):
                    raise ValueError('Symbolic-link source folders are not supported')
                for name in sorted(files):
                    p = os.path.join(root, name)
                    relative = os.path.relpath(p, folder).replace(os.sep, '/')
                    entries.append((p, (prefix + '/' if prefix else '') + relative))
                dirs.sort()
            if not entries:
                raise ValueError('No files found; empty directories are not stored')
            self.document.add(entries)

        self._task('Reading folder…', work, lambda _: self._changed('Folder files added. Save to publish changes.'))

    def _changed(self, msg):
        self.refresh()
        self.status.set(msg)

    def rename(self):
        selected = self.tree.selection()
        if len(selected) != 1 or self._visible[selected[0]][0] != 'file':
            messagebox.showinfo('Rename / move', 'Select one file (not a folder).', parent=self)
            return
        old = self._visible[selected[0]][1]
        new = simpledialog.askstring('Rename / move', 'New relative archive path:', initialvalue=old, parent=self)
        if new is not None:
            try:
                self.document.rename(old, new)
                self._changed('File path updated.')
            except ValueError as exc:
                messagebox.showerror('Rename / move', str(exc), parent=self)

    def remove(self):
        names = self._selected_names()
        if names and messagebox.askyesno(
            'Remove files', f'Remove {len(names)} selected/visible file(s) from the working copy?', parent=self
        ):
            self.document.remove(names)
            self._changed('Files removed from working copy.')

    def metadata(self):
        dialog = MetadataDialog(self, self.document.metadata)
        if dialog.result is not None:
            self.document.edit_metadata(*dialog.result)
            self._changed('Metadata updated.')

    def _extract(self, names):
        if not names:
            messagebox.showinfo('Extract', 'Select at least one file.', parent=self)
            return
        dest = filedialog.askdirectory(parent=self, title='Extract to folder')
        if dest:
            self._task(
                'Extracting selected files…',
                lambda: self.document.extract(names, dest),
                lambda r: self.status.set(
                    f'Extraction complete: {r.extracted} written, {r.reused} identical files reused.'
                ),
            )

    def extract_selected(self):
        self._extract(self._selected_names())

    def extract_all(self):
        self._extract([r.path for r in self.document.records])

    def verify(self):
        self._task(
            'Verifying source on disk…',
            self.document.verify,
            lambda info: self.status.set(
                f'Source verified: {info.file_count} files, {info.total_bytes:,} original bytes. Pending edits not included.'
            ),
        )

    def _save(self, path, overwrite):
        try:
            fmt = format_for(path)
        except ValueError as exc:
            messagebox.showerror('Save archive', str(exc), parent=self)
            return
        if fmt != 'p16archiv' and not messagebox.askyesno(
            'External archive export',
            'ZIP/TAR saves regular file paths and bytes only. Metadata, permissions, timestamps and empty folders are not preserved. TAR compression follows the extension; ZIP uses the selected mode. Continue?',
            parent=self,
        ):
            return
        mode = self.mode.get()
        self._task(
            'Building and validating archive…', lambda: self.document.save(path, mode, overwrite=overwrite), self._saved
        )

    def _saved(self, doc):
        self.document = doc
        self.refresh()
        self.status.set(f'Saved and validated: {doc.source}')
        self.on_archive(doc.source)

    def save_current(self):
        if messagebox.askyesno(
            'Save archive',
            'Replace the original archive with the working copy using the selected compression?',
            parent=self,
        ):
            self._save(self.document.source, True)

    def save_as(self):
        path = filedialog.asksaveasfilename(
            parent=self,
            title='Save archive as',
            defaultextension='.p16archiv',
            filetypes=FILE_TYPES[1:],
            confirmoverwrite=True,
        )
        if path:
            self._save(path, os.path.exists(path))
