"""Before/after the empty-profile-config fix: what the managed worker reports.

Run from the card worktree with the repo interpreter and a throwaway HERMES_HOME:

    HERMES_HOME=$(mktemp -d) python3 probe_empty_profile_config.py

The "before" line comes from calling ``route_runtime`` directly — that is EXACTLY what the base
commit's ``worker_route`` did (it had no wrapper: ``git show fe162873dffe:gateway/session_worker_construct.py``
contains no ``_config_emptied_error``). The "after" line is the current ``worker_route``.
"""

import json
import os
import sys
import tempfile
import textwrap
from pathlib import Path

home = Path(tempfile.mkdtemp(prefix="probe-empty-config-"))
(home / "config.yaml").write_text("{}\n", encoding="utf-8")
backups = home / "backups" / "config"
backups.mkdir(parents=True)
(backups / "config.yaml.good.20261201-204200").write_text(
    textwrap.dedent("""
    model:
      default: deepseek-v4-flash
      provider: letovo
    providers:
      letovo:
        base_url: https://llm.example.invalid/openai
        key_env: LETOVO_LLM_API_KEY
"""),
    encoding="utf-8",
)
os.environ["HERMES_HOME"] = str(home)
profile_config = home / "config.yaml"

from gateway.session_policy import build_policy
from gateway.session_worker_construct import route_runtime, worker_route
from hermes_cli.auth import AuthError

frozen_config = {
    "model": {"provider": "custom:letovo", "default": "deepseek-v4-flash"},
    "providers": {},
    "custom_providers": [],
}
policy = build_policy(
    {
        "source": "cli",
        "cwd": "/tmp",
        "model": "deepseek-v4-flash",
        "provider": "custom:letovo",
    },
    frozen_config,
    private_secrets={},
)
construct = {
    "api_key": None,
    "fallback_model": None,
    "ephemeral_system_prompt": None,
    "prefill_messages": None,
}

print("profile config:", profile_config, profile_config.stat().st_size, "bytes")
frozen, model = policy.effective()
print(
    "frozen provider:",
    (frozen.get("model") or {}).get("provider"),
    "| providers keys:",
    sorted((frozen.get("providers") or {}).keys()),
)

# BEFORE: base worker_route had no wrapper, so this exception text reached the worker logs.
try:
    route_runtime(policy, frozen, model, None)
except AuthError as exc:
    print("BEFORE (route_runtime, base worker_route passed this through):")
    print("  code   =", exc.code)
    print("  text   =", str(exc))

# AFTER: current worker_route names the emptied file and the usable backup.
try:
    worker_route(policy, construct)
except AuthError as exc:
    print("AFTER  (worker_route):")
    print("  code   =", exc.code)
    print("  text   =", str(exc))
    from hermes_cli.turn_exit import credential_failure_flags, turn_exit_code

    flags = credential_failure_flags(exc)
    code = turn_exit_code(None, kanban_worker=True, **flags)
    print("  flags  =", flags)
    print(
        "  worker exit code =",
        code,
        "(KANBAN_TERMINAL_PROVIDER_EXIT_CODE => dispatcher parks after ONE attempt)",
    )
else:
    print("AFTER: no error raised (unexpected)")
    sys.exit(1)

# The same ladder, both spellings, plus the raw bottom rung the incident quoted.
from hermes_cli.auth import is_runtime_provider_routable, resolve_provider
from hermes_cli.runtime_provider import resolve_runtime_provider

for name in ("custom:letovo", "letovo"):
    print(
        f"-- {name}: is_runtime_provider_routable = {is_runtime_provider_routable(name)}"
    )
    try:
        resolve_provider(name)
        print("   resolve_provider      -> ok (no raise)")
    except AuthError as exc:
        print(f"   resolve_provider      -> AuthError({exc.code}): {exc}")
    try:
        rt = resolve_runtime_provider(requested=name)
        print(
            "   resolve_runtime_provider ->",
            rt.get("provider"),
            rt.get("source"),
            "base_url set:",
            bool(rt.get("base_url")),
            "api_key set:",
            bool(rt.get("api_key")),
        )
    except AuthError as exc:
        print(f"   resolve_runtime_provider -> AuthError({exc.code}): {exc}")
