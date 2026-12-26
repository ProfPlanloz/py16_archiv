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

        def _capture(update, draw, init=None):
            # Replaces the starter's py16.run(); same parameters, no second loop.
            module.__dict__['_p16archiv_callbacks'] = (update, draw, init)

        module.__dict__['_p16archiv_capture'] = _capture
        sys.modules[_MODULE] = module
        exec(compile(_SOURCE, _STARTER, 'exec'), module.__dict__)
        module.__dict__.pop('_p16archiv_capture', None)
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
try:
    from time import perf_counter as _clock
except ImportError:
    _clock = None

__MANUAL__

# Payload: raw file bytes in MANIFEST order ([path, size, sha256] each),
# compressed once (PAYLOAD_CODEC) and Base64-encoded once.
B64_DATA = __DATA__
MANIFEST = __MANIFEST__
PAYLOAD_CODEC = __CODEC__
PAYLOAD_SIZE = __SIZE__
PAYLOAD_DIGEST = __DIGEST__
FRAME_BUDGET = 0.010  # seconds of extraction work per frame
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
_job = None
# Games may rewrite their own data (caches, saves, settings) in the installation
# folder. Program files must still match the archive before anything is started.
_CODE = ('.py', '.pyw', '.pyc', '.pyd', '.so', '.dll', '.dylib', '.exe', '.sh', '.bat', '.p16', '.pdf')


def _is_data(name):
    return bool(AUTORUN_FILE) and name != AUTORUN_FILE and not name.lower().endswith(_CODE)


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


def _decode_payload():
    # Decode, decompress and check the whole payload before touching the disk.
    # Yields progress (0-50) so long payloads are spread over several frames.
    if not 0 <= PAYLOAD_SIZE <= 512 * 1024**2:
        raise ValueError('Invalid payload size')
    if PAYLOAD_CODEC not in ('store', 'zlib'):
        raise ValueError('Unknown archive compression')
    if len(B64_DATA) % 4:
        raise ValueError('Invalid payload encoding')
    decoder = zlib.decompressobj() if PAYLOAD_CODEC == 'zlib' else None
    checksum = hashlib.sha256(json.dumps(MANIFEST, ensure_ascii=True, separators=(',', ':')).encode('ascii') + b'\n')
    payload = bytearray()
    step = 262144  # Base64 characters per step (multiple of 4)
    total = max(1, len(B64_DATA))
    for start in range(0, len(B64_DATA), step):
        chunk = base64.b64decode(B64_DATA[start:start + step], validate=True)
        if decoder is not None:
            if decoder.eof:
                raise ValueError('Invalid compressed archive stream')
            # max_length is never 0 here (0 would mean unlimited).
            chunk = decoder.decompress(chunk, PAYLOAD_SIZE + 1 - len(payload))
            if decoder.unconsumed_tail:
                raise ValueError('Archive size mismatch')
        payload += chunk
        if len(payload) > PAYLOAD_SIZE:
            raise ValueError('Archive size mismatch')
        checksum.update(chunk)
        yield 50 * min(start + step, total) / total
    if decoder is not None and (not decoder.eof or decoder.unused_data):
        raise ValueError('Invalid compressed archive stream')
    if len(payload) != PAYLOAD_SIZE:
        raise ValueError('Archive size mismatch')
    if checksum.hexdigest() != PAYLOAD_DIGEST:
        raise ValueError('Archive integrity check failed')
    return payload


def _extract_job():
    # Generator run a little per frame by update(); yields progress 0-100.
    global extracted_count
    payload = yield from _decode_payload()
    view = memoryview(payload)
    files, offset, count = [], 0, max(1, len(MANIFEST))
    for i, (name, size, digest) in enumerate(MANIFEST, 1):
        if type(size) is not int or size < 0 or offset + size > len(view):
            raise ValueError('Invalid archive manifest')
        data = view[offset:offset + size]
        offset += size
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError('File integrity check failed: ' + name)
        _safe_path(name)
        files.append((name, data))
        yield 50 + 10 * i / count
    if offset != len(view):
        raise ValueError('Invalid archive manifest')
    members = {name for name, _ in files}
    extracted_count = 0
    for i, (name, data) in enumerate(files, 1):
        _write(name, bytes(data), members)
        extracted_count += 1
        yield 60 + 35 * i / count
    for i, (name, size, digest) in enumerate(MANIFEST, 1):
        _verify_file(name, digest)
        yield 95 + 5 * i / count


def _temp_name(name, members):
    # Hidden sibling used only while writing; never the name of an archive member.
    folder, _, base = name.rpartition('/')
    suffix = 0
    while True:
        candidate = (folder + '/' if folder else '') + '.' + base + '.p16part' + (str(suffix) if suffix else '')
        if candidate not in members:
            return candidate
        suffix += 1


def _own_launcher(current):
    # Launcher files are regenerated on every start and contain absolute paths,
    # so they differ after the cart and its folder were moved together. Their
    # names are reserved (never archive members); replace only our own output.
    marker = LOADER.split('\n', 1)[0].encode('utf-8')
    return bool(marker) and marker in current


def _write(name, data, members=(), replaceable=None):
    # Publish each file atomically, so an interruption never leaves a cut-off
    # file under its final name. A different complete file is never replaced,
    # except generated files for which ``replaceable`` confirms our ownership.
    path = _safe_path(name)
    temp = _safe_path(_temp_name(name, members))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.lexists(temp):
        # Leftover of an interrupted run of this cart, not an archive member.
        if not os.path.isfile(temp):
            raise FileExistsError('Unexpected temporary entry for: ' + name)
        os.remove(temp)
    if os.path.lexists(path):
        if not os.path.isfile(path):
            raise FileExistsError('Not a regular file: ' + name)
        with open(path, 'rb') as handle:
            current = handle.read()
        if current == data:
            return path
        # Carts before 3.3.1 wrote in place: an interrupted write left a strict
        # prefix of the expected bytes. Finish that file; keep any other change.
        if not (len(current) < len(data) and data.startswith(current)) and not (replaceable and replaceable(current)):
            if name in members and _is_data(name):
                return path  # changed by the game: keep it
            raise FileExistsError('Different file exists: ' + name)
    try:
        with open(temp, 'xb') as handle:
            handle.write(data)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except (AttributeError, OSError):
                pass
        os.replace(temp, path)
    finally:
        if os.path.lexists(temp):
            os.remove(temp)
    return path


def _verify_file(name, digest):
    if _is_data(name):
        if not os.path.isfile(_safe_path(name)):
            raise ValueError('Installed file missing: ' + name)
        return
    with open(_safe_path(name), 'rb') as handle:
        checksum = hashlib.sha256()
        for chunk in iter(lambda: handle.read(65536), b''):
            checksum.update(chunk)
    if checksum.hexdigest() != digest:
        raise ValueError('Installed file changed: ' + name)


def _verify():
    # Check installed files against the manifest without decoding the payload.
    for name, size, digest in MANIFEST:
        _verify_file(name, digest)
    return [name for name, _, _ in MANIFEST]


def _installed():
    # A complete earlier installation needs no second extraction. Files are
    # published atomically, so an existing file is a finished file; shorter ones
    # may stem from carts before 3.3.1 and take the normal way, which repairs them.
    try:
        for name, size, digest in MANIFEST:
            if _is_data(name) and os.path.getsize(_safe_path(name)) < size:
                return False
            _verify_file(name, digest)
        return bool(MANIFEST)
    except (OSError, ValueError):
        return False


def _launch():
    global status_msg, state
    members = set(_verify()) | {'_p16archiv_launcher.py', '_p16archiv_launcher.p16'}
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
        _write('_p16archiv_launcher.py', code.encode('utf-8'), members, _own_launcher)
        path = _write('_p16archiv_launcher.p16', json.dumps(cart, ensure_ascii=False).encode('utf-8'), members, _own_launcher)
    status_msg = 'STARTING GAME...'
    state = 4
    py16.run_cart(path)


def init():
    global dest_dir, status_msg, extracted_count, state, _canvas_ready, _job
    _canvas_ready = False
    _job = None
    try:
        base_path = os.path.dirname(os.path.abspath(__file__))
    except NameError:
        base_path = os.getcwd()
    dest_dir = os.path.join(base_path, INSTALL_NAME)
    status_msg = 'PRESS Z OR (A) TO EXTRACT...'
    extracted_count = 0
    state = 0
    if AUTORUN_FILE and _installed():
        status_msg = 'READY! PRESS Z TO START'
        state = 3


def update():
    global status_msg, extracted_count, state, _job
    if state == 0 and py16.btnp('z'):
        status_msg = 'EXTRACTING...'
        state = 1
    elif state == 1:
        state = 2
    elif state == 2:
        # Work for at most FRAME_BUDGET per frame (at least one step), so the
        # screen keeps updating and shows progress on large archives.
        try:
            if _job is None:
                _job = _extract_job()
            deadline = _clock() + FRAME_BUDGET if _clock else None
            while True:
                percent = next(_job)
                if deadline is None or _clock() >= deadline:
                    break
            status_msg = 'EXTRACTING... %d%%' % min(99, percent)
        except StopIteration:
            _job = None
            state = 3 if AUTORUN_FILE else 4
            status_msg = ('DONE! PRESS Z TO START' if AUTORUN_FILE else
                          f'DONE! {extracted_count} FILES EXTRACTED.')
        except Exception as exc:
            _job = None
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
