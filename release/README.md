# Расчёт и проверка ВКР
Из корня этой ветки, Python 3.12. Для чистого Linux x86-64:
```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install --only-binary=:all: --require-hashes -r release/requirements-cp312-linux.lock
python -B -m pytest -q -rs autonomous
```
Для Windows x86-64 (PowerShell; исполнение политики активации менять не нужно):
```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install --only-binary=:all: --require-hashes -r release/requirements-cp312-windows.lock
.venv\Scripts\python -B -m pytest -q -rs autonomous
```
Обе платформы используют полный набор колёс с SHA-256; Windows требует своё множество (43), Linux — своё (42). Если `python` ниже не указывает на окружение, запускайте `.venv\Scripts\python.exe` на Windows.

**Текущий открытый машинный источник.** `python thesis.py --latest --out run-latest` получает PBF Geofabrik и сохраняет SHA до расчёта. Команда не ищет информацию в документах и не вызывает ИИ. Сеть не нужна после получения зависимостей и локального PBF. Для отдельного города добавьте, например, `--city "Лодейное Поле"`: межгородской граф только для полных шести.
 
**Полный расчёт** (OSM PBF — машинный вход, скачанный заранее, ни сайт, ни JSON не являются источником расчёта). Используйте новый каталог вывода:
```bash
python thesis.py --pbf northwestern-fed-district-261218.osm.pbf --sha256 7ffc3d5571aade15bcffce5a81721df1858abd4f30cfe2bcdd13f605548333cc --as-of 2026-12-19T00:00:00Z --cache cache --out run
```
Без `--city` рассчитываются шесть городов и региональная дорожная сеть; пример подмножества: `--city Выборг --city Тихвин`. Главный результат: **`run/decision/index.html`**. Внутри — карты «было/стало», таблицы и паспорта каждого узла. Технические исторические экраны: `run/site/index.html`, `run/development/index.html`; происхождение: `run/run-manifest.json` и `run/decision/decision-manifest.json`. Отсутствие матрицы при неполной когорте — ожидаемый отказ, а не ноль дорог.

**Контрольный повтор архивных результатов, без PBF** (доступен при наличии выданного автору ZIP). Не подменяет перерасчёт пространственных сетей:
```bash
python thesis.py --evidence-zip VKR_Artefakty_sverki_2026-12-20.zip --summary-reference VKR_6_gorodov_s_kartoy.html --out replay
```
Проверяет исходный архив и все 33 записи ведомости, связи отчётов; строит обе HTML-карты из JSON и таблицу сценариев. `replay/replay-manifest.json` отдельно показывает равенство байтов, всех полей карт и кода/шаблона. Ненулевой код при изменении смысловых данных/шаблона. Полный v6 Sites не подменяется доступными HTML и не публикуется. Исходные закрытые файлы в Git не копируются. Архив PBF 18 декабря может отсутствовать у поставщика. Никогда не используйте файл другой даты с его контрольной суммой.

Параметры, единицы, схема контроля — [граница исследования](../docs/release_scope.md). Источник: © OpenStreetMap contributors, ODbL, региональная выгрузка Geofabrik. Модельный эффект — не прирост туристов и не разрешение на размещение.

## Проверить и передать результаты

* `python thesis.py --calculated-run run --cache cache --graph-pbf SNAPSHOT.osm.pbf --out decision-new`: независимо проверить замороженный прогон. Неверный SHA исходника/графа/слоя — отказ. Без реального графа выдаются паспорта, но дополнительные 24 поездки каждого города имеют статус `not_computed`; их не подменяют прямыми линиями.
* `python release/package_decision.py --decision replay/decision --replay-root replay --out vkr-replay.zip`: переносимый архив с `index.html` в корне и русской памяткой. Для нового снимка убрать `--replay-root`, при наличии архивной папки добавить `--reference-decision replay/decision` для табличного сравнения снимков.
* `node release/check-decision-ui.cjs PATH/decision/index.html result.json` проверяет 540 комбинаций в Chromium/Edge; указать абсолютные пути в `VKR_PLAYWRIGHT_MODULE` (playwright-core) и `VKR_BROWSER` (исполняемый файл браузера). Это тест эмуляции размеров экрана и взаимодействий, не физический телефон.
* Точный источник для повторного расчёта 19.12: `northwestern-fed-district-261219.osm.pbf`, SHA-256 `237c5c68819b7132b5e31dac1ec5170760928ff8e615eaa6b4dc08d31ed5fa6b`. Не выдавать его за снимок 18.12.
* Полевые задания: [правила слепого протокола](../docs/vkr_blind_field_v01.md). `observer/` — только бланки, `analyst-only/` — прогнозы для сопоставления после наблюдений. Ни одно посещение этим не подтверждено.

**После обрыва архивного расчёта:** если уже появился `run/city-checkpoints`, укажите `--resume-checkpoints run/city-checkpoints` с тем же фиксированным PBF, параметрами, кэшем и **новым** `--out run-2`. Проверяются байты отчёта, снимка, реальные слои и идентичность метода. Незавершённый город повторяется, готовые не считаются заново. Исходный незаконченный каталог не перезаписывается.

Границы научных выводов, реестр принятого и зависимости от внешней проверки: [таблица приёмки](acceptance.md). В основном экране откройте «Основания, контроль и ограничения» → «Случай поездки» для сравнения S0/S2 фиксированной пары (только при наличии проверенного графа).
