"""Decides, by reading the code, whether a reported SQL injection is impossible.

An f-string in a query looks dangerous, but it is only dangerous if text from outside can get into
it. `for table in ("a", "b"): execute(f"DELETE FROM {table} ...")` can't be injected. This follows
every value put into the query back to where it was set, and says "fixed" only when all of them are
written in the code itself. Anything it does not understand counts as not fixed. Python only.
"""
from __future__ import annotations

import ast
import re

_SQL = re.compile(r"\b(?:select|insert|update|delete|drop|alter|create|replace|truncate|pragma)\b", re.I)
_CLAIM = re.compile(r"\bsql\b.{0,80}\b(?:inject\w*|interpolat\w*)|\b(?:inject\w*|interpolat\w*).{0,80}\bsql\b", re.I | re.S)
_EXECUTE = {"execute", "executemany", "executescript"}
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def is_injection_claim(text: str) -> bool:
    return bool(_CLAIM.search(text))


def _params(fn) -> set[str]:
    a = fn.args
    return {p.arg for p in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg) if p}


def _set_to(name: str, scope: ast.AST) -> list[tuple[ast.AST, bool]] | None:
    """Every value `name` gets in this scope, as (value, taken from a loop); None if one is unclear."""
    values: list[tuple[ast.AST, bool]] = []
    stores = 0
    for n in ast.walk(scope):
        if isinstance(n, ast.Name) and n.id == name and not isinstance(n.ctx, ast.Load):
            stores += 1
        elif isinstance(n, ast.Assign):
            values += [(n.value, False) for t in n.targets if isinstance(t, ast.Name) and t.id == name]
        elif isinstance(n, (ast.AnnAssign, ast.NamedExpr)) and n.value is not None:
            if isinstance(n.target, ast.Name) and n.target.id == name:
                values.append((n.value, False))
        elif isinstance(n, (ast.For, ast.AsyncFor, ast.comprehension)):
            if isinstance(n.target, ast.Name) and n.target.id == name:
                values.append((n.iter, True))
        elif isinstance(n, ast.Global) and name in n.names:
            return None
    return values if stores == len(values) else None


def _fixed(e: ast.AST, scopes: list[ast.AST], seen: frozenset = frozenset(), by_name: bool = False) -> bool:
    """Is this value completely written in the code? `scopes`: the functions around it, then the module."""
    def ok(x: ast.AST) -> bool:
        return _fixed(x, scopes, seen)

    if isinstance(e, ast.Constant):
        return True
    if isinstance(e, ast.Tuple):
        return all(map(ok, e.elts))
    if isinstance(e, (ast.List, ast.Set)):      # under a name, something could be added to it later
        return not by_name and all(map(ok, e.elts))
    if isinstance(e, ast.JoinedStr):
        return all(map(ok, e.values))
    if isinstance(e, ast.FormattedValue):
        return ok(e.value)
    if isinstance(e, ast.IfExp):
        return ok(e.body) and ok(e.orelse)
    if isinstance(e, ast.BinOp):
        if isinstance(e.op, ast.Mult):          # "?, " * len(ids): only the number of copies varies
            return any(isinstance(s, ast.Constant) and isinstance(s.value, str) for s in (e.left, e.right)) or (
                ok(e.left) and ok(e.right))
        return ok(e.left) and ok(e.right)
    if isinstance(e, (ast.GeneratorExp, ast.ListComp)):
        return ok(e.elt)
    if isinstance(e, ast.Call):                 # ", ".join("?" for _ in ids)
        f = e.func
        return (isinstance(f, ast.Attribute) and f.attr == "join" and isinstance(f.value, ast.Constant)
                and len(e.args) == 1 and ok(e.args[0]))
    if isinstance(e, ast.Name) and e.id not in seen:
        for i, scope in enumerate(scopes):
            if isinstance(scope, _FUNCTIONS) and e.id in _params(scope):
                return False
            values = _set_to(e.id, scope)
            if values is None:
                return False
            if values:
                return all(_fixed(v, scopes[i:], seen | {e.id}, by_name=not loop) for v, loop in values)
    return False


def _has_sql(e: ast.AST) -> bool:
    return any(isinstance(n, ast.Constant) and isinstance(n.value, str) and _SQL.search(n.value) for n in ast.walk(e))


def injection_impossible(source: str, start: int, end: int) -> str | None:
    """For a claim about lines start-end: why no outside text can get into the queries there.
    None when it can, or when that can't be told for sure."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    around: dict[ast.AST, list[ast.AST]] = {}

    def visit(node: ast.AST, scopes: list[ast.AST]) -> None:
        around[node] = scopes
        inner = [node, *scopes] if isinstance(node, _FUNCTIONS) else scopes
        for child in ast.iter_child_nodes(node):
            visit(child, inner)

    visit(tree, [tree])

    def near(n: ast.AST) -> bool:
        return n.lineno <= end + 2 and (n.end_lineno or n.lineno) >= start - 2

    def built(n: ast.AST) -> bool:              # a query put together from parts
        dynamic = (isinstance(n, ast.JoinedStr) and any(isinstance(v, ast.FormattedValue) for v in n.values)
                   or isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Add, ast.Mod))
                   or isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "format")
        return dynamic and _has_sql(n)

    queries = [n for n in around if built(n)]
    pointed = [n for n in queries if near(n)]
    if not pointed:
        return None
    # Judge the whole functions involved, so a real injection a few lines away is never waved through.
    homes = {id(around[n][0]) for n in pointed}
    runs = [n.args[0] for n in around if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr in _EXECUTE and n.args]
    if not all(_fixed(n, around[n]) for n in [*queries, *runs] if id(around[n][0]) in homes):
        return None
    names = sorted({v.id for q in pointed for f in ast.walk(q) if isinstance(f, ast.FormattedValue)
                    for v in ast.walk(f.value) if isinstance(v, ast.Name)})
    what = f" ({', '.join(f'`{n}`' for n in names)})" if names else ""
    return f"Every part put into this query{what} is written in the code itself, so no text from a user can get into it."
