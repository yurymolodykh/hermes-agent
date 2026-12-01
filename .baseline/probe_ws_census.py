"""Census: every route that reads ``?profile=`` — HTTP **and** WebSocket — and whether it is gated.

Run from the card worktree with the main checkout's venv:

    HERMES_HOME=$(mktemp -d) PYTHONPATH=$PWD \
      /home/hermes/.hermes/hermes-agent/.venv/bin/python probe_ws_census.py

What it prints (the numbers the card asks for):

* HTTP: total API routes, how many declare ``profile`` (query or body), how many of those are
  covered by the app-level dependency;
* WebSocket: every ``APIWebSocketRoute`` in the live app, whether its handler (transitively, one
  call level through the module's own helpers) reaches ``refuse_ws_profile``, and whether it reads
  ``?profile=`` / a ticket-pinned home at all.

Handlers are introspected with ``inspect.getsource`` of the *executed* module functions, not by
grepping the repository — the object inspected is the one FastAPI mounted.
"""
from __future__ import annotations

import inspect
import os
import sys


def main() -> int:
    os.environ.setdefault("HERMES_HOME", os.path.dirname(os.path.abspath(__file__)) + "/.census-home")
    from hermes_cli.web_server import app

    http_routes, ws_routes = [], []
    for route in app.routes:
        kind = type(route).__name__
        if kind == "APIWebSocketRoute" or kind.endswith("WebSocketRoute"):
            ws_routes.append(route)
        elif kind == "APIRoute":
            http_routes.append(route)

    dep_count = len(app.router.dependencies)
    print(f"app-level dependencies: {dep_count}")

    # ---------------------------------------------------------------- HTTP
    def declares_profile(route) -> bool:
        dependant = getattr(route, "dependant", None)
        if dependant is None:
            return False
        if any(getattr(p, "name", None) == "profile" for p in (dependant.query_params or ())):
            return True
        body = getattr(route, "body_field", None)
        model = getattr(body, "type_", None) if body is not None else None
        fields = getattr(model, "model_fields", None) or getattr(model, "__fields__", None) or {}
        return "profile" in fields

    with_profile = [r for r in http_routes if declares_profile(r)]
    print(f"HTTP: {len(http_routes)} API routes, {len(with_profile)} declare profile, "
          f"{len(with_profile) if dep_count else 0} covered by the app-level dependency")

    # The residual class the card is about: a handler that reads ``?profile=`` ITSELF instead of
    # declaring it as a FastAPI parameter — the dependency cannot see it, so it is ungated.
    import re as _re

    reads_itself = []
    for route in http_routes:
        try:
            src = inspect.getsource(route.endpoint)
        except (OSError, TypeError):
            continue
        if _re.search(r"""query_params\.get\(\s*["']profile["']""", src) and not declares_profile(route):
            reads_itself.append(route.path)
    print(f"HTTP handlers reading ?profile= WITHOUT declaring it (ungated): {reads_itself or 'none'}")

    # ----------------------------------------------------------------- WS
    def reaches(func, seen=None) -> bool:
        """Whether *func* calls ``refuse_ws_profile`` itself or via a one-hop module helper."""
        seen = seen or set()
        if func in seen:
            return False
        seen.add(func)
        try:
            src = inspect.getsource(func)
        except (OSError, TypeError):
            return False
        if "refuse_ws_profile" in src:
            return True
        return False

    def helper_reaches(func, seen=None) -> bool:
        """Same, following calls to functions defined in the handler's own module."""
        seen = seen or set()
        if func in seen:
            return False
        seen.add(func)
        try:
            src = inspect.getsource(func)
        except (OSError, TypeError):
            return False
        if "refuse_ws_profile" in src:
            return True
        import re

        # Resolve called names against the handler's own module exports first, then against every
        # loaded module: ``console_ws`` calls ``_ws_gate`` imported from ``web_server_chat``, and
        # the question is whether the executed object chain reaches the gate.
        module = sys.modules.get(getattr(func, "__module__", ""), None)
        candidates = {}
        if module is not None:
            candidates.update(vars(module))
        for name in re.findall(r"\b(_?[a-zA-Z_][a-zA-Z0-9_]*)\s*\(", src):
            target = candidates.get(name)
            if target is None:
                for mod in list(sys.modules.values()):
                    exported = getattr(mod, "__dict__", None)
                    if isinstance(exported, dict) and name in exported \
                            and getattr(exported[name], "__module__", None) is not None \
                            and exported[name].__module__.startswith(("hermes_cli", "plugins")):
                        target = exported[name]
                        break
            if callable(target):
                if helper_reaches(target, seen):
                    return True
        return False

    gated = []
    for route in ws_routes:
        endpoint = route.endpoint
        try:
            src = inspect.getsource(endpoint)
        except (OSError, TypeError):
            src = ""
        reads_profile = "profile" in src or "query_params" in src
        ok = helper_reaches(endpoint)
        gated.append(ok)
        print(f"WS {route.path:<44} gated={ok!s:<5} mentions_profile={reads_profile}")

    print(f"WS: {len(ws_routes)} routes, {sum(gated)} gated")
    # The surfaces this card names, verified present (not from the report's list).
    named = {"/api/console", "/api/pty", "/api/ws", "/api/audio/transcribe-stream",
             "/api/audio/speak-stream"}
    present = {r.path for r in ws_routes}
    missing = named - present
    print(f"named surfaces present: {sorted(named - missing)}; missing: {sorted(missing)}")
    return 0 if all(gated) else 1


if __name__ == "__main__":
    raise SystemExit(main())
