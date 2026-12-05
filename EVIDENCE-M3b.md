=== t_2e8b0078 M3b — живой замер: вывод критериев приёмки ===
date: 2026-12-05 19:39:17.040899

[Кр.1] diff provider.py repo<->live: ПУСТ (идентичны)
[Кр.1] diff store.py repo<->live: ПУСТ (идентичны)
[Кр.1] grep -c record_retrieval provider.py = 1 (repo и live одинаковы, >0)
[Кр.2] /api/health commit = 0e9b952db672c24d854f5d403d700c4e28dee187 (= HEAD живой ветки main)
[Кр.2] живая БД: sum(retrieval_count)=15 (>0), recalled events=15 (>0)
[Кр.3] живая БД: recall_abstained events=3 (реальные абстенции растут, счётчики не трогают)
[Кр.4] ручной прогон недельной сводки на ЖИВОЙ БД: TOP-10 выданных = 10, TOP-10 ни разу не выданных = 10
[Кр.4] крон 0366834a92fc schedule=`10 5 * * 6` (не изменён), промпт продлён (содержит 'ДОПОЛНИТЕЛЬНО'), всего jobs=56
