"""Build standalone SFX carts, including native launchers for Python games."""

import base64
import hashlib
import io
import json
import posixpath
import re
import sys
import tokenize
import zlib

from .archive import parse_archive
from .launcher import adapt_starter, is_cache, discover_entries  # noqa: F401 - re-exported for the GUI
from .native_template import NATIVE_TEMPLATE
from .design import normalize_design, DRAW_SOURCE
from .sfx_runtime import NATIVE_LOADER, SFX_TEMPLATE

DEFAULT_MANUAL = (
    '@manual\n@description\n'
    'p16archiv SFX-Cart (Self-Extracting Archive).\n'
    'Press Z or Gamepad (A) to extract the embedded files.\n\n'
    '@controls\nZ / (A) : Extract files / Start selected game\n\n'
    '@credits\nCreated with p16archiv\n@end\n'
)


def _validated_records(content):
    """Use the same strict parser as the desktop tools: (path, bytes, sha256)."""
    return [(r.file_dir + r.file_name, r.contents, r.stored_hash) for r in parse_archive(content)]


def _legacy_digest(records):
    """SHA-256 of the 2.x-3.3 JSON payload, computed piece by piece.

    That payload was ``json.dumps([[path, base64, sha256], ...])``. Its digest
    still defines the installation identity, so games built with this version
    reuse existing installations; the JSON itself is no longer embedded.
    """
    digest = hashlib.sha256(b'[')
    for i, (name, data, sha) in enumerate(records):
        item = [name, base64.b64encode(data).decode('ascii'), sha]
        digest.update(
            (',' if i else '').encode('ascii')
            + json.dumps(item, ensure_ascii=True, separators=(',', ':')).encode('ascii')
        )
    digest.update(b']')
    return digest.hexdigest()


def manifest_bytes(manifest):
    """Canonical manifest encoding covered by the payload digest (cart and builder)."""
    return json.dumps(manifest, ensure_ascii=True, separators=(',', ':')).encode('ascii') + b'\n'


def _plan(records, autorun):
    members = {n: b for n, b, _ in records}
    data = members[autorun]
    encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
    source = adapt_starter(data.decode(encoding), autorun)
    parent = posixpath.dirname(autorun)
    # A starter inside a package can use relative imports as well.
    package_parts = []
    cursor = parent
    while cursor and cursor + '/__init__.py' in members:
        part = posixpath.basename(cursor)
        if not part.isidentifier():
            raise ValueError('Invalid Python package name: ' + part)
        package_parts.insert(0, part)
        cursor = posixpath.dirname(cursor)
    package = '.'.join(package_parts)
    stem = posixpath.splitext(posixpath.basename(autorun))[0]
    if package and (not stem.isidentifier() or stem == '__init__'):
        raise ValueError('Choose a normal Python starter module, not __init__.py')
    module = package + '.' + stem if package else ''
    local = set()
    # Only module names belonging to this project are isolated in sys.modules.
    for name in members:
        if not name.endswith('.py'):
            continue
        for base in {'', parent, cursor}:
            prefix = base + '/' if base else ''
            if not name.startswith(prefix):
                continue
            relative = name[len(prefix) :]
            top = relative.split('/')[0]
            if '/' not in relative:
                top = posixpath.splitext(top)[0]
            if top.isidentifier() and top != '__init__':
                local.add(top)
    if package:
        local.add(package_parts[0])
    reserved = set(sys.stdlib_module_names) | {
        'py16',
        'pygame',
        'sys',
        'os',
        'builtins',
        'importlib',
        'types',
        'contextlib',
    }
    collision = local & reserved
    if collision:
        raise ValueError('Project module conflicts with engine/standard library: ' + ', '.join(sorted(collision)))
    return {'source': source, 'package': package, 'module': module, 'local': sorted(local), 'import_root': cursor}


def build_sfx_script(
    archive_content, autorun_file='', manual_text='', *, exclude_cache=True, design=None, compression='auto'
):
    """Wrap an existing .p16archiv archive in a standalone Python SFX cart.

    Empty autorun extracts only; .p16/.pdf use native run_cart; conventional
    .py starters are adapted without running a second engine loop.
    Cache files are omitted by default only for Python games.
    """
    if not isinstance(compression, str) or compression.lower() not in ('store', 'zlib', 'auto'):
        raise ValueError('SFX compression must be store, zlib or auto')
    compression = compression.lower()
    design = normalize_design(design)
    canvas = design.pop('canvas')
    records = _validated_records(archive_content)
    autorun = autorun_file.strip().replace('\\', '/')
    plan = None
    if autorun:
        if autorun not in {n for n, _, _ in records}:
            raise ValueError('Start file is not in the archive: ' + autorun)
        ext = posixpath.splitext(autorun)[1].lower()
        if ext == '.py':
            if exclude_cache:
                records = [r for r in records if not is_cache(r[0])]
            reserved = {'_p16archiv_launcher.py', '_p16archiv_launcher.p16'}
            if any(r[0].casefold().split('/')[0] in reserved for r in records):
                raise ValueError('Archive contains reserved launcher name')
            plan = _plan(records, autorun)
        elif ext not in ('.p16', '.pdf'):
            raise ValueError('Start file must be .py, .p16 or .pdf')
    # Raw file bytes in manifest order, compressed once and Base64-encoded once.
    manifest = [[name, len(data), sha] for name, data, sha in records]
    payload = b''.join(data for _, data, _ in records)
    if len(payload) > 512 * 1024**2:
        raise ValueError('SFX payload exceeds 512 MiB')
    checksum = hashlib.sha256(manifest_bytes(manifest))
    checksum.update(payload)
    digest = checksum.hexdigest()
    packed = zlib.compress(payload, 9) if compression != 'store' else payload
    codec = 'zlib' if compression == 'zlib' or (compression == 'auto' and len(packed) < len(payload)) else 'store'
    if codec == 'store':
        packed = payload
    # Keep the 2.0.1 installation identity: styling or the payload format
    # never reinstall a game.
    identity = hashlib.sha256((_legacy_digest(records) + '\0' + autorun + '\0v2.0.1').encode()).hexdigest()
    slug = re.sub(r'[^A-Za-z0-9_-]+', '_', posixpath.splitext(posixpath.basename(autorun))[0])[:40] or 'archive'
    install = 'extracted_p16_' + slug + '_' + identity[:16]
    manual = '\n'.join('# ' + line for line in (manual_text or DEFAULT_MANUAL).splitlines())
    values = {
        'MANUAL': manual,
        'DATA': repr(base64.b64encode(packed).decode('ascii')),
        'MANIFEST': repr(manifest),
        'DIGEST': repr(digest),
        'CODEC': repr(codec),
        'SIZE': repr(len(payload)),
        'AUTORUN': repr(autorun),
        'INSTALL': repr(install),
        'NATIVE': repr(NATIVE_TEMPLATE if plan else ''),
        'LOADER': repr(NATIVE_LOADER if plan else ''),
        'PLAN': repr(plan),
        'DESIGN': repr(design),
        'DRAW': DRAW_SOURCE,
        'CANVAS': repr(base64.b64encode(zlib.compress(canvas, 9)).decode('ascii') if canvas else ''),
    }
    script = re.sub(
        r'__(MANUAL|DATA|MANIFEST|DIGEST|CODEC|SIZE|AUTORUN|INSTALL|NATIVE|LOADER|PLAN|DESIGN|DRAW|CANVAS)__',
        lambda m: values[m.group(1)],
        SFX_TEMPLATE,
    )
    compile(script, '<sfx cart>', 'exec')
    return script
