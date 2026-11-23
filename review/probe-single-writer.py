"""Independent single-writer probe for t_04ebb77d: AST closure over offloaded callables."""
import ast, pathlib, re, sys

base = pathlib.Path("/home/hermes/.hermes/hermes-agent")
files = {
    "files": "hermes_cli/web_routers/files.py",
    "ops": "hermes_cli/web_routers/ops.py",
    "local_models": "hermes_cli/web_routers/local_models.py",
    "profiles": "hermes_cli/web_routers/profiles.py",
    "status": "hermes_cli/web_routers/status.py",
    "dashboard_ui": "hermes_cli/web_routers/dashboard_ui.py",
    "chat_ws": "hermes_cli/web_routers/chat_ws.py",
}
DB = re.compile(
    r"(state\.db|shared-state|shared_state|session_db|get_state_db|SessionDB|sqlite3"
    r"|\.execute\(|\.executemany\(|\.commit\(|\bINSERT\b|\bUPDATE\b|\bDELETE\b)", re.I)


def collect(rel):
    src = (base / rel).read_text()
    tree = ast.parse(src)
    lines = src.splitlines()
    return {n.name: "\n".join(lines[n.lineno - 1:n.end_lineno]) for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


allf = {m: collect(r) for m, r in files.items()}
sites = 0
closure = {}
for m, rel in files.items():
    src = (base / rel).read_text()
    tree = ast.parse(src)
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            fn = getattr(n.func, "id", None) or getattr(n.func, "attr", None)
            if fn in ("off_loop", "_read_off_loop") and n.args:
                sites += 1
                a = n.args[0]
                name = getattr(a, "id", None) if isinstance(a, ast.Name) else None
                if name in allf[m]:
                    closure[(m, name)] = allf[m][name]
seen = set(closure)
q = list(closure)
while q:
    m, name = q.pop()
    for sub in ast.walk(ast.parse(closure[(m, name)] or "pass")):
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name):
            c = sub.func.id
            if c in allf[m] and (m, c) not in seen:
                seen.add((m, c))
                closure[(m, c)] = allf[m][c]
                q.append((m, c))
hits = {}
for k, body in closure.items():
    h = sorted({x.group(0) for x in DB.finditer(body)})
    if h:
        hits[k] = h
print(f"off_loop call sites: {sites}")
print(f"callables in closure: {len(closure)}")
print(f"DB-write regex hits: {len(hits)} -> {hits}")
sys.exit(1 if hits else 0)
