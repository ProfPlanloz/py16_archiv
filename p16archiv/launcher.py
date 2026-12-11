"""Static discovery and adaptation of conventional py16 Python entrypoints.

No game code is executed during archive creation.
"""

import ast
import posixpath
import re


def _main_guard(node):
    return (
        isinstance(node, ast.If)
        and isinstance(node.test, ast.Compare)
        and isinstance(node.test.left, ast.Name)
        and node.test.left.id == '__name__'
        and len(node.test.ops) == 1
        and isinstance(node.test.ops[0], ast.Eq)
        and len(node.test.comparators) == 1
        and isinstance(node.test.comparators[0], ast.Constant)
        and node.test.comparators[0].value == '__main__'
    )


CAPTURE = '_p16archiv_capture'
_NEWLINE = re.compile(r'\r\n|\r|\n')


def _splice(source, edits):
    """Replace AST node spans in ``source`` without changing any line number.

    AST columns are UTF-8 byte offsets. A span covering several lines is
    replaced by a parenthesised expression padded with the same number of
    line breaks, so all following code keeps its original line.
    """
    starts = [0] + [m.end() for m in _NEWLINE.finditer(source)]

    def offset(lineno, col):
        line = source[starts[lineno - 1] :]
        return starts[lineno - 1] + len(line.encode('utf-8')[:col].decode('utf-8'))

    spans = []
    for node, text in edits:
        breaks = node.end_lineno - node.lineno
        if breaks:
            text = '(' + text + '\n' * breaks + ')'
        spans.append((offset(node.lineno, node.col_offset), offset(node.end_lineno, node.end_col_offset), text))
    for start, end, text in sorted(spans, reverse=True):
        source = source[:start] + text + source[end:]
    return source


def adapt_starter(source, filename='<starter>'):
    """Redirect one conventional py16.run call to the launcher's callback capture.

    Supports direct calls and standard __main__ guards, positional callbacks
    and update/draw/init keyword arguments. Other boot patterns are rejected.
    Only the call target and the guard condition are rewritten; comments and
    line numbers are preserved, so tracebacks point at the original lines.
    """
    tree = ast.parse(source, filename=filename)
    modules, functions = set(), set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            modules.update(a.asname or a.name for a in node.names if a.name == 'py16')
        elif isinstance(node, ast.ImportFrom) and node.module == 'py16' and not node.level:
            functions.update(a.asname or a.name for a in node.names if a.name == 'run')

    def is_run(node):
        if not isinstance(node, ast.Call):
            return False
        f = node.func
        return (isinstance(f, ast.Name) and f.id in functions) or (
            isinstance(f, ast.Attribute) and f.attr == 'run' and isinstance(f.value, ast.Name) and f.value.id in modules
        )

    calls = [n for n in ast.walk(tree) if is_run(n)]
    if len(calls) != 1:
        raise ValueError(f'{filename}: expected exactly one conventional py16.run() call')
    call = calls[0]
    scopes = [(tree.body, None)] + [(n.body, n) for n in tree.body if _main_guard(n)]
    for body, guard in scopes:
        for i, node in enumerate(body):
            if isinstance(node, ast.Expr) and node.value is call:
                break
        else:
            continue
        break
    else:
        raise ValueError(f'{filename}: py16.run() must be a top-level statement or in a __main__ guard')
    names = ('update', 'draw', 'init')
    if len(call.args) > 3 or any(isinstance(a, ast.Starred) for a in call.args):
        raise ValueError(f'{filename}: unsupported py16.run() arguments')
    args = dict(zip(names, call.args))
    for kw in call.keywords:
        if kw.arg not in names or kw.arg in args:
            raise ValueError(f'{filename}: unsupported or duplicate py16.run() keyword: {kw.arg}')
        args[kw.arg] = kw.value
    if not all(name in args for name in names[:2]):
        raise ValueError(f'{filename}: update and draw callbacks are required')
    # The launcher provides the capture function and reads the callbacks back.
    reserved = {'_p16archiv_callbacks', CAPTURE}
    if any(isinstance(n, ast.Name) and n.id in reserved for n in ast.walk(tree)):
        raise ValueError(f'{filename}: reserved callback name already used')
    # Edit only the call target (and the guard condition) in the original text,
    # so comments, layout and every line number stay as written.
    edits = [(call.func, CAPTURE)]
    # The module has a unique name, but the normal main guard must still run.
    if guard is not None:
        edits.append((guard.test, 'True'))
    result = _splice(source, edits)
    compile(result, filename, 'exec')
    return result


def is_cache(name):
    parts = name.replace('\\', '/').split('/')
    return '__pycache__' in parts or parts[-1].lower().endswith(('.pyc', '.pyo'))


def discover_entries(entries):
    """Return native carts and statically recognised Python starters."""
    import tokenize
    from .archive import norm_arcname, _UniqueNames

    used, candidates = _UniqueNames(), []
    for source, name in entries:
        name = used.unique(norm_arcname(name))
        used.add(name)
        if is_cache(name):
            continue
        ext = posixpath.splitext(name)[1].lower()
        if ext in ('.p16', '.pdf'):
            candidates.append((name, 'native'))
        elif ext == '.py':
            try:
                with tokenize.open(source) as handle:
                    adapt_starter(handle.read(), name)
            except (OSError, UnicodeError, SyntaxError, ValueError):
                continue
            candidates.append((name, 'python'))
    return candidates
