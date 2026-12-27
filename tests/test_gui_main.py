"""Main window threading: workers never touch Tk, updates are coalesced."""

import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from py16archiv import streaming
from py16archiv.uiqueue import UiQueue


class TestUiQueue(unittest.TestCase):
    def test_values_coalesce_but_keep_order_around_calls(self):
        q, seen = UiQueue(), []
        for value in range(1000):
            q.set_value('progress', lambda v: seen.append(('progress', v)), value)
        q.set_value('status', lambda v: seen.append(('status', v)), 'working')
        q.post(seen.append, ('dialog',))
        q.set_value('progress', lambda v: seen.append(('progress', v)), 0)
        q.set_value('status', lambda v: seen.append(('status', v)), 'Ready.')
        self.assertEqual(q.drain(), 5)
        self.assertEqual(
            seen, [('progress', 999), ('status', 'working'), ('dialog',), ('progress', 0), ('status', 'Ready.')]
        )
        self.assertEqual(q.drain(), 0)

    def test_many_threads(self):
        q, calls, values = UiQueue(), [], []

        def worker(n):
            for i in range(500):
                q.set_value('p', values.append, (n, i))
                if i % 100 == 0:
                    q.post(calls.append, (n, i))

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        while any(t.is_alive() for t in threads):
            q.drain()
        for t in threads:
            t.join()
        q.drain()
        self.assertEqual(sorted(calls), sorted((n, i) for n in range(8) for i in range(0, 500, 100)))
        self.assertLess(len(values), 8 * 500)


def make_root():
    try:
        import tkinter as tk
    except ImportError as exc:  # missing module or missing Tk library
        raise unittest.SkipTest(f'tkinter not available: {exc}')
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        raise unittest.SkipTest(f'no display: {exc}')
    root.withdraw()
    return root


class TestMainWindowThreading(unittest.TestCase):
    def setUp(self):
        self.root = make_root()
        self.addCleanup(self.root.destroy)
        from py16archiv import gui

        self.gui = gui
        self.app = gui.P16ArchivCreator(self.root)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.violations = []

        def main_thread_only(name, func):
            def wrapper(*args, **kwargs):
                if threading.current_thread() is not threading.main_thread():
                    self.violations.append(name)
                return func(*args, **kwargs)

            return wrapper

        self.root.after = main_thread_only('root.after', self.root.after)
        self.applied = []
        progress_set = self.app.progress_var.set
        self.app.progress_var.set = main_thread_only(
            'progress_var.set', lambda v: (self.applied.append(v), progress_set(v))
        )
        self.app.status_var.set = main_thread_only('status_var.set', self.app.status_var.set)
        self.app._set_ui_state = main_thread_only('_set_ui_state', self.app._set_ui_state)
        self.callbacks = 0
        original = self.app.safe_update_progress

        def counting(value):
            self.callbacks += 1
            original(value)

        self.app.safe_update_progress = counting
        self.dialogs = []
        record = lambda kind: (
            lambda title, message, **kw: self.dialogs.append(
                (kind, title, message, threading.current_thread() is threading.main_thread())
            )
        )
        for name in ('showinfo', 'showerror', 'showwarning'):
            patcher = patch.object(self.gui.messagebox, name, record(name))
            patcher.start()
            self.addCleanup(patcher.stop)

    def pump(self, until, timeout=60):
        deadline = time.monotonic() + timeout
        while not until():
            if time.monotonic() > deadline:
                self.fail('GUI operation did not finish')
            self.root.update()
            time.sleep(0.005)
        for _ in range(20):  # let the remaining queued updates run
            self.root.update()
            time.sleep(0.005)

    def test_pack_runs_without_tk_calls_from_worker(self):
        big = self.dir / 'big.bin'
        big.write_bytes(os.urandom(12 * 1024 * 1024))
        (self.dir / 'main.py').write_text('print(1)\n')
        self.app._add_entry(str(big), 'big.bin')
        self.app._add_entry(str(self.dir / 'main.py'), 'main.py')
        target = self.dir / 'out.p16archiv'
        self.app.archive_compression.set('STORE')
        with patch.object(self.gui.filedialog, 'asksaveasfilename', return_value=str(target)):
            self.app.generate_archive()
            self.assertTrue(self.app.busy)
            self.pump(lambda: self.dialogs)
        self.assertEqual(self.violations, [])
        self.assertEqual(self.dialogs[0][:2], ('showinfo', 'Success'), self.dialogs)
        self.assertTrue(self.dialogs[0][3], 'dialog shown outside the main thread')
        self.assertFalse(self.app.busy)
        self.assertEqual(streaming.verify_file(target).file_count, 2)
        self.assertEqual(self.app.status_var.get(), 'Ready.')
        self.assertEqual(self.app.progress_var.get(), 0)
        # Hundreds of per-chunk callbacks, only a few applied to the widget.
        self.assertGreater(self.callbacks, 150)
        self.assertLess(len(self.applied), self.callbacks / 5, (len(self.applied), self.callbacks))

    def test_close_waits_for_running_operation(self):
        release = threading.Event()
        self.app._run_async(release.wait)
        self.app._close_window()
        self.assertTrue(self.root.winfo_exists())
        self.assertIn('wait', self.app.status_var.get().lower())
        release.set()
        self.pump(lambda: not self.app.busy)
        self.assertEqual(self.violations, [])

    def test_verify_error_dialog_from_main_thread(self):
        bad = self.dir / 'bad.p16archiv'
        bad.write_text('broken')
        with patch.object(self.gui.filedialog, 'askopenfilename', return_value=str(bad)):
            self.app.verify_archive()
            self.pump(lambda: self.dialogs)
        self.assertEqual(self.dialogs[0][:2], ('showerror', 'Verification failed'))
        self.assertTrue(self.dialogs[0][3])
        self.assertEqual(self.violations, [])


if __name__ == '__main__':
    unittest.main()
