"""AST linter for the server's Python-subset VM. lint_source(src, entry) -> list of violations (empty = clean)."""
import ast

MAX_BYTES = 24576
BANNED_NODES = {
    ast.Tuple: "tuple (use lists)", ast.Lambda: "lambda", ast.ClassDef: "class", ast.Try: "try/except",
    ast.With: "with", ast.Yield: "yield", ast.YieldFrom: "yield from", ast.Global: "global", ast.Nonlocal: "nonlocal",
    ast.Delete: "del", ast.Assert: "assert", ast.ListComp: "list comprehension", ast.DictComp: "dict comprehension",
    ast.SetComp: "set comprehension", ast.GeneratorExp: "generator expression", ast.Set: "set literal",
    ast.AsyncFunctionDef: "async def", ast.Await: "await", ast.Raise: "raise", ast.JoinedStr: "f-string",
    ast.Starred: "star-args", ast.NamedExpr: "walrus", ast.Slice: "slice",
    ast.ImportFrom: "from-import", ast.Match: "match",
}
BANNED_AUG = (ast.FloorDiv, ast.Mod, ast.Pow, ast.BitAnd, ast.BitOr, ast.BitXor, ast.LShift, ast.RShift, ast.MatMult)


def lint_source(src: str, entry: str = "step"):
    v = []
    if not isinstance(src, str) or not src.strip():
        return ["empty source"]
    n = len(src.encode("utf-8"))
    if n > MAX_BYTES:
        v.append(f"source is {n} bytes > {MAX_BYTES}")
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return v + [f"python syntax error line {e.lineno}: {e.msg}"]
    fns = {f.name: f for f in tree.body if isinstance(f, ast.FunctionDef)}
    if entry not in fns:
        v.append(f"missing top-level def {entry}(telem, mem)")
    elif [a.arg for a in fns[entry].args.args] != ["telem", "mem"]:
        v.append(f"{entry} must take exactly (telem, mem)")
    for node in ast.walk(tree):
        ln = getattr(node, "lineno", "?")
        for t, name in BANNED_NODES.items():
            if isinstance(node, t):
                v.append(f"line {ln}: {name} not supported by VM")
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name != "math" or a.asname:
                    v.append(f"line {ln}: only 'import math' allowed (got {a.name})")
        if isinstance(node, ast.Compare):
            for op in node.ops:
                if isinstance(op, (ast.Is, ast.IsNot)):
                    v.append(f"line {ln}: 'is'/'is not' not supported (use == None)")
        if isinstance(node, ast.AugAssign) and isinstance(node.op, BANNED_AUG):
            v.append(f"line {ln}: augmented operator not supported")
        if isinstance(node, ast.FunctionDef):
            if node.decorator_list:
                v.append(f"line {ln}: decorators not supported")
            a = node.args
            if a.vararg or a.kwarg or a.kwonlyargs or a.defaults:
                v.append(f"line {ln}: *args/**kwargs/default args not supported")
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, (ast.Tuple, ast.List)):
                    v.append(f"line {ln}: unpacking assignment not supported")
        if isinstance(node, ast.For) and isinstance(node.target, (ast.Tuple, ast.List)):
            v.append(f"line {ln}: unpacking in for-loop not supported")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in (
                "open", "print", "eval", "exec", "__import__", "input", "getattr", "setattr", "globals", "locals"):
            v.append(f"line {ln}: call to {node.func.id}() not allowed")
    return sorted(set(v))
