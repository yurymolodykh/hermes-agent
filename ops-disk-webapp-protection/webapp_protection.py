#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""webapp_protection.py — канонический protect-контракт сборки webapp (t_d0df4dd6).

Функции воспроизводят СЕМАНТИКУ живого стража `disk_reclaim_cron.py`
(01-orchestrator, t_3bb3daef): `valid_webapp_bundle`, `gateway_webapp_dists`,
`_webapp_bundle_in_candidate`, `webapp_build_guard`. Этот модуль — единственный
источник истины для dry-run-теста защищённых путей webapp. Запускается без
доступа к профилю 01-orchestrator (карточка t_d0df4dd6 работает в изолированном
worktree hermes-agent и не может писать/исполнять live-крон).

Защищённые пути (явная protect-запись) — см. protection-rules.json. Семантика:
`.build/webapp-workspace` (node_modules веб-сборки) и валидные бандлы `dist-webapp`
НЕ предлагаются к удалению, пока НИГДЕ в месте обслуживания шлюзом нет валидной
готовой сборки (index.html + нет маркера .hermes-stale). Когда валидная сборка
есть — workspace восстанавливаема и обычный reclaim не ослабляется.

Пути, которые реально использует шлюз (findings t_3949dd88):
  HERMES_WEBAPP_DIST, <HH>/<AGENT_DIR>/apps/desktop/dist-webapp,
  <HH>/installs/*/environments/*/workspace/apps/desktop/dist-webapp.
"""
from __future__ import annotations

import os
from pathlib import Path

WEBAPP_STALE_MARKER = ".hermes-stale"
WEBAPP_DIST_NAME = "dist-webapp"
WEBAPP_WORKSPACE_NAME = "webapp-workspace"


def _hermes_home() -> Path:
    """Корень Hermes: HERMES_HOME или <HOME>/.hermes; срезает /profiles/<name>."""
    raw = os.environ.get("HERMES_HOME") or str(Path(os.path.expanduser("~")) / ".hermes")
    p = Path(raw)
    try:
        parts = p.resolve().parts
    except OSError:
        parts = p.parts
    if "profiles" in parts:
        i = len(parts) - 1 - parts[::-1].index("profiles")
        if i >= 1:
            return Path(*parts[:i])
    return p


def valid_webapp_bundle(dist):
    """Валидная готовая сборка webapp: index.html на месте, бандл не помечен .hermes-stale."""
    dist = Path(dist)
    try:
        return (dist / "index.html").is_file() and not (dist / WEBAPP_STALE_MARKER).exists()
    except OSError:
        return False


def gateway_webapp_dists(rules, hermes_home):
    """Места, откуда шлюз реально отдаёт webapp (hermes_cli.webapp.webapp_dist_dir)."""
    out = []
    env = os.environ.get("HERMES_WEBAPP_DIST")
    if env:
        out.append(Path(env).expanduser())
    out += [Path(str(x)).expanduser() for x in (rules.get("webapp_gateway_dist_dirs") or [])]
    out.append(hermes_home / "hermes-agent" / "apps" / "desktop" / WEBAPP_DIST_NAME)
    try:
        out += sorted((hermes_home / "installs").glob(
            "*/environments/*/workspace/apps/desktop/" + WEBAPP_DIST_NAME))
    except OSError:
        pass
    return out


def _under(child, parent):
    """child лежит строго внутри parent (по частям пути)."""
    try:
        cp = Path(child).resolve().parts
        pp = Path(parent).resolve().parts
    except OSError:
        cp = Path(child).parts
        pp = Path(parent).parts
    if len(cp) <= len(pp):
        return False
    return cp[:len(pp)] == pp


def gateway_has_valid_webapp(rules, hermes_home, exclude=None):
    """Есть ли валидная готовая сборка в месте обслуживания шлюзом."""
    dists = gateway_webapp_dists(rules, hermes_home)
    if exclude is None:
        return any(valid_webapp_bundle(d) for d in dists)
    ep = str(exclude)
    return any(valid_webapp_bundle(d) for d in dists
               if not (str(d) == ep or _under(str(d), ep)))


def _webapp_bundle_in_candidate(path):
    """Кандидат сам — валидный dist-webapp или содержит его в известном месте."""
    parts = Path(path).parts
    if WEBAPP_DIST_NAME in parts:
        i = len(parts) - 1 - parts[::-1].index(WEBAPP_DIST_NAME)
        bundle = Path(*parts[:i + 1])
        return bundle if valid_webapp_bundle(bundle) else None
    for rel in (WEBAPP_DIST_NAME, "apps/desktop/" + WEBAPP_DIST_NAME):
        cand = Path(path) / rel
        if cand.is_dir() and valid_webapp_bundle(cand):
            return cand
    return None


def protected_webapp_paths(rules, hermes_home):
    """Возвращает explicitly защищённые пути webapp (protect-запись из правил)."""
    return [str(x) for x in rules.get("protected_webapp_paths") or []]


def webapp_build_guard(path, rules, hermes_home):
    """Причина отказа для webapp-workspace / валидного dist-webapp, или None.

    Держим их ТОЛЬКО пока нигде в месте обслуживания шлюзом нет валидной сборки.
    Выключатель: rules['webapp_build_protection'] == False.
    """
    if not rules.get("webapp_build_protection", True):
        return None
    path = Path(path)
    is_workspace = WEBAPP_WORKSPACE_NAME in path.parts
    bundle = _webapp_bundle_in_candidate(path)
    if not is_workspace and bundle is None:
        return None
    if gateway_has_valid_webapp(rules, hermes_home, exclude=path):
        return None
    return ("webapp build protection: нет валидной готовой сборки "
            "в месте обслуживания шлюзом")


def proposed_for_deletion(candidates, live, rules, hermes_home):
    """Dry-run: какие из кандидатов предлагаются к удалению после webapp-стража.

    Возвращает (proposed, refused) — списки кандидатов. `live` — живое поддерево
    (пути, которые держим как «живой процесс»); кандидат, который ни под одной
    защитой, — предлагается. Защищённым считается кандидат, для которого
    webapp_build_guard вернул причину ИЛИ который лежит под protect-записью.
    """
    proposed, refused = [], []
    for cand in candidates:
        path = Path(cand)
        why = webapp_build_guard(path, rules, hermes_home)
        if why:
            refused.append((cand, why))
            continue
        # обычная безопасность: под адресами live — тоже держим (не предлагаем)
        if any(_under(p, cand) for p in live) or path in {Path(p) for p in live}:
            refused.append((cand, "живое поддерево"))
            continue
        proposed.append(cand)
    return proposed, refused
