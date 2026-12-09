"""Static discovery and adaptation of conventional py16 Python entrypoints.

No game code is executed during archive creation.
"""
import ast
import os
import posixpath
import sys


def _main_guard(node):
    return (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
            and isinstance(node.test.left, ast.Name) and node.test.left.id == '__name__'
            and len(node.test.ops) == 1 and isinstance(node.test.ops[0], ast.Eq)
            and len(node.test.comparators) == 1
            and isinstance(node.test.comparators[0], ast.Constant)
            and node.test.comparators[0].value == '__main__')


def adapt_starter(source, filename='<starter>'):
    """Replace one conventional py16.run call with callback capture.

    Supports direct calls and standard __main__ guards, positional callbacks
    and update/draw/init keyword arguments. Other boot patterns are rejected.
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
        return ((isinstance(f, ast.Name) and f.id in functions) or
                (isinstance(f, ast.Attribute) and f.attr == 'run' and
                 isinstance(f.value, ast.Name) and f.value.id in modules))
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
    # The generated starter uses a reserved name to communicate its callbacks.
    if any(isinstance(n, ast.Name) and n.id == '_p16archiv_callbacks' for n in ast.walk(tree)):
        raise ValueError(f'{filename}: reserved callback name already used')
    body[i] = ast.copy_location(ast.Assign(
        targets=[ast.Name(id='_p16archiv_callbacks', ctx=ast.Store())],
        value=ast.Tuple(elts=[args.get(n, ast.Constant(value=None)) for n in names], ctx=ast.Load())), node)
    # The module has a unique name, but the normal main guard must still run.
    if guard is not None:
        guard.test = ast.Constant(value=True)
    ast.fix_missing_locations(tree)
    result = ast.unparse(tree) + '\n'
    compile(result, filename, 'exec')
    return result


def is_cache(name):
    parts = name.replace('\\', '/').split('/')
    return '__pycache__' in parts or parts[-1].lower().endswith(('.pyc', '.pyo'))


def discover_entries(entries):
    """Return native carts and statically recognised Python starters."""
    import tokenize
    from .archive import norm_arcname, _deduplicate
    used, candidates = set(), []
    for source, name in entries:
        name = _deduplicate(norm_arcname(name), used)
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
