"""Standalone runtime source embedded in generated SFX carts."""

NATIVE_LOADER = r'''# p16archiv modular Python launcher
import sys
import os
import types
import importlib
from contextlib import contextmanager

_ROOT = __ROOT__
_STARTER = __STARTER__
_SOURCE = __SOURCE__
_LOCAL = set(__LOCAL__)
_IMPORT_ROOT = __IMPORT_ROOT__
_PACKAGE = __PACKAGE__
_MODULE = __MODULE__
_HOME = os.path.dirname(_STARTER)
_cache = {}
_callbacks = None


def _local(name):
    return name.split('.', 1)[0] in _LOCAL or name == _MODULE


@contextmanager
def _scope():
    # Python's import cache and relative asset paths belong to this game only
    # while its callbacks run. Restore the host environment on every exit.
    old_path = sys.path[:]
    old_cwd = os.getcwd()
    previous = {k: v for k, v in list(sys.modules.items()) if _local(k)}
    try:
        for k in previous:
            sys.modules.pop(k, None)
        sys.modules.update(_cache)
        sys.path[:0] = [_HOME, _IMPORT_ROOT, _ROOT]
        os.chdir(_HOME)
        yield
    finally:
        _cache.clear()
        for k in list(sys.modules):
            if _local(k):
                _cache[k] = sys.modules.pop(k)
        sys.modules.update(previous)
        sys.path[:] = old_path
        os.chdir(old_cwd)


def init():
    global _callbacks
    _callbacks = None
    _cache.clear()
    with _scope():
        importlib.invalidate_caches()
        if _PACKAGE:
            importlib.import_module(_PACKAGE)
        module = types.ModuleType(_MODULE)
        module.__file__ = _STARTER
        module.__package__ = _PACKAGE
        sys.modules[_MODULE] = module
        exec(compile(_SOURCE, _STARTER, 'exec'), module.__dict__)
        callbacks = module.__dict__.get('_p16archiv_callbacks')
        if not callbacks or not callable(callbacks[0]) or not callable(callbacks[1]):
            raise ValueError('Missing game update/draw callbacks')
        if callbacks[2] is not None:
            if not callable(callbacks[2]):
                raise ValueError('Invalid game init callback')
            callbacks[2]()
        _callbacks = callbacks


def update():
    if _callbacks is not None:
        with _scope():
            _callbacks[0]()


def draw():
    if _callbacks is not None:
        with _scope():
            _callbacks[1]()
'''

SFX_TEMPLATE = r'''import py16
import os
import base64
import hashlib
import json
import zlib
import re

__MANUAL__

B64_DATA = __DATA__
PAYLOAD_CODEC = __CODEC__
PAYLOAD_SIZE = __SIZE__
AUTORUN_FILE = __AUTORUN__
INSTALL_NAME = __INSTALL__
NATIVE_TEMPLATE = __NATIVE__
LOADER = __LOADER__
PLAN = __PLAN__
DESIGN = __DESIGN__
CANVAS_B64 = __CANVAS__
DESIGN['canvas'] = zlib.decompress(base64.b64decode(CANVAS_B64)) if CANVAS_B64 else b''
_canvas_ready = False


def _paint_canvas(design):
    # SFX uses its own otherwise empty sprite sheet. Upload once, then draw
    # 16 sprite blocks per frame rather than thousands of individual pixels.
    global _canvas_ready
    if not _canvas_ready:
        for i, color in enumerate(design['canvas']):
            py16.sset(i % 256, i // 256, color)
        _canvas_ready = True
    for y in range(0, 224, 64):
        for x in range(0, 256, 64):
            py16.spr((y // 8) * 32 + x // 8, x, y, 8, min(8, (224-y)//8))


status_msg = 'PRESS Z OR (A) TO EXTRACT...'
dest_dir = ''
extracted_count = 0
state = 0


def _safe_path(name):
    if not name or '\\' in name or ':' in name or any(p in ('', '.', '..') for p in name.split('/')):
        raise ValueError('Unsafe path: ' + name)
    root = os.path.realpath(dest_dir)
    if os.path.islink(dest_dir):
        raise ValueError('Installation directory is a symlink')
    target = os.path.join(root, *name.split('/'))
    if os.path.commonpath([root, os.path.realpath(target)]) != root:
        raise ValueError('Unsafe path: ' + name)
    part = root
    for p in name.split('/'):
        part = os.path.join(part, p)
        if os.path.islink(part):
            raise ValueError('Symlink blocked: ' + name)
    return target


def _records():
    payload = base64.b64decode(B64_DATA, validate=True)
    if not 0 <= PAYLOAD_SIZE <= 512 * 1024**2:
        raise ValueError('Invalid payload size')
    if PAYLOAD_CODEC == 'zlib':
        decoder = zlib.decompressobj()
        payload = decoder.decompress(payload, PAYLOAD_SIZE + 1)
        if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
            raise ValueError('Invalid compressed archive stream')
    elif PAYLOAD_CODEC != 'store':
        raise ValueError('Unknown archive compression')
    if len(payload) != PAYLOAD_SIZE:
        raise ValueError('Archive size mismatch')
    if hashlib.sha256(payload).hexdigest() != __DIGEST__:
        raise ValueError('Archive integrity check failed')
    records = json.loads(payload.decode('utf-8'))
    for name, encoded, digest in records:
        data = base64.b64decode(encoded, validate=True)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError('File integrity check failed: ' + name)
        yield name, data, digest


def _write(name, data):
    path = _safe_path(name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        with open(path, 'rb') as handle:
            if handle.read() != data:
                raise FileExistsError('Different file exists: ' + name)
    else:
        with open(path, 'xb') as handle:
            handle.write(data)
    return path


def _verify(records=None):
    for name, data, digest in (_records() if records is None else records):
        with open(_safe_path(name), 'rb') as handle:
            checksum = hashlib.sha256()
            for chunk in iter(lambda: handle.read(65536), b''):
                checksum.update(chunk)
            if checksum.hexdigest() != digest:
                raise ValueError('Installed file changed: ' + name)


def _launch():
    global status_msg, state
    _verify()
    path = _safe_path(AUTORUN_FILE)
    if PLAN is not None:
        module = PLAN['module'] or ('_p16archiv_game_' + hashlib.sha256(dest_dir.encode('utf-8')).hexdigest()[:16])
        values = {'ROOT': dest_dir, 'STARTER': path, 'SOURCE': PLAN['source'],
                  'LOCAL': PLAN['local'], 'IMPORT_ROOT': os.path.join(dest_dir, PLAN['import_root']), 'PACKAGE': PLAN['package'], 'MODULE': module}
        # Single-pass substitution: user code cannot accidentally expand tokens.
        code = re.sub(r'__(ROOT|STARTER|SOURCE|LOCAL|PACKAGE|MODULE|IMPORT_ROOT)__',
                      lambda m: repr(values[m.group(1)]), LOADER)
        compile(code, '<native launcher>', 'exec')
        cart = json.loads(zlib.decompress(base64.b64decode(NATIVE_TEMPLATE)))
        cart['code'] = code
        cart['code_file'] = _safe_path('_p16archiv_launcher.py')
        _write('_p16archiv_launcher.py', code.encode('utf-8'))
        path = _write('_p16archiv_launcher.p16', json.dumps(cart, ensure_ascii=False).encode('utf-8'))
    status_msg = 'STARTING GAME...'
    state = 4
    py16.run_cart(path)


def init():
    global dest_dir, status_msg, extracted_count, state, _canvas_ready
    _canvas_ready = False
    try:
        base_path = os.path.dirname(os.path.abspath(__file__))
    except NameError:
        base_path = os.getcwd()
    dest_dir = os.path.join(base_path, INSTALL_NAME)
    status_msg = 'PRESS Z OR (A) TO EXTRACT...'
    extracted_count = 0
    state = 0


def update():
    global status_msg, extracted_count, state
    if state == 0 and py16.btnp('z'):
        status_msg = 'EXTRACTING...'
        state = 1
    elif state == 1:
        state = 2
    elif state == 2:
        try:
            records = list(_records())
            for name, data, digest in records:
                _safe_path(name)
            extracted_count = 0
            for name, data, digest in records:
                _write(name, data)
                extracted_count += 1
            _verify(records)
            state = 3 if AUTORUN_FILE else 4
            status_msg = ('DONE! PRESS Z TO START' if AUTORUN_FILE else
                          f'DONE! {extracted_count} FILES EXTRACTED.')
        except Exception as exc:
            status_msg = 'EXTRACT ERROR: ' + str(exc)
            state = 5
    elif state == 3 and py16.btnp('z'):
        try:
            _launch()
        except Exception as exc:
            status_msg = 'START ERROR: ' + str(exc)
            state = 5


__DRAW__

def draw():
    _draw_screen(py16, DESIGN, state, status_msg, dest_dir, _paint_canvas)


if __name__ == '__main__':
    py16.run(update, draw, init)
'''
