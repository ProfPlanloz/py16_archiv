"""Headless command-line interface. No Tkinter or py16 imports until needed."""

from __future__ import annotations

import argparse
import contextlib
from dataclasses import asdict
import getpass
import json
import os
from pathlib import Path
import posixpath
import sys
import tokenize
import io
import warnings

from . import (
    __version__,
    archive,
    crypto,
    sfx,
    formats,
    streaming,
    studio,
    signatures,
    security,
    trust,
    packing,
    recovery,
    batch,
)
from .canvas import load_p16canvas
from .design import PRESETS
from .explorer import ArchiveDocument
from .fileio import atomic_output, require_distinct
from .launcher import adapt_starter, is_cache
from .sources import collect  # noqa: F401 - public name kept for compatibility

MODES = ('auto', 'store', 'zlib', 'lzma', 'bzip2')


def output_guard(path, sources, force=False):
    for source in sources:
        require_distinct(source, path)
    if os.path.lexists(path) and not force:
        raise FileExistsError(f'Output already exists: {path} (use --force to replace it)')
    if os.path.islink(path):
        raise ValueError(f'Output is a symbolic link: {path}')


def write(path, content, force):
    with atomic_output(path, overwrite=force) as handle:
        handle.write(content.encode('utf-8'))


def emit(args, data, lines):
    if args.json:
        print(json.dumps(data, ensure_ascii=True, indent=2))
    else:
        print('\n'.join(lines))


def quoted(value):
    # Escape terminal control characters in archive metadata and paths.
    return json.dumps(str(value), ensure_ascii=True)


def read_content(path):
    return Path(path).read_text(encoding='utf-8')


def summary(doc):
    return {**asdict(doc.info), 'metadata': asdict(doc.metadata), 'source_format': doc.source_format}


def member_info(record):
    return {
        'path': record.path,
        'size': len(record.contents),
        'packed_size': record.packed_size,
        'compression': record.compression,
        'sha256': record.stored_hash,
    }


def candidates(records):
    found = []
    for r in records:
        if is_cache(r.path):
            continue
        ext = posixpath.splitext(r.path)[1].lower()
        if ext in ('.p16', '.pdf'):
            found.append({'path': r.path, 'mode': 'native'})
        elif ext == '.py':
            try:
                encoding, _ = tokenize.detect_encoding(io.BytesIO(r.contents).readline)
                adapt_starter(r.contents.decode(encoding), r.path)
            except (UnicodeError, SyntaxError, ValueError, LookupError):
                continue
            found.append({'path': r.path, 'mode': 'python'})
    return found


def input_archive(args):
    if args.from_archive:
        if len(args.inputs) != 1:
            raise ValueError('--from-archive requires exactly one input archive')
        doc = ArchiveDocument.open(args.inputs[0])
        if args.exclude_cache:
            doc.remove(r.path for r in doc.records if is_cache(r.path))
        content = doc.serialize('store')
        return content, args.inputs
    entries = collect(args.inputs, exclude_cache=getattr(args, 'exclude_cache', False))
    return archive.build_archive(entries, compression='store'), [p for p, _ in entries]


def warn_export(doc, output):
    if formats.format_for(output) != 'p16archiv':
        print(
            'Note: ZIP/TAR export preserves file paths and bytes only; P16 metadata, timestamps, permissions and empty directories are not preserved.',
            file=sys.stderr,
        )


def read_password(args, prompt, *, confirm=False):
    """One stdin line with --password-stdin, else a hidden prompt (never echoed)."""
    if args.password_stdin:
        password = sys.stdin.readline().rstrip('\r\n')
    else:
        # Never silently fall back to an echoed password prompt.
        with warnings.catch_warnings():
            warnings.simplefilter('error', getpass.GetPassWarning)
            password = getpass.getpass(prompt)
            if confirm and password != getpass.getpass('Confirm password: '):
                raise ValueError('Passwords do not match')
    if not password:
        raise ValueError('Empty password')
    return password


def _cmd_pack(args):
    entries = collect(args.inputs, exclude_cache=args.exclude_cache)
    output_guard(args.output, (p for p, _ in entries), args.force)
    fmt = formats.format_for(args.output)
    if fmt != 'p16archiv':
        if (
            len(entries) > formats.MAX_MEMBERS
            or any(os.path.getsize(p) > formats.MAX_FILE for p, _ in entries)
            or sum(os.path.getsize(p) for p, _ in entries) > formats.MAX_TOTAL
        ):
            raise ValueError('External archive size or member count limit exceeded')
    if fmt == 'p16archiv':
        info = packing.pack_file(
            entries,
            args.output,
            author=args.author,
            note=args.note,
            links=args.link,
            compression=args.method,
            overwrite=args.force,
        )
    else:
        content = archive.build_archive(
            entries, author=args.author, note=args.note, links=args.link, compression='store'
        )
        doc = ArchiveDocument(content)
        warn_export(doc, args.output)
        info = doc.save(args.output, args.method, overwrite=args.force).info
    emit(args, {**asdict(info), 'output': args.output}, [f'Created {quoted(args.output)}: {info.file_count} files'])


def _cmd_recover(args):
    cmd = args.command
    if formats.format_for(args.archive, strict=True) != 'p16archiv':
        raise ValueError('Recovery supports native P16 archives only')
    target = args.output if cmd == 'repair' else None
    if target and formats.format_for(target, strict=True) != 'p16archiv':
        raise ValueError('Repair output must be a native P16 archive')
    report = recovery.recover_file(args.archive, target, compression=getattr(args, 'method', 'auto'))
    emit(
        args,
        report,
        [
            f"Recovered candidates: {report['recovered_count']}; rejected: {report['rejected_count']}",
            'Global integrity not established; source remains unchanged.',
            f"Output: {quoted(report['output'])}",
        ]
        + [
            f"{r['status']}: {quoted(r['path'])} (block {r['index']})"
            + (': ' + quoted(r['reason']) if 'reason' in r else '')
            for r in report['members']
        ],
    )
    return 0 if report['recovered_count'] else 2


def _cmd_inspect(args):
    cmd = args.command
    if cmd == 'verify':
        fmt = formats.format_for(args.archive)
        data = asdict(studio.verify_path(args.archive))
        data['source_format'] = fmt
        emit(
            args,
            {'valid': True, **data},
            [f"Verified: {data['file_count']} files, {data['total_bytes']} original bytes"],
        )
    else:
        doc = ArchiveDocument.open(args.archive)
        data = summary(doc)
        if cmd == 'list':
            data['members'] = [member_info(r) for r in doc.matching(args.search)]
            emit(
                args,
                data,
                ['SIZE\tPACKED\tCODEC\tPATH']
                + [
                    f"{m['size']}\t{m['packed_size']}\t{m['compression']}\t{quoted(m['path'])}" for m in data['members']
                ],
            )
        else:
            emit(args, data, [f'{key}: {json.dumps(value, ensure_ascii=True)}' for key, value in data.items()])


def _cmd_extract(args):
    if formats.format_for(args.archive) == 'p16archiv':
        result = streaming.extract_file(args.archive, args.output, members=args.member)
    else:
        doc = ArchiveDocument.open(args.archive)
        names = args.member or [r.path for r in doc.records]
        for name in names:
            record = doc.get(name)
            require_distinct(args.archive, archive.safe_extract_path(args.output, record.file_dir, record.file_name))
        result = doc.extract(names, args.output)
    emit(args, asdict(result), [f'Extracted {result.extracted} files; reused {result.reused} identical files'])


def _cmd_edit(args):
    cmd = args.command
    doc = ArchiveDocument.open(args.archive)
    if cmd == 'convert':
        formats.format_for(args.output, strict=True)
        output_guard(args.output, [args.archive], args.force)
    same = os.path.normcase(os.path.abspath(args.archive)) == os.path.normcase(os.path.abspath(args.output))
    if not same:
        output_guard(args.output, [args.archive], args.force)
    elif not args.force:
        raise FileExistsError('Use --force to replace the source archive')
    if cmd == 'add':
        entries = collect(args.inputs, exclude_cache=args.exclude_cache)
        if args.prefix:
            entries = [(p, args.prefix.rstrip('/') + '/' + n) for p, n in entries]
        for path, _ in entries:
            require_distinct(path, args.output)
        doc.add(entries)
    elif cmd == 'remove':
        doc.remove(args.members)
    elif cmd == 'rename':
        doc.rename(args.old, args.new)
    elif cmd == 'metadata':
        doc.edit_metadata(
            args.author if args.author is not None else doc.metadata.author,
            args.note if args.note is not None else doc.metadata.note,
            [] if args.clear_links else args.link if args.link is not None else doc.metadata.links,
        )
    warn_export(doc, args.output)
    saved = doc.save(args.output, args.method, overwrite=args.force)
    emit(
        args, {**summary(saved), 'output': args.output}, [f'Saved {quoted(args.output)}: {saved.info.file_count} files']
    )


def _cmd_sfx(args):
    cmd = args.command
    if cmd != 'detect' and args.exclude_cache and args.include_cache:
        raise ValueError('--exclude-cache and --include-cache are mutually exclusive')
    content, sources = input_archive(args)
    if cmd == 'detect' or args.detect:
        found = candidates(archive.parse_archive(content))
        if cmd == 'detect':
            emit(
                args,
                {'candidates': found},
                [f"{r['mode']}\t{quoted(r['path'])}" for r in found] or ['No recognized start files'],
            )
            return 0
        if len(found) != 1:
            raise ValueError(f'Expected exactly one start candidate, found {len(found)}; use detect and --autorun')
        autorun = found[0]['path']
    else:
        autorun = args.autorun or ''
    shots = []
    if cmd == 'pdf':
        for item in args.shot or []:
            path, _, caption = item.partition('=')
            shots.append((path, caption))
    extras = [x for x in (args.manual, args.canvas, getattr(args, 'cover', None), *(p for p, _ in shots)) if x]
    output_guard(args.output, sources + extras, args.force)
    design = dict(PRESETS[args.preset])
    if args.title is not None:
        design['title'] = args.title
    if args.canvas:
        design['canvas'] = load_p16canvas(args.canvas)
    if args.opaque_canvas:
        design['canvas_transparent'] = False
    if args.hide_header:
        design['show_header'] = False
    script = sfx.build_sfx_script(
        content,
        autorun,
        read_content(args.manual) if args.manual else '',
        exclude_cache=not args.include_cache,
        design=design,
        compression=args.method,
    )
    if cmd == 'pdf':
        from . import pdfcart

        # py-16 prints progress lines; keep stdout clean for --json.
        with contextlib.redirect_stdout(sys.stderr):
            pages = pdfcart.write_pdf(
                script,
                args.output,
                title=args.title,
                author=args.author,
                cover=args.cover,
                shots=shots,
                background=args.background,
                band=args.band,
                title_color=args.title_color,
                author_color=args.author_color,
                font=args.font,
                title_size=args.title_size,
            )
        emit(
            args,
            {'output': args.output, 'autorun': autorun, 'pages': pages, 'size': os.path.getsize(args.output)},
            [
                f'Created PDF cartridge: {quoted(args.output)} ({pages} pages, {os.path.getsize(args.output) / 1e6:.1f} MB)',
                f'Start file: {quoted(autorun) if autorun else "extract only"}',
            ],
        )
        return None
    write(args.output, script, args.force)
    emit(
        args,
        {'output': args.output, 'autorun': autorun, 'size': len(script.encode('utf-8'))},
        [
            f'Created SFX Python cart: {quoted(args.output)}',
            f'Start file: {quoted(autorun) if autorun else "extract only"}',
        ],
    )


def _cmd_diff(args):
    data = studio.compare(args.old, args.new, content_only=args.content_only)
    emit(
        args,
        data,
        [f'{key}: {len(data[key])}' for key in ('added', 'removed', 'changed', 'unchanged')]
        + [f'{key.upper()} {quoted(p)}' for key in ('added', 'removed', 'changed') for p in data[key]]
        + [f"Metadata changed: {data['metadata_changed']}"],
    )
    return 0 if data['identical'] else 1


def _cmd_batch(args):
    cmd = args.command
    jobs = (
        batch.load_plan(args.plan)
        if cmd == 'batch-run'
        else batch.make_jobs(
            cmd[6:],
            args.inputs,
            args.output,
            target_format=getattr(args, 'target_format', 'p16archiv'),
            method=getattr(args, 'method', 'auto'),
            exclude_cache=not getattr(args, 'include_cache', False),
        )
    )
    private = args.private_key
    password = None
    if any(j.action == 'sign' for j in jobs):
        if not private:
            raise ValueError('Signing jobs require --private-key')
        password = read_password(args, 'Private key password: ')
    result = batch.run_jobs(
        jobs,
        private_key=private,
        password=password.encode('utf-8') if password else None,
        stop_on_error=args.stop_on_error,
    )
    emit(
        args,
        result,
        [
            r['status'].upper()
            + ' '
            + r['action']
            + ' '
            + quoted(r['source'])
            + (' -> ' + quoted(r['output']) if r['output'] else '')
            + (': ' + quoted(r['error']) if 'error' in r else '')
            for r in result['results']
        ],
    )
    return 130 if result['cancelled'] else 0 if result['ok'] else 2


def _cmd_batch_verify(args):
    rows = studio.batch_verify(args.archives)
    emit(
        args,
        {'valid': all(r['valid'] for r in rows), 'results': rows},
        [
            ('OK ' if r['valid'] else 'FAIL ') + quoted(r['path']) + ('' if r['valid'] else ': ' + quoted(r['error']))
            for r in rows
        ],
    )
    return 0 if all(r['valid'] for r in rows) else 2


def _cmd_trust(args):
    cmd = args.command
    if cmd == 'crypto-info':
        data = security.inspect_file(args.archive)
        emit(args, data, ['Unauthenticated header: ' + json.dumps(data)])
    elif cmd == 'key-fingerprint':
        fp, _ = trust.identify(args.public_key)
        emit(args, {'fingerprint': fp}, [fp])
    else:
        store = trust.TrustStore(args.trust_store)
        if cmd == 'trust-add':
            fp = store.add(args.public_key, args.label, args.fingerprint)
            emit(args, {'fingerprint': fp}, ['Trusted: ' + fp])
        elif cmd == 'trust-remove':
            store.remove(args.fingerprint)
            emit(args, {'removed': args.fingerprint}, ['Removed trusted key'])
        else:
            rows = store.list()
            emit(args, {'keys': rows}, [r['fingerprint'] + ' ' + quoted(r['label']) for r in rows])


def _cmd_keys(args):
    cmd = args.command
    if cmd == 'verify-signature':
        data = (
            trust.TrustStore(args.trust_store).verify(args.archive, args.signature, args.fingerprint)
            if args.fingerprint
            else signatures.verify(args.archive, args.public_key, args.signature)
        )
        emit(args, data, ['Signature valid for supplied public key'])
    else:
        password = read_password(args, 'Private key password: ', confirm=cmd == 'keygen')
        if cmd == 'keygen':
            signatures.generate_keys(args.private_key, args.public_key, password.encode('utf-8'))
            emit(
                args,
                {'private_key': args.private_key, 'public_key': args.public_key},
                ['Created encrypted private key and public key'],
            )
        else:
            data = signatures.sign(
                args.archive, args.private_key, args.output, password.encode('utf-8'), overwrite=args.force
            )
            emit(args, data, ['Created detached signature: ' + quoted(args.output)])


def _cmd_crypt(args):
    cmd = args.command
    modern = (
        args.algorithm != 'hypercube7d'
        if cmd == 'encrypt'
        else os.path.isfile(args.archive) and security.is_modern(args.archive)
    )
    if not modern:
        crypto._require()
        if cmd == 'encrypt':
            print(
                'Note: Hypercube7D is a legacy format kept for compatibility; '
                'the default aes-256-gcm envelope is recommended for new files.',
                file=sys.stderr,
            )
    output_guard(args.output, [args.archive], args.force)
    if cmd == 'encrypt' and not modern:
        streaming.verify_file(args.archive)
    password = read_password(args, 'Password: ', confirm=cmd == 'encrypt')
    if modern and cmd == 'encrypt':
        security.encrypt_file(
            args.archive, args.output, password, algorithm=args.algorithm, kdf=args.kdf, overwrite=args.force
        )
    elif modern:
        security.decrypt_file(args.archive, args.output, password, overwrite=args.force)
    else:
        operation = crypto.encrypt_file if cmd == 'encrypt' else crypto.decrypt_file
        operation(args.archive, args.output, password, overwrite=args.force)
    emit(args, {'output': args.output}, [f'Created {quoted(args.output)}'])


HANDLERS = {
    **dict.fromkeys(('pack',), _cmd_pack),
    **dict.fromkeys(('recover', 'repair'), _cmd_recover),
    **dict.fromkeys(('list', 'info', 'verify'), _cmd_inspect),
    **dict.fromkeys(('extract',), _cmd_extract),
    **dict.fromkeys(('convert', 'recompress', 'add', 'remove', 'rename', 'metadata'), _cmd_edit),
    **dict.fromkeys(('sfx', 'pdf', 'detect'), _cmd_sfx),
    **dict.fromkeys(('diff',), _cmd_diff),
    **dict.fromkeys(
        ('batch-run', 'batch-pack', 'batch-extract', 'batch-convert', 'batch-recompress', 'batch-sign'), _cmd_batch
    ),
    **dict.fromkeys(('batch-verify',), _cmd_batch_verify),
    **dict.fromkeys(('key-fingerprint', 'trust-add', 'trust-list', 'trust-remove', 'crypto-info'), _cmd_trust),
    **dict.fromkeys(('keygen', 'sign', 'verify-signature'), _cmd_keys),
    **dict.fromkeys(('encrypt', 'decrypt'), _cmd_crypt),
}


def execute(args):
    """Run one parsed subcommand; handlers return an exit code or None (0)."""
    status = HANDLERS[args.command](args)
    return 0 if status is None else status


def parser():
    p = argparse.ArgumentParser(
        prog='p16archiv', description='Archive and SFX tools for py-16. No arguments opens the desktop GUI.'
    )
    p.add_argument('--version', action='version', version=f'%(prog)s {__version__}')
    sub = p.add_subparsers(dest='command')

    def command(name, help):
        c = sub.add_parser(name, help=help, description=help)
        c.add_argument('--json', action='store_true', help='Machine-readable JSON output on stdout')
        return c

    def inputs(c):
        c.add_argument('inputs', nargs='+', help='Files or folders (folder contents become archive-relative paths)')
        c.add_argument('--exclude-cache', action='store_true', help='Omit Python cache files and folders')

    def output(c, force=True):
        c.add_argument('-o', '--output', required=True)
        if force:
            c.add_argument('--force', action='store_true', help='Explicitly replace an existing output file')

    def method(c, modes=MODES):
        c.add_argument('-m', '--method', '--compression', type=str.lower, choices=modes, default='auto')

    def source(c):
        c.add_argument('archive')

    def meta(c, default=None):
        c.add_argument('--author', default=default)
        c.add_argument('--note', default=default)
        c.add_argument('--link', action='append', help='Repeat for multiple links')

    sub.add_parser('gui', help='Open the desktop GUI')
    c = command('pack', 'Create and verify an archive')
    inputs(c)
    output(c)
    method(c)
    meta(c, '')
    for name, help in [
        ('list', 'List verified members'),
        ('info', 'Show archive metadata and statistics'),
        ('verify', 'Verify structure and integrity'),
    ]:
        c = command(name, help)
        source(c)
        if name == 'list':
            c.add_argument('--search', default='', help='Case-insensitive path substring')
    c = command('extract', 'Extract all or selected members without overwriting different files')
    source(c)
    output(c, False)
    c.add_argument('--member', action='append', help='Exact archive path (repeat to select multiple files)')
    for name, help in [
        ('convert', 'Convert between P16, ZIP and TAR formats'),
        ('recompress', 'Save with a different compression policy'),
        ('add', 'Add files to an existing archive'),
        ('remove', 'Remove members'),
        ('rename', 'Rename or move a member'),
        ('metadata', 'Edit archive metadata'),
    ]:
        c = command(name, help)
        source(c)
        output(c)
        method(c)
        if name == 'add':
            inputs(c)
            c.add_argument('--prefix', default='', help='Archive-relative destination folder')
        if name == 'remove':
            c.add_argument('members', nargs='+')
        if name == 'rename':
            c.add_argument('old')
            c.add_argument('new')
        if name == 'metadata':
            meta(c)
            c.add_argument('--clear-links', action='store_true')
    for name, help in [
        ('sfx', 'Generate a self-extracting Python cart'),
        ('pdf', 'Generate a PDF cartridge with cover, manual and screenshots (needs py-16)'),
        ('detect', 'Find possible start files without executing them'),
    ]:
        c = command(name, help)
        inputs(c)
        c.add_argument(
            '--from-archive',
            action='store_true',
            help='Read a single existing P16, ZIP or TAR archive instead of source files',
        )
        if name in ('sfx', 'pdf'):
            output(c)
            method(c, ('auto', 'store', 'zlib'))
            g = c.add_mutually_exclusive_group()
            g.add_argument('--autorun', help='Exact .py, .p16 or .pdf member path')
            g.add_argument('--detect', action='store_true', help='Select the single recognized start candidate')
            c.add_argument('--include-cache', action='store_true', help='Keep caches in modular Python carts')
            c.add_argument('--manual', help='UTF-8 manual text file')
            c.add_argument('--canvas', help='Background .p16canvas file')
            c.add_argument('--preset', choices=tuple(PRESETS), default='Classic')
            c.add_argument('--title')
            c.add_argument('--opaque-canvas', action='store_true')
            c.add_argument('--hide-header', action='store_true')
        if name == 'pdf':
            c.add_argument('--author')
            c.add_argument('--cover', help='Cover picture (PNG or JPEG)')
            c.add_argument(
                '--shot', action='append', metavar='FILE[=CAPTION]', help='Screenshot for the manual, repeatable'
            )
            for option, text in (
                ('--background', 'Cover background'),
                ('--band', 'Title band'),
                ('--title-color', 'Title text'),
                ('--author-color', 'Author text'),
            ):
                c.add_argument(option, metavar='COLOR', help=text + ' color: 0-255 or #RRGGBB')
            c.add_argument('--font', choices=('helvetica', 'courier', 'times', 'pixel'))
            c.add_argument('--title-size', type=int)
    c = command('diff', 'Compare member paths, contents and metadata (exit 1 for differences)')
    c.add_argument('old')
    c.add_argument('new')
    c.add_argument(
        '--content-only', action='store_true', help='Ignore metadata differences when determining the exit code'
    )
    for name in ('encrypt', 'decrypt'):
        c = command(name, f'{name.capitalize()} using authenticated encryption (or legacy Hypercube7D)')
        source(c)
        output(c)
        c.add_argument(
            '--password-stdin', action='store_true', help='Read one password line from stdin instead of a hidden prompt'
        )
        if name == 'encrypt':
            c.add_argument(
                '--algorithm',
                choices=(*security.ALGORITHMS, 'hypercube7d'),
                default='aes-256-gcm',
                help='Default: aes-256-gcm (.p16enc envelope). hypercube7d is legacy and must be chosen explicitly.',
            )
            c.add_argument(
                '--kdf', choices=('auto', 'argon2id', 'scrypt'), default='auto', help='KDF for AES/ChaCha envelopes'
            )
    c = command('batch-verify', 'Verify multiple archives and report each result')
    c.add_argument('archives', nargs='+')
    c = command('keygen', 'Create an encrypted Ed25519 key pair')
    c.add_argument('--private-key', required=True)
    c.add_argument('--public-key', required=True)
    c.add_argument('--password-stdin', action='store_true')
    c = command('sign', 'Sign exact file bytes with a detached Ed25519 signature')
    source(c)
    output(c)
    c.add_argument('--private-key', required=True)
    c.add_argument('--password-stdin', action='store_true')
    c = command('verify-signature', 'Verify a detached signature against a trusted public key')
    source(c)
    g = c.add_mutually_exclusive_group(required=True)
    g.add_argument('--public-key')
    g.add_argument('--fingerprint')
    c.add_argument('--signature', required=True)
    c.add_argument('--trust-store', default=str(trust.DEFAULT_STORE))
    c = command('crypto-info', 'Inspect unauthenticated P16A envelope metadata')
    source(c)
    c = command('key-fingerprint', 'Print an Ed25519 public key fingerprint')
    c.add_argument('--public-key', required=True)
    for name in ('trust-add', 'trust-list', 'trust-remove'):
        c = command(name, 'Manage the local trusted publisher key store')
        c.add_argument('--trust-store', default=str(trust.DEFAULT_STORE))
        if name != 'trust-list':
            c.add_argument('--fingerprint', required=True)
        if name == 'trust-add':
            c.add_argument('--public-key', required=True)
            c.add_argument('--label', required=True)
    c = command('recover', 'Scan a damaged native archive and report individually valid members')
    source(c)
    c = command('repair', 'Create a new native archive from recovered members; never overwrite')
    source(c)
    output(c, False)
    method(c)
    for name in ('batch-run', 'batch-pack', 'batch-extract', 'batch-convert', 'batch-recompress', 'batch-sign'):
        c = command(name, 'Run independent no-clobber batch jobs')
        if name == 'batch-run':
            c.add_argument('plan', help='Review and run a .p16batch JSON plan')
        else:
            c.add_argument('inputs', nargs='+')
            output(c, False)
            if name in ('batch-pack', 'batch-convert'):
                c.add_argument('--target-format', choices=formats.FORMATS, default='p16archiv')
            if name in ('batch-pack', 'batch-convert', 'batch-recompress'):
                method(c)
            if name == 'batch-pack':
                c.add_argument('--include-cache', action='store_true')
        c.add_argument('--stop-on-error', action='store_true')
        c.add_argument('--private-key')
        c.add_argument('--password-stdin', action='store_true')
    return p


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)
    try:
        if args.command in (None, 'gui'):
            from .gui import launch

            launch()
            return 0
        return execute(args)
    except (KeyboardInterrupt, streaming.Cancelled):
        print('Interrupted', file=sys.stderr)
        return 130
    except Exception as exc:
        # Keep errors off stdout for scripts; quote untrusted control characters.
        print('Error: ' + str(exc).encode('unicode_escape').decode('ascii'), file=sys.stderr)
        return 2
