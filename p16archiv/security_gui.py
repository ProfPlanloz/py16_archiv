"""Security panel: explicit encryption and detached-signature workflows."""

import queue
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog
from pathlib import Path
from . import security, crypto, signatures, trust, streaming


class SecurityManager(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent, padding=8)
        self.events = queue.Queue()
        self.busy = False
        self.buttons = []
        self.algorithm = tk.StringVar(value='aes-256-gcm')
        self.kdf = tk.StringVar(value='auto')
        self.status = tk.StringVar(value='Ready. Optional cryptography backend required for AES, ChaCha and Ed25519.')
        enc = ttk.LabelFrame(self, text='Authenticated file encryption', padding=6)
        enc.pack(fill='x', pady=4)
        row = ttk.Frame(enc)
        row.pack(fill='x')
        ttk.Label(row, text='Algorithm:').pack(side='left')
        self.alg_box = ttk.Combobox(
            row, textvariable=self.algorithm, values=(*security.ALGORITHMS, 'hypercube7d'), state='readonly', width=22
        )
        self.alg_box.pack(side='left', padx=4)
        ttk.Label(row, text='KDF:').pack(side='left')
        self.kdf_box = ttk.Combobox(
            row, textvariable=self.kdf, values=('auto', 'argon2id', 'scrypt'), state='readonly', width=10
        )
        self.kdf_box.pack(side='left', padx=4)
        self.actions(
            enc,
            [
                ('Encrypt…', self.encrypt),
                ('Decrypt (auto-detect)…', self.decrypt),
                ('Inspect P16A header…', self.inspect),
            ],
        )
        ttk.Label(
            enc,
            text='AES/ChaCha: any file up to 128 MiB (.p16enc). Hypercube7D: native archives, legacy .p16Xarc7d; uses its own KDF selection.',
            wraplength=680,
        ).pack(fill='x')
        sig = ttk.LabelFrame(self, text='Ed25519 signatures', padding=6)
        sig.pack(fill='x', pady=4)
        self.actions(
            sig,
            [('Generate key pair…', self.keygen), ('Sign file…', self.sign), ('Verify with public key…', self.verify)],
        )
        keys = ttk.LabelFrame(self, text='Trusted publisher keys', padding=6)
        keys.pack(fill='both', expand=True, pady=4)
        self.actions(
            keys,
            [
                ('Import trusted key…', self.add_key),
                ('Remove selected', self.remove_key),
                ('Verify with selected…', self.verify_trusted),
                ('Refresh', self.refresh),
            ],
        )
        ttk.Label(
            keys,
            text='Confirm fingerprints independently before importing. A valid signature does not establish that code is safe.',
            wraplength=680,
        ).pack(fill='x')
        self.tree = ttk.Treeview(keys, columns=('label', 'fingerprint'), show='headings', selectmode='browse', height=4)
        self.tree.heading('label', text='Publisher')
        self.tree.heading('fingerprint', text='SHA-256 of raw public key')
        self.tree.column('label', width=150)
        self.tree.column('fingerprint', width=440)
        self.tree.pack(fill='both', expand=True)
        ttk.Label(self, text=str(trust.DEFAULT_STORE), wraplength=680).pack(fill='x')
        self.progress = ttk.Progressbar(self, mode='indeterminate')
        self.progress.pack(fill='x', pady=4)
        ttk.Label(self, textvariable=self.status, wraplength=680).pack(fill='x')
        self.after(80, self.poll)
        self.refresh()

    def actions(self, parent, actions):
        row = ttk.Frame(parent)
        row.pack(fill='x')
        for text, command in actions:
            b = ttk.Button(row, text=text, command=command)
            b.pack(side='left', padx=2, pady=3)
            self.buttons.append(b)

    def ask_file(self, title):
        return filedialog.askopenfilename(parent=self, title=title)

    def output(self, title, ext):
        # Never overwrite existing files in this panel; choose a fresh name.
        path = filedialog.asksaveasfilename(parent=self, title=title, defaultextension=ext)
        if path and Path(path).exists():
            messagebox.showerror(
                'Choose a new file', 'The Security Manager does not overwrite existing output files.', parent=self
            )
            return ''
        return path

    def password(self, confirm=False):
        pw = simpledialog.askstring('Password', 'Password:', show='*', parent=self)
        if pw is None:
            return None
        if not pw:
            messagebox.showerror('Password', 'A nonempty password is required.', parent=self)
            return None
        if confirm and pw != simpledialog.askstring('Password', 'Confirm password:', show='*', parent=self):
            messagebox.showerror('Password', 'Passwords do not match.', parent=self)
            return None
        return pw

    def start(self, operation):
        if self.busy:
            return
        self.busy = True
        for b in self.buttons:
            b.config(state='disabled')
        self.progress.start(12)
        self.status.set('Working…')

        def worker():
            try:
                self.events.put((True, operation()))
            except Exception as exc:
                self.events.put((False, str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def poll(self):
        try:
            ok, message = self.events.get_nowait()
        except queue.Empty:
            pass
        else:
            self.busy = False
            self.progress.stop()
            for b in self.buttons:
                b.config(state='normal')
            self.status.set(message if ok else 'Error: ' + message)
            if not ok:
                messagebox.showerror('Security operation failed', message, parent=self)
        self.after(80, self.poll)

    def encrypt(self):
        source = self.ask_file('Select file to encrypt')
        if not source:
            return
        algorithm, kdf = self.algorithm.get(), self.kdf.get()
        out = self.output('Save encrypted file', '.p16Xarc7d' if algorithm == 'hypercube7d' else '.p16enc')
        if not out:
            return
        pw = self.password(True)
        if pw is None:
            return

        def run():
            if algorithm == 'hypercube7d':
                streaming.verify_file(source)
                crypto.encrypt_file(source, out, pw, overwrite=False)
            else:
                security.encrypt_file(source, out, pw, algorithm=algorithm, kdf=kdf)
            return 'Encrypted file created: ' + out

        self.start(run)

    def decrypt(self):
        source = self.ask_file('Select encrypted file')
        if not source:
            return
        out = self.output('Save decrypted file (choose the original extension)', '')
        if not out:
            return
        pw = self.password()
        if pw is None:
            return

        def run():
            if security.is_modern(source):
                security.decrypt_file(source, out, pw)
            else:
                crypto.decrypt_file(source, out, pw, overwrite=False)
            return 'Decrypted file created: ' + out

        self.start(run)

    def inspect(self):
        source = self.ask_file('Select P16A encrypted file')
        if source:
            self.start(lambda: 'Unauthenticated header: ' + str(security.inspect_file(source)))

    def keygen(self):
        private = self.output('Save encrypted private PEM key', '.pem')
        if not private:
            return
        public = self.output('Save public PEM key', '.pem')
        if not public:
            return
        pw = self.password(True)
        if pw is None:
            return

        def run():
            signatures.generate_keys(private, public, pw.encode('utf-8'))
            return 'Key pair created. Public fingerprint: ' + trust.identify(public)[0]

        self.start(run)

    def sign(self):
        path = self.ask_file('Select file to sign')
        if not path:
            return
        private = self.ask_file('Select encrypted private PEM key')
        if not private:
            return
        out = self.output('Save detached signature', '.p16sig')
        if not out:
            return
        pw = self.password()
        if pw is None:
            return

        def run():
            signatures.sign(path, private, out, pw.encode('utf-8'))
            return 'Signature created: ' + out

        self.start(run)

    def verify(self):
        path = self.ask_file('Select signed file')
        if not path:
            return
        sig = self.ask_file('Select detached .p16sig signature')
        if not sig:
            return
        public = self.ask_file('Select independently trusted public PEM key')
        if not public:
            return

        def run():
            result = signatures.verify(path, public, sig)
            return 'Signature valid for supplied key. Fingerprint: ' + result['fingerprint']

        self.start(run)

    def refresh(self):
        try:
            rows = trust.TrustStore().list()
            self.tree.delete(*self.tree.get_children())
            for r in rows:
                self.tree.insert('', 'end', iid=r['fingerprint'], values=(r['label'], r['fingerprint']))
        except Exception as exc:
            self.status.set('Trust store error: ' + str(exc))

    def add_key(self):
        public = self.ask_file('Select public Ed25519 PEM key')
        if not public:
            return
        try:
            fp, _ = trust.identify(public)
        except Exception as exc:
            messagebox.showerror('Invalid public key', str(exc), parent=self)
            return
        expected = simpledialog.askstring(
            'Confirm trust',
            'File fingerprint:\n' + fp + '\nEnter the fingerprint independently confirmed with the publisher:',
            parent=self,
        )
        if expected is None:
            return
        label = simpledialog.askstring('Publisher', 'Publisher label:', parent=self)
        if label is None:
            return
        try:
            trust.TrustStore().add(public, label, expected.strip())
            self.refresh()
            self.status.set('Trusted key added.')
        except Exception as exc:
            messagebox.showerror('Trust import failed', str(exc), parent=self)

    def selected(self):
        selection = self.tree.selection()
        if not selection:
            self.status.set('Select a trusted key first.')
            return None
        return selection[0]

    def remove_key(self):
        fp = self.selected()
        if fp and messagebox.askyesno('Remove trust', 'Remove trust for the selected public key?', parent=self):
            try:
                trust.TrustStore().remove(fp)
                self.refresh()
                self.status.set('Trust removed.')
            except Exception as exc:
                messagebox.showerror('Trust removal failed', str(exc), parent=self)

    def verify_trusted(self):
        fp = self.selected()
        if not fp:
            return
        path = self.ask_file('Select signed file')
        if not path:
            return
        sig = self.ask_file('Select detached signature')
        if not sig:
            return

        def run():
            result = trust.TrustStore().verify(path, sig, fp)
            return 'Signature valid for trusted publisher: ' + result['label'] + ' (' + fp + ')'

        self.start(run)
