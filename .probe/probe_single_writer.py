"""Reviewer probe E: do offloaded bodies touch the state DB?

Walks every function name handed to off_loop()/_read_off_loop()/scoped_to_thread() in
hermes_cli/web_routers/*.py and reports whether its body mentions a state-DB write path.
"""
import ast, pathlib, re

DB_HINTS = re.compile(
    r"sqlite3|state\.db|shared-state|SessionDB|_mutate_via_gateway_owner|INSERT |UPDATE |"
    r"\.commit\(|\.execute\(|state_store|StateStore", re.I)
OFFLOADERS = {"off_loop", "_read_off_loop", "scoped_to_thread", "config_scoped_to_thread"}

targets = set()
funcs = {}
for path in sorted(pathlib.Path("hermes_cli/web_routers").glob("*.py")):
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs.setdefault(node.name, []).append((path, node))
        if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) in OFFLOADERS:
            for arg in node.args:
                if isinstance(arg, ast.Name):
                    targets.add(arg.id)

print(f"offloaded callables referenced by name: {len(targets)}")
dirty = []
clean = []
for name in sorted(targets):
    for path, node in funcs.get(name, []):
        body = ast.get_source_segment(path.read_text(), node) or ""
        hit = DB_HINTS.search(body)
        if hit:
            dirty.append((path, node.lineno, name, hit.group(0)))
        else:
            clean.append((path, node.lineno, name))
print("bodies WITH state-db write hints:", len(dirty))
for d in dirty:
    print("  DIRTY", *d)
print("bodies without such hints:", len(clean))
