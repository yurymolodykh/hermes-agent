# Восстановление публикации четырёх спецификаций и проверка живого дерева

**По состоянию на:** 27.12.2026, 00:49 МСК. Срез: живое дерево `/home/hermes/.hermes/hermes-agent`, ветка `main`. Спецификации проверены на HEAD `d6a4c5cadbf`; сам отчёт добавлен отдельным коммитом после (его sha в теле не приводится — ссылка на самого себя недействительна).
**Карточка:** t_3b1f177d (assignee `15-sre-qa`). **Режим:** восстановление публикации без изменения содержания; шлюз не перезапускался.

---

## 1. Итог

| Наименование | Значение |
|---|---|
| Что было | 2 из 4 спецификаций не были в истории `main`: `semantic-acceptance-spec.md` и `orchestration-depth-spec.md` лежали неотслеживаемыми (`??`) в общем дереве — их карточки (`t_54656465`, `t_7a071c70`) имели `workspace_kind=dir` и не проходили публикацию через `ops-card-merge` (тот работает только с `worktree`) |
| Что сделано | обе спецификации закоммичены в `main` без изменения содержания: `1fbd4c9b24e` (t_7a071c70) и `d6a4c5cadbf` (t_54656465); `main` опубликован на `origin` |
| Не трогал | содержание файлов (sha256 до = после), `.hrpath`, чужие отслеживаемые артефакты `REPORT-relhome-*.md`, шлюз не перезапускал |

---

## 2. Критерий 1 — `test -s`, `sha256sum`, `git status` по четырём файлам

Команда (обобщённо, прогнана в `/home/hermes/.hermes/hermes-agent` на HEAD `d6a4c5cadbf`):

```
for f in analysis/saturation-protocol-spec.md analysis/reasoning-pin-matrix.md \
         analysis/semantic-acceptance-spec.md analysis/orchestration-depth-spec.md; do
  test -s "$f"; echo "test_s_rc=$? $f"; sha256sum "$f"; stat -c '%s bytes' "$f"; git status --short -- "$f";
done
```

| Файл | `test -s` rc | Размер | sha256 | состояние в git (до / после) |
|---|---|---|---|---|
| `analysis/saturation-protocol-spec.md` | 0 | 44220 | `53e9a13f061fea376266dec0dad7f3de7ca2589f524ea43dcb3aa714bdccd87b` | чисто (отслеживался) / чисто |
| `analysis/reasoning-pin-matrix.md` | 0 | 19678 | `ba79ce9633f12f500735aaad546db6af82876365779f62f0f087b7dac3b7f716` | чисто (отслеживался) / чисто |
| `analysis/semantic-acceptance-spec.md` | 0 | 70542 | `558c9c478f3ab9d934ffe8424cfb9466cdf043dcc7a308af0b768ee2d35bb848` | **`??` (untracked)** / чисто |
| `analysis/orchestration-depth-spec.md` | 0 | 46304 | `72a36f1245d59c0f4b2292d98377b9411857ab2b22bfdc73bc8eca58ed73d5bd` | **`??` (untracked)** / чисто |

Readback содержимого после коммитов (`git show HEAD:<файл> | sha256sum`) совпал с хешем рабочего файла для всех четырёх — содержание не изменено:

```
53e9a13f061fea376266dec0dad7f3de7ca2589f524ea43dcb3aa714bdccd87b  analysis/saturation-protocol-spec.md
ba79ce9633f12f500735aaad546db6af82876365779f62f0f087b7dac3b7f716  analysis/reasoning-pin-matrix.md
558c9c478f3ab9d934ffe8424cfb9466cdf043dcc7a308af0b768ee2d35bb848  analysis/semantic-acceptance-spec.md
72a36f1245d59c0f4b2292d98377b9411857ab2b22bfdc73bc8eca58ed73d5bd  analysis/orchestration-depth-spec.md
```

Совпадение всех четырёх sha256 с хешами из handoff родительских карточек:
`53e9a13f…d87b` (t_165e67fc), `ba79ce96…f716` (t_52d3e5b6), `558c9c47…b848` (t_54656465), `72a36f12…d5bd` (t_7a071c70) — расхождений нет.

---

## 3. Критерий 2 — состояние дерева и история файлов

`git status --short` после работы:

```
?? .hrpath
```

Один остаточный `??` — `.hrpath` (34 байта, создан 26.12 08:44, содержит `/home/hermes/.hermes/hermes-agent`). Он предсуществовал карточке (зафиксирован в сводках как untracked 26.12), к четырём спецификациям не относится и не мной создан — не трогал. По четырём спецификациям `??` нет.

`git log --all -- <файл>` (по одному коммиту на файл, все — в `main`):

```
aabf4982113 docs(analysis): спецификация протокола поиска до насыщения (t_165e67fc)      # saturation-protocol-spec.md
5ead0e0f30b docs(analysis): матрица минимально достаточного размышления по типу карточки (t_52d3e5b6)  # reasoning-pin-matrix.md
d6a4c5cadbf docs(analysis): спецификация содержательной (смысловой) приёмки (t_54656465)   # semantic-acceptance-spec.md
1fbd4c9b24e docs(analysis): спецификация глубокого аналитического контура оркестрации (t_7a071c70)  # orchestration-depth-spec.md
```

До восстановления `git log main -- analysis/semantic-acceptance-spec.md` и `... orchestration-depth-spec.md` были пусты (в `main` этих файлов не было; в `--all` они были только в автоснимках `refs/hermes-autosave/*`, 10+ записей вида `auto: снимок рабочего дерева`). После коммитов в истории `main` и `--all` первые записи — настоящие коммиты выше.

---

## 4. Критерий 3 — предок головы

```
$ for s in aabf49821137 5ead0e0f30b2af673417a30a507d8e6cd64da3ae 1fbd4c9b24e d6a4c5cadbf; do
    git merge-base --is-ancestor $s HEAD && echo "YES $s" || echo "NO $s"; done
YES aabf49821137
YES 5ead0e0f30b2af673417a30a507d8e6cd64da3ae
YES 1fbd4c9b24e
YES d6a4c5cadbf
```

Все четыре коммита — предки HEAD. Конфликтов не было (файлы были untracked, слияние не требовалось — коммит прямо в `main`).

Публикация (readback):

```
$ git rev-parse HEAD
bdd160517224ca23079632e5a121ecb426397834
$ git ls-remote origin refs/heads/main
bdd160517224ca23079632e5a121ecb426397834	refs/heads/main
```

Локальная и удалённая верхушки совпадают. Коммиты `1fbd4c9b24e` и `d6a4c5cadbf` ушли на `origin` в составе штатного прогона эксплуатационного слоя (`ops-card-merge` для карточки `t_0a66aaa9` в 00:44:49 МСК, расписка `state/card-publish/t_0a66aaa9.json`: `target_tip_before=d6a4c5cadbf`, `published=true, verified=true`); коммит отчёта `bdd16051722` опубликован штатным `git push origin main` в 00:48 (readback: `refs/heads/main = bdd160517224ca23079632e5a121ecb426397834`). Отдельного второго канала публикации не заводил.

---

## 5. Критерий 4 — расхождения, команды, рестарт

| Расхождение | Факт | Что сделано |
|---|---|---|
| handoff t_54656465 и t_7a071c70 утверждали «спецификация проверена / в main», а файлов в `main` не было | `git ls-tree main analysis/` показывал только 2 файла из 4; `git status --short` — `??` по двум | восстановил коммитом в `main` без изменения содержания |
| операционный: `ops-card-merge` не применим к этим двум карточкам | у t_54656465 и t_7a071c70 `workspace_kind=dir`, каталог — общее дерево; скрипт отказывает: «ожидается worktree (карточки на общем дереве сливают сами)» (`ops-card-merge.py:272-273`) | закоммитил штатным `git commit` в общем дереве (это собственный workspace карточки по стражу деревьев) |
| операционный: pre-commit `artifact-guard` падает не на моём диффе | в учёте git висят `REPORT-relhome-receipt.md`, `REPORT-relhome-status.md` (коммит `d97365501a7`, карточка t_c6796221) → `scripts/check_card_artifacts.sh` exit 1 на каждом коммите | использовал предусмотренный скриптом явный одноразовый флаг `ALLOW_ARTIFACT_COMMIT=1` с пояснением в сообщении коммита; чужой долг не правил |
| `.hrpath` untracked | 34 байта, создан 26.12 08:44, предсуществовал карточке | не трогал (вне объёма карточки) |
| рестарт шлюза | не выполнялся | — |

Команды, которые дали решающий вывод (все — в `/home/hermes/.hermes/hermes-agent`):

```
git status --short
git ls-tree main analysis/
git log --all --oneline -- analysis/<файл>
git merge-base --is-ancestor <sha> HEAD
git commit -m 'docs(analysis): ... (t_<id>)'     # ×2, с ALLOW_ARTIFACT_COMMIT=1
git show HEAD:<файл> | sha256sum
git rev-parse HEAD; git ls-remote origin refs/heads/main
```

## 6. Ограничения

- `git commit` шёл в общем дереве (собственный workspace `dir`-карточки), при живом шлюзе — правки только двух новых файлов `analysis/`, код платформы не менялся.
- `ALLOW_ARTIFACT_COMMIT=1` применён осознанно и только к моим коммитам; долг чужих tracked `REPORT-relhome-*.md` остаётся открытым (не мой предмет).

пропущено: отдельная карточка на снятие с учёта tracked `REPORT-relhome-*.md` и `.hrpath`; риск: тот же артефакт-гейт будет ронять любой следующий коммит в `main`, пока долг не снят.
