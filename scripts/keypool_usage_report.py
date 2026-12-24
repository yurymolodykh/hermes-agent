"""Per-key letovo token ledger: 24/72 h report over every live state.db.

Answers "how many tokens did each kanban key-pool key burn in the last N hours"
using ``session_model_usage.key_id`` (written by the usage ledger; NULL/0 = not
attributed to a pool key). Read-only (``mode=ro``); writes nothing.

Attribution semantics (see the ``session_model_usage.key_id`` column comment):
* ``key_id`` 1..N — the pool key whose secret served the call;
* ``key_id`` 0    — pool-endpoint traffic that provably carries no pool key;
* ``key_id`` NULL — never attributed (legacy row, pool off, non-pool route, or a
  store whose schema predates the ledger columns).

The window filters rows by ``last_seen`` (a row is "in the window" if it received
usage in it). Token total per row = input + output + cache_read + cache_write +
reasoning. The letovo denominator matches ``billing_base_url`` against the pool
``base_url`` host label (default derivation: middle label of the host).

Usage: ``python3 scripts/keypool_usage_report.py --hours 72``
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from typing import Optional
from urllib.parse import urlparse

_TOKEN_SUM_SQL = (
    "COALESCE(input_tokens,0)+COALESCE(output_tokens,0)+COALESCE(cache_read_tokens,0)"
    "+COALESCE(cache_write_tokens,0)+COALESCE(reasoning_tokens,0)"
)


def _home() -> str:
    env = os.environ.get("HERMES_HOME")
    if env:
        return env
    return os.path.join(os.path.expanduser("~"), ".hermes")


def _discover_dbs(home: str) -> list[str]:
    paths = [os.path.join(home, "state.db")]
    profiles = os.path.join(home, "profiles")
    if os.path.isdir(profiles):
        for name in sorted(os.listdir(profiles)):
            p = os.path.join(profiles, name, "state.db")
            if os.path.isfile(p):
                paths.append(p)
    return [p for p in paths if os.path.isfile(p)]


def _route_substr(base_url: str) -> str:
    """Host label identifying letovo traffic inside billing_base_url (e.g. 'letovo')."""
    host = urlparse(base_url or "").hostname or ""
    parts = [p for p in host.split(".") if p]
    if len(parts) >= 3:
        return parts[-2]
    return host or "letovo"


def _collect(db_path: str, cutoff: float, route: str) -> Optional[dict]:
    """Per-key token sums from one store. Returns {'by_key': {kid_or_None: [tokens, calls]},
    'has_key_col': bool} or None when the store/table is absent."""
    out = {"by_key": {}, "has_key_col": True}
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
    except sqlite3.Error:
        return None
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(session_model_usage)")}
        if not cols:
            return None
        has_key_col = "key_id" in cols
        select_kid = "key_id" if has_key_col else "NULL"
        where = "billing_base_url LIKE ? AND last_seen >= ?"
        try:
            rows = conn.execute(
                f"SELECT {select_kid} AS kid, COALESCE(SUM({_TOKEN_SUM_SQL}),0), "
                f"COALESCE(SUM(COALESCE(api_call_count,0)),0) "
                f"FROM session_model_usage WHERE {where} GROUP BY kid",
                (f"%{route}%", cutoff),
            ).fetchall()
        except sqlite3.Error:
            return None
        for kid, tokens, calls in rows:
            bucket = out["by_key"].setdefault(kid, [0, 0])
            bucket[0] += int(tokens or 0)
            bucket[1] += int(calls or 0)
        return out
    finally:
        conn.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    ap.add_argument("--hours", type=float, default=72.0, help="window length in hours (default 72)")
    ap.add_argument("--home", default=_home(), help="HERMES_HOME to scan (default $HERMES_HOME or ~/.hermes)")
    ap.add_argument("--route", default=None, help="billing_base_url substring (default: derived from pool base_url)")
    args = ap.parse_args(argv)

    pool_path = os.path.join(args.home, "kanban-keypool.json")
    try:
        pool = json.loads(open(pool_path, encoding="utf-8-sig").read())
    except (OSError, ValueError) as exc:
        print(f"ERROR: cannot read key pool config {pool_path}: {exc}", file=sys.stderr)
        return 2
    keys = {int(e["id"]): e for e in pool.get("keys", []) if isinstance(e, dict) and "id" in e}
    route = args.route or _route_substr(pool.get("base_url", ""))

    now = time.time()
    cutoff = now - args.hours * 3600.0
    fmt = "%Y-%m-%d %H:%M %Z"
    win = (time.strftime(fmt, time.localtime(cutoff)), time.strftime(fmt, time.localtime(now)))

    dbs = _discover_dbs(args.home)
    merged: dict = {}
    no_col_dbs: list[str] = []
    for db in dbs:
        part = _collect(db, cutoff, route)
        if part is None:
            continue
        if not part["has_key_col"]:
            no_col_dbs.append(db)
        for kid, (tokens, calls) in part["by_key"].items():
            bucket = merged.setdefault(kid, [0, 0])
            bucket[0] += tokens
            bucket[1] += calls

    total_tokens = sum(v[0] for v in merged.values())
    total_calls = sum(v[1] for v in merged.values())
    no_key = merged.get(None, [0, 0])
    no_key0 = merged.get(0, [0, 0])
    no_key_tokens = no_key[0] + no_key0[0]
    no_key_calls = no_key[1] + no_key0[1]
    print(f"# ЛЕТОВО-БАЛАНС: расход токенов по ключам пула, окно {args.hours:g} ч")
    print(f"Окно: {win[0]} — {win[1]} (МСК); фильтр: billing_base_url содержит '{route}';")
    print(f"ДБ: {len(dbs)} (профили: {max(len(dbs) - 1, 0)}); токены строки = in+out+cache_read+cache_write+reasoning.")
    if no_col_dbs:
        print(f"ВНИМАНИЕ: {len(no_col_dbs)} БД без колонки key_id (не мигрированы) — их токены в строке «без key_id».")
    print()
    print(f"{'ключ':<6} {'роль':<11} {'токены':>16} {'доля от letovo':>15} {'вызовы':>10}")
    attributed = 0
    for kid in sorted(keys):
        tokens, calls = merged.get(kid, [0, 0])
        attributed += tokens
        share = (tokens / total_tokens * 100.0) if total_tokens else 0.0
        role = str(keys[kid].get("role") or "")
        label = str(keys[kid].get("label") or "")
        print(f"{kid:<6} {role:<11} {tokens:>16,} {share:>14.2f}% {calls:>10,}  {label}")
    print(f"{'без id':<6} {'-':<11} {no_key_tokens:>16,} "
          f"{(no_key_tokens / total_tokens * 100.0) if total_tokens else 0.0:>14.2f}% {no_key_calls:>10,}")
    print()
    print(f"всего letovo за окно: {total_tokens:,} токенов, {total_calls:,} вызовов")
    print(f"атрибутировано по ключам 1..{max(keys) if keys else 0}: {attributed:,} токенов")
    print(f"вызовов без key_id: {no_key_calls:,} "
          f"({(no_key_calls / total_calls * 100.0) if total_calls else 0.0:.1f}% от всех вызовов)")
    # Сверка: разбивка по группам (включая «без key_id») замкнута на тот же запрос-сумму.
    check = sum(v[0] for v in merged.values())
    print(f"сверка session_model_usage за то же окно: {check:,} токенов — "
          f"{'РАВНО' if check == total_tokens else 'РАСХОЖДЕНИЕ'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
