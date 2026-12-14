"""Sequential, explicit, no-clobber batch plans. No executable commands in plans."""

from dataclasses import dataclass, asdict
import json
import os
from pathlib import Path
import time
from . import archive, formats, packing, streaming, studio, signatures
from .explorer import ArchiveDocument
from .fileio import require_distinct
from .sources import collect

ACTIONS = ('verify', 'pack', 'extract', 'convert', 'recompress', 'sign')
MODES = ('auto', 'store', 'zlib', 'lzma', 'bzip2')
MAX_JOBS = 1000
MAX_PLAN = 2 * 1024 * 1024


@dataclass(frozen=True)
class Job:
    action: str
    source: str
    output: str = ''
    method: str = 'auto'
    exclude_cache: bool = True


def _absolute(value):
    if not isinstance(value, str) or not value or '\0' in value or len(value) > 32768:
        raise ValueError('Invalid job path')
    return os.path.abspath(os.path.expanduser(value))


def validate_jobs(jobs):
    result = []
    for job in jobs:
        if not isinstance(job, Job):
            raise ValueError('Expected Job objects')
        if job.action not in ACTIONS or job.method not in MODES or type(job.exclude_cache) is not bool:
            raise ValueError('Invalid job action, method or cache policy')
        source = _absolute(job.source)
        if job.action == 'verify':
            if job.output != '':
                raise ValueError('Verify jobs do not have an output')
            output = ''
        else:
            output = _absolute(job.output)
            if job.action in ('pack', 'convert', 'recompress'):
                formats.format_for(output, strict=True)
            if job.action == 'recompress' and formats.format_for(source, strict=True) != formats.format_for(
                output, strict=True
            ):
                raise ValueError('Recompress requires the same source and destination format')
            if job.action == 'sign' and not output.lower().endswith('.p16sig'):
                raise ValueError('Signature output must end in .p16sig')
        if job.action not in ('pack', 'sign'):
            formats.format_for(source, strict=True)
        result.append(Job(job.action, source, output, job.method, job.exclude_cache))
        if len(result) > MAX_JOBS:
            raise ValueError('Too many jobs')
    if not result:
        raise ValueError('Select at least one job')
    return result


def _key(path):
    # Conservative case-folding also rejects ambiguous names on case-insensitive volumes.
    return os.path.realpath(path).casefold()


def _contains(a, b):
    try:
        return os.path.commonpath((a, b)) == a
    except ValueError:
        return False


def preflight(jobs, private_key=None):
    jobs = validate_jobs(jobs)
    sources = [_key(j.source) for j in jobs]
    if private_key:
        sources.append(_key(private_key))
    targets = []
    for job in jobs:
        if not job.output:
            continue
        target = _key(job.output)
        if any(_contains(s, target) or _contains(target, s) for s in sources):
            raise ValueError('Output overlaps a batch input: ' + job.output)
        if any(_contains(t, target) or _contains(target, t) for t in targets):
            raise ValueError('Overlapping batch outputs: ' + job.output)
        targets.append(target)
    return jobs


def save_plan(path, jobs, *, overwrite=False):
    jobs = preflight(jobs)
    for job in jobs:
        if _contains(_key(job.source), _key(path)) or (job.output and _contains(_key(job.output), _key(path))):
            raise ValueError('Plan file overlaps a job input or output')
    data = {'version': 1, 'jobs': [asdict(j) for j in jobs]}
    if len((json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8')) > MAX_PLAN:
        raise ValueError('Batch plan too large')
    studio.save_report(path, data, overwrite=overwrite)


def load_plan(path):
    with open(path, 'rb') as f:
        data = f.read(MAX_PLAN + 1)
    if len(data) > MAX_PLAN:
        raise ValueError('Batch plan too large')
    data = json.loads(data)
    if (
        not isinstance(data, dict)
        or set(data) != {'version', 'jobs'}
        or type(data['version']) is not int
        or data['version'] != 1
        or not isinstance(data['jobs'], list)
        or len(data['jobs']) > MAX_JOBS
    ):
        raise ValueError('Invalid batch plan')
    jobs = []
    for row in data['jobs']:
        if not isinstance(row, dict) or not {'action', 'source'} <= set(row) <= {
            'action',
            'source',
            'output',
            'method',
            'exclude_cache',
        }:
            raise ValueError('Invalid job fields')
        # Saved plans use absolute paths; reject cwd-dependent plans.
        for k in ('source', 'output'):
            if k in row and row[k] != '' and (not isinstance(row[k], str) or not os.path.isabs(row[k])):
                raise ValueError('Batch plan paths must be absolute')
        jobs.append(Job(**row))
    return preflight(jobs)


def make_jobs(action, sources, output_dir=None, *, target_format='p16archiv', method='auto', exclude_cache=True):
    if target_format not in formats.FORMATS:
        raise ValueError('Unsupported target format')
    if action != 'verify' and not output_dir:
        raise ValueError('Select an output directory')
    jobs = []
    for source in sources:
        source = _absolute(source)
        name = Path(source).name
        if not name:
            raise ValueError('Cannot use a filesystem root as a job input')
        if action in ('extract', 'convert', 'recompress'):
            fmt = formats.format_for(source, strict=True)
            suffix = next(
                s
                for s in ('.tar.gz', '.tar.bz2', '.tar.xz', '.p16archiv', '.tgz', '.tbz2', '.txz', '.zip', '.tar')
                if name.lower().endswith(s)
            )
            stem = name[: -len(suffix)]
            if not stem or stem in ('.', '..'):
                raise ValueError('Invalid archive base name')
            name = stem if action == 'extract' else stem + '.' + (fmt if action == 'recompress' else target_format)
        elif action == 'pack':
            name += '.' + target_format
        elif action == 'sign':
            name += '.p16sig'
        output = '' if action == 'verify' else str(Path(output_dir) / name)
        jobs.append(Job(action, source, output, method, exclude_cache))
    return preflight(jobs)


def _run(job, progress, status, cancel, private_key, password):
    streaming.check_cancel(cancel)
    if os.path.islink(job.source):
        raise ValueError('Symbolic link input')
    if job.output:
        require_distinct(job.source, job.output)
        if os.path.lexists(job.output):
            raise FileExistsError('Output already exists: ' + job.output)
        if not Path(job.output).parent.is_dir():
            raise ValueError('Output parent directory does not exist')
    callbacks = dict(progress_cb=progress, status_cb=status, cancel=cancel)
    if job.action == 'verify':
        return asdict(studio.verify_path(job.source, **callbacks))
    if job.action == 'pack':
        entries = collect([job.source], exclude_cache=job.exclude_cache)
        if formats.format_for(job.output) == 'p16archiv':
            return asdict(packing.pack_file(entries, job.output, compression=job.method, **callbacks))
        if (
            len(entries) > formats.MAX_MEMBERS
            or any(os.path.getsize(p) > formats.MAX_FILE for p, _ in entries)
            or sum(os.path.getsize(p) for p, _ in entries) > formats.MAX_TOTAL
        ):
            raise ValueError('External archive size or member count limit exceeded')
        doc = ArchiveDocument(archive.build_archive(entries, compression='store'))
        streaming.check_cancel(cancel)
        return asdict(doc.save(job.output, job.method).info)
    if job.action == 'extract':
        fmt = formats.format_for(job.source)
        # Verify external files before reserving a new destination directory.
        doc = ArchiveDocument.open(job.source) if fmt != 'p16archiv' else None
        streaming.check_cancel(cancel)
        os.mkdir(job.output)
        try:
            if doc is None:
                return asdict(streaming.extract_file(job.source, job.output, **callbacks))
            return asdict(archive.extract_records(doc.records, job.output, progress_cb=progress, status_cb=status))
        except BaseException:
            # Never recursively delete a destination; completed files may remain.
            try:
                os.rmdir(job.output)
            except OSError:
                pass
            raise
    if job.action in ('convert', 'recompress'):
        doc = ArchiveDocument.open(job.source)
        streaming.check_cancel(cancel)
        info = asdict(doc.save(job.output, job.method).info)
        if formats.format_for(job.output) != 'p16archiv':
            info['warning'] = 'External export preserves regular file paths and bytes only.'
        return info
    if not private_key or not password:
        raise ValueError('Signing requires a private key and password supplied separately')
    require_distinct(private_key, job.output)
    return signatures.sign(job.source, private_key, job.output, password)


def run_jobs(
    jobs,
    *,
    private_key=None,
    password=None,
    stop_on_error=False,
    report=lambda row: None,
    progress_cb=lambda p: None,
    status_cb=lambda s: None,
    cancel=lambda: False,
):
    """Run independent jobs serially, never replace outputs, return all statuses.

    Cancellation is cooperative for native operations and between other jobs.
    Previously published outputs are intentionally retained. Not a transaction.
    """
    jobs = preflight(jobs, private_key)
    rows = []
    halted = None
    for i, job in enumerate(jobs):
        started = time.monotonic()
        row = {'index': i + 1, **asdict(job)}
        if halted or cancel():
            halted = halted or 'cancelled'
            row['status'] = 'skipped'
            row['reason'] = halted
        else:
            status_cb(f'{i + 1}/{len(jobs)}: {job.action} {job.source}')
            try:
                row['result'] = _run(
                    job,
                    lambda p: progress_cb((i + max(0, min(100, p)) / 100) / len(jobs) * 100),
                    status_cb,
                    cancel,
                    private_key,
                    password,
                )
                row['status'] = 'ok'
            except streaming.Cancelled:
                row['status'] = 'cancelled'
                halted = 'cancelled'
            except Exception as exc:
                row['status'] = 'failed'
                row['error'] = str(exc)
                if stop_on_error:
                    halted = 'stopped after error'
            if job.output and row['status'] != 'ok':
                row['output_present'] = os.path.lexists(job.output)
        row['seconds'] = round(time.monotonic() - started, 3)
        rows.append(row)
        report(row)
        progress_cb((i + 1) / len(jobs) * 100)
    return {
        'version': 1,
        'cancelled': halted == 'cancelled',
        'ok': all(r['status'] == 'ok' for r in rows),
        'results': rows,
    }
