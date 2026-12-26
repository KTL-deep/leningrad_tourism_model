# Расчёт и проверка ВКР
Из корня этой ветки, Python 3.12. Для чистого Linux x86-64:
```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install --only-binary=:all: --require-hashes -r release/requirements-cp312-linux.lock
python -B -m pytest -q -rs autonomous
```
Для Windows: `py -3.12 -m venv .venv`, далее `.venv\Scripts\python -m pip install -r autonomous/requirements-autonomous.txt`. Linux-lock ограничен своей платформой; установка на физическом Windows не следует из теста Linux.

**Полный расчёт** (OSM PBF — машинный вход, скачанный заранее, ни сайт, ни JSON не являются источником расчёта). Используйте новый каталог вывода:
```bash
python thesis.py --pbf northwestern-fed-district-261218.osm.pbf --sha256 7ffc3d5571aade15bcffce5a81721df1858abd4f30cfe2bcdd13f605548333cc --as-of 2026-12-19T00:00:00Z --cache cache --out run
```
Без `--city` рассчитываются шесть городов и региональная дорожная сеть; пример подмножества: `--city Выборг --city Тихвин`. Итоги: `run/site/index.html`, `run/development/index.html`, `run/run-manifest.json`. Отсутствие матрицы при неполной когорте — ожидаемый отказ, а не ноль дорог.

**Контрольный повтор архивных результатов, без PBF** (доступен при наличии выданного автору ZIP). Не подменяет перерасчёт пространственных сетей:
```bash
python thesis.py --evidence-zip VKR_Artefakty_sverki_2026-12-20.zip --summary-reference VKR_6_gorodov_s_kartoy.html --out replay
```
Проверяет исходный архив и все 33 записи ведомости, связи отчётов; строит обе HTML-карты из JSON и таблицу сценариев. `replay/replay-manifest.json` отдельно показывает равенство байтов, всех полей карт и кода/шаблона. Ненулевой код при изменении смысловых данных/шаблона. Полный v6 Sites не подменяется доступными HTML и не публикуется. Исходные закрытые файлы в Git не копируются. Архив PBF 18 декабря может отсутствовать у поставщика. Никогда не используйте файл другой даты с его контрольной суммой.

Параметры, единицы, схема контроля — [граница исследования](../docs/release_scope.md). Источник: © OpenStreetMap contributors, ODbL, региональная выгрузка Geofabrik. Модельный эффект — не прирост туристов и не разрешение на размещение.
