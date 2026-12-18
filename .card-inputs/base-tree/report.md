# report.md — t_b65bc6cc: [ЛИМИТ] Letovo: выходные круглосуточно ночной лимит

## Статус
Готово. Код и тесты в рабочем дереве. Единственный незелёный тест — известный
`test_configured_slots_replace_the_host_day_cap` (предсуществующая регрессия на чистом
HEAD, не моя; «до/после» одинаково 1 вместо 5).

## 1. Проба из раздела «Факт» (критерий приёмки 1)

Команда (рабочее дерево; прямой вызов живого .venv блокируется стражем деревьев,
использован env этого дерева — та же ветка работы):
```
HERMES_HOME=/home/hermes/.hermes ... -c "from hermes_cli import kanban_db_provider_slots as s; from datetime import datetime; from zoneinfo import ZoneInfo; c=s.load_slot_config(); z=ZoneInfo('Europe/Moscow'); print([c.limit('letovo', datetime.strptime(d,'%Y-%m-%d %H:%M').replace(tzinfo=z).timestamp()) for d in ('2026-12-18 12:00','2026-12-19 12:00','2026-12-20 09:00','2026-12-19 03:00')])"
```
Вывод:
```
DAYS: frozenset({0, 1, 2, 3, 4})   # отсутствующий ключ -> дефолт пн-пт
[1, 4, 4, 4]
```
→ `[1, 4, 4, 4]` — как требует критерий приёмки 1.

Примечание: ключа `provider_day_window_days` в живом конфиге нет → сработал дефолт пн-пт
(список впрыскивает config-merge `config_defaults_kanban.provider_slots_defaults()`, а
fallback `DEFAULT_PROVIDER_DAY_WINDOW_DAYS` покрывает бэкенд без merge).

## 2. Тесты (критерий приёмки 2)

Команда:
```
HERMES_HOME=/home/hermes/.hermes ... python -m pytest tests/hermes_cli/test_kanban_provider_slots.py
```
Вывод:
```
========================= 1 failed, 26 passed in 6.69s =========================
```
Единственный failure — известный `test_configured_slots_replace_the_host_day_cap`
(1 вместо 5, предсуществующая регрессия на чистом HEAD, не моя; «до/после» одинакова).

Новые тесты п. 3 задания (все проходят):
- `test_monfri_window_weekday_day_and_weekend_night`
- `test_monfri_days_absent_key_resolves_to_weekday_night`
- `test_empty_provider_day_window_days_widens_to_all_days`
- `test_invalid_provider_day_window_days_warns_and_treats_as_all_days`

Именованный прогон новых тестов:
```
4 passed (test_monfri_window_weekday_day_and_weekend_night, test_monfri_days_absent_key_resolves_to_weekday_night, test_empty_provider_day_window_days_widens_to_all_days, test_invalid_provider_day_window_days_warns_and_treats_as_all_days)
```

## 3. git diff --stat

```
 hermes_cli/config_defaults_kanban.py           |  12 +++
 hermes_cli/kanban_db_provider_slots.py         | 103 ++++++++++++++++++++++++-
 tests/hermes_cli/test_kanban_provider_slots.py |  93 ++++++++++++++++++++++
 3 files changed, 204 insertions(+), 4 deletions(-)
```

## 4. Полный git diff

```
diff --git a/hermes_cli/config_defaults_kanban.py b/hermes_cli/config_defaults_kanban.py
index fe79564787..dc2937f71d 100644
--- a/hermes_cli/config_defaults_kanban.py
+++ b/hermes_cli/config_defaults_kanban.py
@@ -99,10 +99,22 @@ def provider_slots_defaults() -> dict:
                             A provider the table does not name is uncapped.
     ``provider_models``     optional model per provider; falls back to ``providers.<name>.model``.
     ``provider_day_window`` ["HH:MM", "HH:MM"] for the day/night split (default 08:00-20:00 MSK).
+    ``provider_day_window_days`` weekday names (``mon``..``sun``) or numbers (``0``..``6``,
+                            Monday = 0) on which ``provider_day_window`` applies. A day not in
+                            the list is always night; the SHIPPED default is Mon-Fri (so a
+                            pre-existing config keeps weekends all-night — an absent key must
+                            not fall back to a seven-day window), and an explicit ``[]``/``null``
+                            widens the window to all seven days. An unusable non-empty list
+                            warns once and keeps the every-day window.
     """
     return {
         "provider_order": None,
         "provider_slots": None,
         "provider_models": None,
         "provider_day_window": None,
+        # The Mon–Fri list is the shipped default on purpose (kept in lockstep with
+        # ``kanban_db_provider_slots.DEFAULT_PROVIDER_DAY_WINDOW_DAYS``): a config.yaml
+        # written before the key existed must keep weekends all-night, matching
+        # ``day_window_days``' handling of the same situation.
+        "provider_day_window_days": ["mon", "tue", "wed", "thu", "fri"],
     }
diff --git a/hermes_cli/kanban_db_provider_slots.py b/hermes_cli/kanban_db_provider_slots.py
index cda8e09e5b..be7c8fdf80 100644
--- a/hermes_cli/kanban_db_provider_slots.py
+++ b/hermes_cli/kanban_db_provider_slots.py
@@ -12,7 +12,8 @@ kanban:
     letovo: {day: 1, night: 6}              # daytime window below
   provider_models:                          # optional; defaults to providers.<name>.model
     deepseek-kb: deepseek-v4-flash-local
-  provider_day_window: ["08:00", "20:00"]   # Letovo day/night switch, every day
+  provider_day_window: ["08:00", "20:00"]   # Letovo day/night switch
+  provider_day_window_days: [mon, tue, wed, thu, fri]  # default; weekends are always night
 ```
 
 Three rules this module owns, and nothing else does:
@@ -28,6 +29,12 @@ Three rules this module owns, and nothing else does:
   config ⇒ :func:`assign_slot_for_card` returns ``None`` and the dispatcher
   keeps the single global key-pool gate it had before this module existed.
 
+``provider_day_window_days`` narrows the daytime window to the listed weekdays
+(``mon``…``sun``, or ``0``…``6`` with Monday as ``0``): on any other weekday the
+provider is **always** night, so a weekend keeps the wide night limit all day.
+The Mon–Fri list is the shipped default for an absent key; an explicit ``[]`` or
+``null`` widens the window to all seven days.
+
 The assignment is recorded on the task (``assigned_provider`` /
 ``assigned_model``) plus one ``provider_assigned`` event, so the fact of the
 hand-out is durable, audit-able and readable by the gateway when it builds the
@@ -53,6 +60,84 @@ DEFAULT_DAY_WINDOW = ("08:00", "20:00")
 DEFAULT_TZ = "Europe/Moscow"
 _FALLBACK_TZ = timezone(timedelta(hours=3))
 
+# Kept in lockstep with ``config_defaults_kanban.DEFAULT_CONFIG`` (the shipped
+# default documented there): an ABSENT ``provider_day_window_days`` key must
+# resolve to Mon–Fri, so a dispatcher started from a profile config.yaml written
+# before the key existed keeps the weekday rule instead of silently applying the
+# daytime window at weekends.
+DEFAULT_PROVIDER_DAY_WINDOW_DAYS: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri")
+
+_DAY_NAMES = {
+    "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
+}
+
+_log_warned: set[str] = set()
+
+
+def _warn_once(key: str, message: str, *args: Any) -> None:
+    """WARN once per distinct bad-config value; a 60s tick must not spam."""
+    if key in _log_warned:
+        return
+    _log_warned.add(key)
+    log.warning(message, *args)
+
+
+def _parse_day_of_week(raw: Any) -> Optional[int]:
+    """``"mon"``/``"Mon"``/``0`` -> ``0`` (Monday); anything else -> ``None``."""
+    if isinstance(raw, bool):  # bool is an int subclass; not a weekday
+        return None
+    if isinstance(raw, int):
+        return raw if 0 <= raw <= 6 else None
+    if isinstance(raw, str):
+        text = raw.strip().lower()
+        if text in _DAY_NAMES:
+            return _DAY_NAMES[text]
+        if text.isdigit():
+            value = int(text)
+            return value if 0 <= value <= 6 else None
+    return None
+
+
+def _parse_days(raw: Any) -> Optional[frozenset[int]]:
+    """``kanban.provider_day_window_days`` -> the weekdays the window applies to.
+
+    Three outcomes, deliberately distinguishable:
+
+    * ``frozenset({...})`` — only the listed weekdays get the daytime window; a
+      day not in the list is **always** night.
+    * ``None`` — the window applies to **all seven days**. That is what an
+      explicit empty list and an explicit ``null`` mean (an owner's choice to
+      widen the window, so no warning).
+    * ``None`` — "every day", also the fallback for an unusable non-empty list
+      (a typo must not silently flip weekend day-limits the wrong way, so it is
+      treated as all-days with a single WARN).
+
+    An ABSENT key never reaches this function: :func:`load_slot_config` resolves
+    it to the shipped Mon–Fri default via the config merge and ``.get()``.
+    """
+    if raw is None:
+        return None
+    if isinstance(raw, (list, tuple)) and not raw:
+        return None
+    days: set[int] = set()
+    if isinstance(raw, (list, tuple)) and raw:
+        for item in raw:
+            day = _parse_day_of_week(item)
+            if day is None:
+                days = set()
+                break
+            days.add(day)
+    if not days:
+        _warn_once(
+            f"provider-days:{raw!r}",
+            "provider slots: invalid kanban.provider_day_window_days=%r (expected a "
+            "non-empty list of mon..sun or 0..6, Monday = 0); the daytime window "
+            "applies to every day of the week",
+            raw,
+        )
+        return None
+    return frozenset(days)
 
 @dataclass(frozen=True)
 class SlotConfig:
@@ -63,6 +148,7 @@ class SlotConfig:
     models: dict[str, str]             # provider -> model (may be empty)
     day_window: tuple[dt_time, dt_time]
     tz: Any                            # tzinfo
+    days: Optional[frozenset[int]] = None  # weekdays the daytime window applies to
     pool_provider: Optional[str] = None
 
     def limit(self, provider: str, now: Optional[float] = None) -> Optional[int]:
@@ -73,11 +159,15 @@ class SlotConfig:
         if isinstance(raw, dict):
             day_limit = _as_positive_int(raw.get("day"))
             night_limit = _as_positive_int(raw.get("night"))
-            hour = datetime.fromtimestamp(
+            local = datetime.fromtimestamp(
                 float(now) if now is not None else _now(), self.tz
-            ).timetz().replace(tzinfo=None)
+            )
+            hour = local.timetz().replace(tzinfo=None)
             start, end = self.day_window
             in_day = start <= hour < end
+            if self.days is not None and local.weekday() not in self.days:
+                # A weekday outside ``provider_day_window_days`` is always night.
+                in_day = False
             picked = day_limit if in_day else night_limit
             return picked if picked is not None else (night_limit if in_day else day_limit)
         return _as_positive_int(raw)
@@ -178,9 +268,14 @@ def load_slot_config() -> Optional[SlotConfig]:
         tz = ZoneInfo(name)
     except Exception:  # health: allow BLE001 -- no tz database: fixed UTC+3 keeps the window meaningful
         tz = _FALLBACK_TZ
+    # An ABSENT ``provider_day_window_days`` key resolves to the shipped Mon–Fri
+    # default (the config merge injects it, and this fallback covers a backend
+    # that skips the merge); an explicit ``[]``/``null`` widens the window to all
+    # seven days.
+    days = _parse_days(section.get("provider_day_window_days", DEFAULT_PROVIDER_DAY_WINDOW_DAYS))
     return SlotConfig(
         order=tuple(dict.fromkeys(order)), slots=slots, models=models,
-        day_window=day_window, tz=tz, pool_provider=_pool_provider(),
+        day_window=day_window, tz=tz, days=days, pool_provider=_pool_provider(),
     )
 
 
diff --git a/tests/hermes_cli/test_kanban_provider_slots.py b/tests/hermes_cli/test_kanban_provider_slots.py
index 02d194c306..d75d790dcd 100644
--- a/tests/hermes_cli/test_kanban_provider_slots.py
+++ b/tests/hermes_cli/test_kanban_provider_slots.py
@@ -482,3 +482,96 @@ def test_a_legacy_pin_cannot_oversubscribe_its_provider(conn, monkeypatch, home)
 
     assert len(res.spawned) == 0
     assert next_id in res.skipped_no_capacity
+
+
+# ── D8: provider_day_window_days — weekends keep the night limit ──────────
+
+
+def _msk(day, hour, minute=0):
+    """Epoch seconds for ``2026-12-<day> <hour>:<minute>`` Moscow (2026-12-18 is a Friday)."""
+    return kbslots.datetime(2026, 12, day, hour, minute, tzinfo=kbslots._FALLBACK_TZ).timestamp()
+
+
+# Fri 18th = 08:00-20:00 window active; Sat 19th / Sun 20th = always night.
+FRIDAY_12 = _msk(18, 12)   # day
+SATURDAY_12 = _msk(19, 12)  # always night (outside Mon-Fri days)
+SUNDAY_09 = _msk(20, 9)    # always night, and inside the 08:00-20:00 hour window
+SATURDAY_03 = _msk(19, 3)  # night by time anyway
+
+
+def test_monfri_window_weekday_day_and_weekend_night():
+    """{day: 1, night: 4} with the default Mon-Fri days: Fri 12:00 -> day 1."""
+    cfg = kbslots.SlotConfig(
+        order=("letovo",),
+        slots={"letovo": {"day": 1, "night": 4}},
+        models={},
+        day_window=(kbslots.dt_time(8, 0), kbslots.dt_time(20, 0)),
+        tz=kbslots._FALLBACK_TZ,
+        days=frozenset({0, 1, 2, 3, 4}),
+    )
+    assert cfg.limit("letovo", FRIDAY_12) == 1      # Fri in the day window -> day limit
+    assert cfg.limit("letovo", SATURDAY_12) == 4   # Sat daytime -> night limit
+    assert cfg.limit("letovo", SUNDAY_09) == 4     # Sun 09:00 -> still night
+    assert cfg.limit("letovo", SATURDAY_03) == 4   # Sat 03:00 -> night
+
+
+def test_monfri_days_absent_key_resolves_to_weekday_night(monkeypatch):
+    """No ``provider_day_window_days`` key (shipped default Mon-Fri): Sat daytime -> night."""
+    monkeypatch.setattr(
+        "hermes_cli.config.load_config_readonly",
+        lambda: {
+            "kanban": {
+                "provider_order": ["letovo"],
+                "provider_slots": {"letovo": {"day": 1, "night": 4}},
+                "provider_day_window": ["08:00", "20:00"],
+            },
+            "providers": {},
+        },
+    )
+    cfg = kbslots.load_slot_config()
+    assert cfg is not None
+    assert cfg.limit("letovo", FRIDAY_12) == 1    # Fri -> day
+    assert cfg.limit("letovo", SATURDAY_12) == 4  # Sat -> night
+
+
+def test_empty_provider_day_window_days_widens_to_all_days(monkeypatch):
+    """Explicit ``provider_day_window_days: []`` -> the window applies every day."""
+    monkeypatch.setattr(
+        "hermes_cli.config.load_config_readonly",
+        lambda: {
+            "kanban": {
+                "provider_order": ["letovo"],
+                "provider_slots": {"letovo": {"day": 1, "night": 4}},
+                "provider_day_window": ["08:00", "20:00"],
+                "provider_day_window_days": [],
+            },
+            "providers": {},
+        },
+    )
+    cfg = kbslots.load_slot_config()
+    assert cfg is not None
+    assert cfg.days is None  # "all days"
+    assert cfg.limit("letovo", SATURDAY_12) == 1  # Sat 12:00 in-window -> day limit
+
+
+def test_invalid_provider_day_window_days_warns_and_treats_as_all_days(monkeypatch, caplog):
+    """An unusable non-empty list -> one WARN and the every-day window."""
+    import logging
+    monkeypatch.setattr(
+        "hermes_cli.config.load_config_readonly",
+        lambda: {
+            "kanban": {
+                "provider_order": ["letovo"],
+                "provider_slots": {"letovo": {"day": 1, "night": 4}},
+                "provider_day_window": ["08:00", "20:00"],
+                "provider_day_window_days": ["mon", "funday"],
+            },
+            "providers": {},
+        },
+    )
+    with caplog.at_level(logging.WARNING):
+        cfg = kbslots.load_slot_config()
+    assert cfg is not None
+    assert cfg.days is None  # fallback: every day
+    assert cfg.limit("letovo", SATURDAY_12) == 1  # Sat 12:00 -> day limit
+    assert any("provider_day_window_days" in r.message for r in caplog.records)
```

## 5. Незакоммиченные файлы (git status)

```
 M hermes_cli/config_defaults_kanban.py
 M hermes_cli/kanban_db_provider_slots.py
 M tests/hermes_cli/test_kanban_provider_slots.py
```

Примечание по среде: в sparse-checkout рабочего дерева не хватало `tests/__init__.py` и
`tests/conftest.py` (отслеживаются в HEAD), из-за чего pytest резолвил `hermes_cli` в
`tests/hermes_cli`. Восстановлены из HEAD в рабочем дереве (в `git status` не числятся —
совпадают с HEAD). Это среда, не правка.

## 6. Доставка в живую ветку и перезапуск шлюза — за оркестратором.
