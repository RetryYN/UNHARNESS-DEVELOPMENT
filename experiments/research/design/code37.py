"""Infer restricted iteration counts and direct dependencies. No source execution."""
import ast
import textwrap


def _name(node):
    return node.id if isinstance(node, ast.Name) else None


def _walk(source):
    root = ast.parse(textwrap.dedent(source))
    functions = [n for n in root.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    if len(functions) != 1:
        raise ValueError("one function required")
    fn = functions[0]
    args = {a.arg for a in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs)}
    if args & {"range", "len"}:
        raise ValueError("shadowed builtin")
    env = {k:k for k in args}

    def expr(node):
        if isinstance(node, ast.Name):
            return env.get(node.id, node.id if node.id.isupper() else None)
        if isinstance(node, ast.Constant) and type(node.value) is int and node.value >= 0:
            return node.value
        if (isinstance(node, ast.Call) and _name(node.func) == "len"
                and len(node.args) == 1 and not node.keywords):
            arg = expr(node.args[0])
            return ("len", arg) if isinstance(arg, str) else None
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mult, ast.FloorDiv)):
            a, b = expr(node.left), expr(node.right)
            if a is not None and b is not None:
                return ("*" if isinstance(node.op, ast.Mult) else "//", a, b)
        return None

    def loop(node):
        call = node.iter
        if not isinstance(call, ast.Call) or _name(call.func) != "range" or call.keywords:
            raise ValueError("unknown iterator")
        bounds = list(map(expr, call.args))
        if len(bounds) == 1:
            bounds = [0, *bounds]
        if len(bounds) == 2:
            bounds.append(1)
        if len(bounds) != 3 or bounds[0] != 0 or None in bounds or bounds[2] == 0:
            raise ValueError("unresolved range")
        return tuple(bounds[1:])

    def block(node):
        iterations = [loop(node)]
        terminals = (ast.Break, ast.Continue, ast.Return, ast.Raise, ast.Yield,
                     ast.YieldFrom, ast.Try, ast.While, ast.AsyncFor, ast.comprehension,
                     ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
        if any(isinstance(n, terminals) for n in ast.walk(node)):
            raise ValueError("outcome-dependent execution")
        body = node.body
        if len(body) == 1 and isinstance(body[0], ast.For):
            if _name(node.target) in env:
                raise ValueError("loop variable aliases argument")
            iterations.extend(block(body[0])[0])
            while len(body) == 1 and isinstance(body[0], ast.For):
                body = body[0].body
        if any(isinstance(n, ast.For) for s in body for n in ast.walk(s)):
            raise ValueError("multiple loop bodies")
        calls = []
        for stmt in body:
            if isinstance(stmt, (ast.Assign, ast.Expr, ast.AugAssign)):
                if any(isinstance(n, (ast.BoolOp, ast.IfExp)) for n in ast.walk(stmt)):
                    continue
                calls.extend(ast.unparse(c.func) for c in ast.walk(stmt) if isinstance(c, ast.Call))
        return iterations, calls, body[0].lineno

    if any(isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
           and n.id in ("len", "range") for n in ast.walk(fn)):
        raise ValueError("builtin overwritten")
    guard = None
    found = []
    for stmt in fn.body:
        if isinstance(stmt, ast.For):
            found.append(block(stmt))
        elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            for target in targets:
                if _name(target):
                    env[target.id] = expr(stmt.value)
        elif isinstance(stmt, ast.If):
            if not (isinstance(stmt.test, ast.UnaryOp) and isinstance(stmt.test.op, ast.Not)
                    and len(stmt.body) == 1 and isinstance(stmt.body[0], ast.Return)
                    and not stmt.orelse):
                raise ValueError("execution guard")
            if found:
                raise ValueError("post-loop branch")
            guard = expr(stmt.test.operand)
            if not isinstance(guard, str):
                raise ValueError("unknown guard")
        elif isinstance(stmt, (ast.With, ast.Try, ast.While, ast.AsyncFor, ast.Match, ast.AugAssign)):
            raise ValueError("unsupported control flow")
        elif isinstance(stmt, ast.Return):
            if not found:
                raise ValueError("early return")
            break
    if len(found) != 1:
        raise ValueError("single loop required")
    counts, calls, line = found[0]
    if guard is not None and counts[0][0] not in (guard, ("len", guard)):
        raise ValueError("unrelated early return")
    return counts, calls, line


def analyze(source):
    try:
        counts, calls, line = _walk(source)
    except (SyntaxError, ValueError):
        return None
    return {"ranges": counts, "calls": calls, "body_line": line}


def batch_rule(source):
    """Return extent and step symbols of a single variable-step outer loop."""
    data = analyze(source)
    if not data or len(data["ranges"]) != 1:
        return None
    count, step = data["ranges"][0]
    if isinstance(count, tuple) and count[0] == "len":
        count = count[1]
    if isinstance(count, str) and isinstance(step, str) and count != step:
        return count, step
    return None


def visits(data, parameters):
    def resolve(term):
        if isinstance(term, int):
            return term
        if isinstance(term, str):
            return parameters[term]
        op, *args = term
        if op == "len":
            return len(parameters[args[0]])
        a, b = map(resolve, args)
        return a*b if op == "*" else a//b
    counts = []
    total = 1
    for extent, step in data["ranges"]:
        n, b = resolve(extent), resolve(step)
        if type(n) is not int or type(b) is not int or n < 0 or b <= 0:
            raise ValueError("need nonnegative extent and positive integer step")
        counts.append((n+b-1)//b)
        total *= counts[-1]
    return counts[0], total
