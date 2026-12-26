# Документация проекта

**ВКР, шесть городов:** [одна команда расчёта или проверочного повтора](../release/README.md); [границы эксперимента](release_scope.md).


Актуальная постановка — [мастер-план v1.5](../TOURISM_FRAMEWORK_CODEX_MASTER_PLAN.md) и [протокол Выборга](vyborg_pilot_plan.md). Фактическая готовность подтверждается кодом и проверками.

| Документ | Назначение |
| --- | --- |
| [AGENTS.md](../AGENTS.md) | Входные инструкции агенту, границы выводов и порядок продолжения |
| [research_alignment_20261102.md](research_alignment_20261102.md) | Проблема и актуальность НИР, официальные основания, 9 приоритетов адаптации и критерии проверки |
| [vyborg_pilot_plan.md](vyborg_pilot_plan.md) | Критерии, Выборг, состав выборки и проверка переноса |
| [december_reuse_plan.md](december_reuse_plan.md) | Готовые решения/API/лицензии, интеграция и апробация шести городов |
| [analogue_reuse_audit_20261104.md](analogue_reuse_audit_20261104.md) | Решение по всем 27 аналогам и границы переноса |
| [reuse_sources.json](reuse_sources.json) | Машинно читаемые ID, ссылки, объём проверки и решения по источникам |
| [legal_scope_audit_20261104.md](legal_scope_audit_20261104.md) | Что есть в коде, простой E06, статусы и что не делаем до декабря |
| [legal_rules.md](legal_rules.md) | Нормативная база L01–L18, исторические ссылки ПЗЗ, охват актуальной выборки сверять отдельно, пределы проверки и старый реестр |
| [legal_check_catalog.json](../configs/legal_check_catalog.json) | Неисполняемая спецификация восьми групп E06 с основаниями |
| [implementation_status.md](implementation_status.md) | Этапы E00–E16, реальные результаты, ограничения и точное продолжение |
| [e03_acceptance.md](e03_acceptance.md) | Приёмка единого автоматического сбора: чистый запуск, повтор, две территории и отказы |
| [e04_registry_enrichment.md](e04_registry_enrichment.md) | Частичные официальные каталоги, рекомендательные связи и диагностика некорректного ZIP ЕГРОКН |
| [e04_heritage_validation.md](e04_heritage_validation.md) | Размеченные контрольные пары, пропуски/ложные кандидаты и границы интерпретации метрик |
| [gatchina_scenario_pilot.md](gatchina_scenario_pilot.md) | Технический пример Гатчины: данные, четыре сценария, чувствительность, проверка и нормативные пределы |
| [e07_walking_accessibility.md](e07_walking_accessibility.md) | Пешая сеть и диагностические пути из сохранённых снимков |
| [product_interface.md](product_interface.md) | Основной продуктовый интерфейс: операции E03/E04, пеший расчёт E07 и сценарный пилот Гатчины |
| [presentation_demo.md](presentation_demo.md) | Сценарий выступления и техническая демонстрация архивов; не основной продуктовый интерфейс |
| [pilot_scope.md](pilot_scope.md) | Павловск — Гатчина, юрисдикции, сущности и единицы |
| [data_sources.md](data_sources.md) | Реестр источников, реальные ответы и роли наборов в расчётах |
| [methods_matrix.md](methods_matrix.md) | Основания методов, допущения и статус проверки литературы |
| [legal_rules.md](legal_rules.md) | Нормативные проверки; unknown не означает разрешение |
| [requirements_traceability.md](requirements_traceability.md) | Требования и приёмочные проверки |
| [validation.md](validation.md) | Воспроизведение тестов и известные дефекты |
| [performance_osm.md](performance_osm.md) | Измерения OSM-парсера и проверка целесообразности Rust |
| [poi_quality.md](poi_quality.md) | Возможные дубли POI: основания, ограничения и архивная проверка без слияния |
| [evidence_register.csv](evidence_register.csv) и [references.bib](references.bib) | Свидетельства и переносимая библиография |
| [decisions/](decisions/) | История принятых архитектурных решений (ADR) |

Устаревшие `ARCHITECTURE.md`, `PROJECT_GUIDE.md` и `DETAILED_PLAN_v3.md` удалены по просьбе автора. Они описывали прежнюю концепцию и дублировали мастер-план с противоречащими ему утверждениями. Полезный исходный код, научные источники, журнал и результаты проверок сохранены. История решений не заменяет текущую версию методики.
