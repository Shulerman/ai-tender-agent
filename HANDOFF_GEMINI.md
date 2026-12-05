# HANDOFF GEMINI — AI Tender Agent

## Актуальное состояние
- Проверены модели `TenderDocumentDB`, `DocumentChunkDB`, `TenderAnalysisDB` и `TenderRequirementDB` в `app/documents/models.py`, а также миграции Alembic `c8d1e6f4a2b9_add_eis_tender_document_registry.py`, `a7c9e2f4b6d1_add_tender_search_run_history.py` и `f1a2b3c4d5e6_add_eis_tender_search_queries.py`: подтверждено разделение реестра документов ЕИС (`eis_tender_documents`) и неизменяемых версий (`eis_tender_document_versions`), уникальность `(tender_registry_number, source_document_id)` и `(document_id, sequence_number)`, а также хранение истории запусков поиска закупок.
- В `app/main.py` в `discover_eis_tenders` (`POST /tenders/discovery/eis-44fz`) добавлена нормализация строкового `query` (`.strip()` с приведением пустой строки к `None`) перед передачей в `EIS44FZClient().search`.
- В `app/tenders/eis_documents.py` в `documents_page_url` добавлена регистронезависимая замена суффикса `/common-info.html` на `/documents.html` (`re.IGNORECASE`) с явной проверкой числа замен (`re.subn`).
- В `app/commercial/excel_importer.py` в `parse_price_list` добавлена нормализация `default_currency` в верхний регистр (`.strip().upper()`) и проверка трёхбуквенного алфавитного кода (`isalpha()`).
- В `app/commercial/document_export.py` исправлена таблица товаров в `create_commercial_proposal_docx` (10 колонок включая «Стоимость» и раздельный вывод сроков поставки и действия оферты) и приведена к 13 колонкам (`A:M`) итоговая строка, числовые форматы (`K`/`L`), автофильтр и ширина столбцов в `create_commercial_proposal_xlsx`.
- В `app/commercial/matcher.py` в `_compare_values` добавлено нормализованное сравнение строк (`strip().casefold()`) для операторов `=` и `==`, а в `compare_product_to_requirement` добавлены явный флаг `is_candidate` и блок `summary_counts` (`confirmed`, `missing`, `discrepancies`).
- В `app/commercial/calculator.py` в `calculate_commercial_result` добавлено округление сумм позиций, закупочных сумм, валовой прибыли и маржинальности до `0.01` (`ROUND_HALF_UP`).
- В `app/main.py` в `calculate_commercial_analysis_endpoint` внедрена пакетная загрузка `ProductDB`, `SupplierOfferDB` и последних записей `SupplierOfferVerificationDB` (без N+1 в цикле), единый снимок `calc_now` и усиленная проверка `price_verified` (сверка привязки оферты к `match.product_id`, статуса верификации, срока действия, валюты `RUB` и наличия числовых значений позиции).
- В `app/commercial/document_export.py` добавлен хелпер `_format_offer_validity_detail` и выведен столбец «Срок действия оферты» (с пометкой `(истекает скоро)` при `is_expiring_soon`) в `create_commercial_proposal_docx` и `create_commercial_proposal_xlsx`.
- В `app/commercial/service.py` в `create_commercial_proposal_version` добавлен расчёт `is_expiring_soon` (горизонт `7` дней для действующих оферт с заданным `valid_until`), проброс `offer_valid_until` и `is_expiring_soon` в `source_references["delivery"]` и возврат сводки `expiring_offers_summary` (`has_expiring_soon`, `total_expiring_soon`, `items`).
- В `app/main.py` в `run_document_auto_quote` добавлена сводка `expiring_offers_summary` (`has_expiring_soon`, `total_expiring_soon`, `items`), агрегирующая записи с признаком `is_expiring_soon` из результатов шагов пайплайна.
- В `app/main.py` в `_match_offers_comparison_payload` добавлен проброс признака `is_expiring_soon` в сериализованные элементы сравнения оферт.
- В `app/commercial/service.py` в `compare_supplier_offers` добавлен расчёт и вывод признака `is_expiring_soon` (с горизонтом `7` дней для непросроченных оферт с заданным `valid_until`).
- В `app/main.py` добавлен эндпоинт `GET /commercial/products/{product_id}/offers-freshness` (с параметром `expiring_within_days`), возвращающий сериализованную сводку актуальности, сроков действия и `nearest_expiration_at` по предложениям конкретного товара поверх `get_product_offers_freshness_summary`.
- В `app/commercial/service.py` добавлена функция `get_product_offers_freshness_summary`, возвращающая сводку актуальности, сроков действия и ближайшей даты истечения (`nearest_expiration_at`) по активным предложениям для конкретного товара.
- В `app/commercial/service.py` в `get_supplier_offers_freshness_summary` добавлен расчёт ближайшей даты истечения срока действия (`nearest_expiration_at`) среди ещё не просроченных предложений (`expiring_soon_offers + valid_offers`), а в `app/main.py` в `GET /commercial/suppliers/{supplier_id}/offers-freshness` добавлена её сериализация в ISO-строку.
- В `app/main.py` добавлен эндпоинт `GET /commercial/suppliers/{supplier_id}/offers-freshness` (с параметрами `expiring_within_days` и `product_id`), возвращающий сериализованную сводку актуальности предложений поставщика поверх `get_supplier_offers_freshness_summary`.
- В `app/commercial/service.py` добавлена функция `get_supplier_offers_freshness_summary`, группирующая активные (не отклонённые) предложения поставщика на просроченные (`valid_until < now`), истекающие в горизонте `expiring_within_days`, актуальные и без срока действия с возвратом счётчиков и списков/ID.
- В `app/commercial/service.py` в `compare_supplier_offers` внедрена пакетная загрузка `SupplierDB` по множеству `supplier_ids` из `offers` перед циклом сравнения вместо точечных запросов на каждую оферту.
- В `app/main.py` в `run_document_auto_quote` добавлена сводка `proposal_skip_summary` (`has_skips`, `total_skipped`, `reason_counts`, `skipped_items`), агрегирующая причину пропуска авто-КП и проблемные записи по позициям/элементам результата.
- В `app/commercial/service.py` в `compare_supplier_offers` внедрён детерминированный тай-брейк для `ranked_offers` и `expired_offers` по кортежу `(landed_total, normalized_delivery_time_days, offer_id)` с отнесением неизвестных/отрицательных сроков в конец и резервным ключом по `id`.
- В `app/commercial/service.py` в автоматическом режиме (`create_commercial_proposal_version`, отбор `eligible_offers`) добавлен учёт `delivery_time_days` как вторичного критерия после итоговой стоимости с доставкой (`landed_total`) перед детерминированным тай-брейком по `id`.
- В `app/commercial/service.py` в автоматическом режиме (`create_commercial_proposal_version`) подтверждено правило однозначности `eligible_matches` (`len == 1`, иначе `MATCH_AMBIGUOUS`) с проверкой актуальной записи верификации доказательств (`CommercialMatchEvidenceVerificationDB`) и передачей кандидата в `check_delivery`.
- В `app/commercial/service.py` в ветке ручного выбора (`create_commercial_proposal_version`) проверена обработка `OFFER_NOT_SELECTED` / `OFFER_PRODUCT_MISMATCH`, загрузка `SupplierOfferVerificationDB`, вызов `check_delivery(offer)` и использование `match.estimated_unit_price` / `match.estimated_total_price`.
- В `app/commercial/service.py` в `create_commercial_proposal_version` проверены блокировка `CommercialAnalysisDB` (`with_for_update().populate_existing()`), проверка завершённого технического анализа и соответствия тендеру, нормализация остатков и цены, сверка `expected_unit_price` / `expected_line_total`, накопление `PRICE_NOT_VERIFIED` / `known_total`, транзакционное сохранение `CommercialProposalDB` и `CommercialProposalItemDB`, а дублированная проверка `offer.valid_until < now` сведена к единому условию.
- В `app/commercial/service.py` в `run_commercial_matcher` проверены валидация технического анализа и принадлежности документа тендеру, разбор количества через `parse_product_quantity`, формирование `evidence_references` с разграничением доказательств требования и товара, обновление счётчиков статистики, закрытие `CommercialMatchRunDB` и запись `failed_run` при исключении.
- В `app/commercial/service.py` в `compare_supplier_offers` проверены фильтрация в `unranked_offers` / `expired_unranked_offers`, нормализация остатков и цены к единице товара, расчёт `goods_total` и `landed_total`, разделение на `ranked_offers` и `expired_offers` и сортировка по возрастанию `landed_total`.
- В `app/commercial/matcher.py` в `compare_product_to_requirement` и `_compare_values` проверены защита от неоднозначных ключей характеристик каталога, конвертация в пределах одной физической группы единиц и возврат `None` при неопределённости вместо ложного совпадения.
- В `app/commercial/delivery.py` в `evaluate_delivery_requirements` и `compare_delivery_terms` подтверждены обработка областей (`товар`, `партия`, `этап`, `неизвестно`), агрегация `blocking` и строгая проверка дней, типа дней и события старта без додумывания условий.
- В `app/commercial/document_export.py` при выводе срока поставки добавлен учёт типа дней (`delivery_time_day_type`) из связанного `offer`, если тип задан и не равен `"не указано"`.
- В `app/commercial/document_export.py` в `create_commercial_proposal_docx` в таблицу «Предлагаемые товары» добавлена колонка «Срок поставки» (`_format_delivery_days_detail(item)`) и выделены жирным заголовки таблицы.
- В `app/commercial/document_export.py` в `create_commercial_proposal_xlsx` в основную таблицу добавлена колонка «Срок поставки» (`_format_delivery_days_detail(item)`), сдвинуты колонки цены/итога/статуса и расширен диапазон автофильтра и шапки до столбца `L`.
- В `app/main.py` в `auto_match_import_rows` добавлена защита от неоднозначных записей `SupplierProductMappingDB` по нормализованному артикулу (`ambiguous_mapping`) вместо тихого перезатирания.
- В `app/main.py` в `merge_product_duplicate_review` добавлен перенос `CommercialMatchDB` на `master_product_id` с возвратом `moved_matches`.
- В `app/main.py` в `suggest_catalog_analogs_for_analysis` добавлена пакетная загрузка `TenderRequirementDB` по списку ID вместо поштучных запросов в цикле.
- В `app/main.py` в `_match_offers_comparison_payload` (`serialize_item`) добавлены `delivery_time_day_type` и `delivery_start_event`.
- В `app/main.py` в `get_unmatched_import_rows` в выгрузку несопоставленных строк добавлены `delivery_time_day_type` и `delivery_start_event`.
- В `app/main.py` при создании версии КП добавлена обработка `match_selections=None` как пустого словаря и нормализация положительных ID требований и сопоставлений перед вызовом `create_commercial_proposal_version`; проверены валидация payload, маппинг `ValueError` в HTTP-коды и сквозные маршруты матчера, `full-analysis`, `auto-quote` и версий КП.
- В `app/main.py` в `run_document_auto_quote` проверены сквозной запуск полного анализа, опционального расчёта экономики и автоматического создания версии КП с фиксацией `proposal_skipped_reason` при статусах `400`, `409` и `422`.
- В `app/commercial/excel_importer.py` `_normalize_delivery_day_type` нормализует варианты и сокращения рабочих (`р.д.`, `раб.дн.`, `раб. дн.`) и календарных (`к.д.`, `кал.дн.`, `кал. дн.`) дней, сохраняет пустые и `"не указано"` как `"не указано"`, а неизвестные непустые значения отклоняет в ошибки строки; проверены `_suggest_mapping`, `_normalize_delivery_start_event_value` и сбор `imported_rows` / `errors` в `parse_price_list`.
- В `app/commercial/unit_normalizer.py` проверены `UNIT_DEFINITIONS`, `_normalize_unit_name`, `get_unit_definition`, а также `normalize_unit_price` и `normalize_unit_quantity` (пересчёт стандартных единиц внутри одной физической группы, возврат при совпадении имён и конвертация нестандартных упаковок через `get_product_unit_conversion` с проверкой положительного `conversion_factor`).
- В `app/commercial/import_service.py` проверены сохранение `PriceListImportRowDB`, создание `SupplierOfferDB` из строк импорта и ручное связывание в `match_import_row` с переносом `delivery_time_days`, `delivery_time_day_type` и `delivery_start_event` и откатом при исключении.

## Архитектурные правила
- `Product` — общий каталог товаров; `SupplierOffer` — предложение поставщика; автоматическое создание `Product` из неизвестных строк прайса запрещено.
- Повторный импорт не перезаписывает историю предложений; новые предложения требуют проверки.
- Потенциальный аналог не считается полным соответствием; конфликты обязательных характеристик исключают полное соответствие.
- Техническая проверка соответствия и верификация предложения поставщика разделены.
- Резервные копии (`.bak`, `.safebackup_*`), `.safechange_*`, `.txn_*`, `backups/`, `certs/` и тестовые `.db` не удаляются.
- Обновлён `get_tender_summary` в `app/main.py`: исправлены поля документов (`original_name`, `processing_status`, `detected_extension`, `size_bytes`), добавлена безопасная выборка `TenderAnalysisDB` по `document_id` с проверкой колонок модели и извлечением `summary` из `result_json`, применено округление денежных сумм до `0.01` (`ROUND_HALF_UP`).
- Проверены эндпоинты документов и анализа тендеров в `app/main.py` (`POST /documents/upload`, `POST /documents/{document_id}/analyze`, `POST /documents/{document_id}/analyses/{analysis_id}/retry-semantic-validation`, `GET /documents/{document_id}/requirements`, `POST /documents/{document_id}/full-analysis`, `POST /documents/{document_id}/auto-quote`): корректная обработка кодов ошибок (400/404/409/422/502/503), проверка принадлежности документа тендеру коммерческого анализа и сквозная цепочка до авто-КП.
- Сверена схема моделей `TenderDocumentDB`, `DocumentChunkDB` и `TenderAnalysisDB` в `app/documents/models.py`: подтверждены поля `original_name`/`processing_status`, связь анализов через `document_id` (отсутствие отдельной колонки `summary` в `tender_analyses`), уникальность чанков `(document_id, sequence_number)` и каскадное удаление при удалении документа.


### Усиление юридического блока (`app/ai/legal_analyst.py`)
- Добавлен `resolve_legal_version_id` с приоритетным поиском редакций в БД (`LegalVersionDB` / `LegalActDB`) для `44-ФЗ` и `223-ФЗ` и fallback на `LEGAL_VERSION_IDS`.
- Расширен список поисковых тем в `find_relevant_legal_articles` и добавлено ограничение объёма статей (`max_articles`, `max_chars_per_article`) для защиты контекста при анализе.
- Резервная копия перед правкой: `data\backups\safe_change\20261205_132535`.


### Синхронизация статей и сортировка в `app/legal_knowledge/service.py`
- В `save_legal_document` добавлено удаление статей текущей редакции, отсутствующих в новом импорте, с возвратом счётчика `removed_articles`.
- В `search_legal_provisions` добавлена естественная сортировка номеров статей через `_article_sort_key` перед применением `limit`.
- Резервная копия перед правкой: `data\backups\safe_change\20261205_132838`.


### CLI-скрипт загрузки правовых актов и редакций (`scripts/import_legal_act.py`)
- Добавлен скрипт `scripts/import_legal_act.py` для чтения текста акта из файла или `stdin`, разбора статей через `build_legal_provisions` и сохранения в БД через `save_legal_document`.
- Резервная копия перед правкой: `data\backups\safe_change\20261205_133237`.


### Улучшение `validate_analysis_evidence` в `app/ai/technical_analyst.py`
- Вынесен хелпер `_validate_evidence_items` для единообразной проверки цитат в `evidence` разделов и характеристик товаров.
- Убрана проверка `item in analysis.products` внутри общего цикла по разделам, характеристики товаров обходятcя напрямую по `analysis.products`.
- Пустые или нестроковые цитаты сразу помечаются статусом `Цитата не найдена`.
- Резервная копия перед правкой: `data\backups\safe_change\20261205_133621`.


### Усиление валидаторов доказательств (`evidence_validator.py` и `evidence_relevance_validator.py`)
- В `app/ai/evidence_validator.py` добавлена защита `normalize_text` и `validate_quotes` от нестрокового входа.
- В `app/ai/evidence_relevance_validator.py` добавлен хелпер `_strip_markdown_fences` для аккуратного снятия markdown-ограждений.
- Смысловая проверка пар `evidence` переведена на пакетную обработку (`BATCH_SIZE = 15`) через `_validate_evidence_batch` с локальной изоляцией ошибок по батчам.
- Резервная копия перед правкой: `data\backups\safe_change\20261205_134034`.


### Усиление правового анализа (`app/ai/legal_analyst.py`)
- В `find_relevant_legal_articles` добавлен поиск по словоформам/регулярным шаблонам для ключевых закупочных терминов.
- Увеличен бюджет текста статьи по умолчанию (`max_chars_per_article = 6500`) и добавлено аккуратное усечение по границе строки/слова через `_trim_article_text`.
- Разбор ответов Gemini в `check_legal_applicability` и `analyze_legal_requirements` переведён на `_strip_markdown_fences`.
- Резервная копия перед правкой: `data\backups\safe_change\20261205_134648`.


### Усиление технического анализа (`app/ai/technical_analyst.py`)
- Подключён `_strip_markdown_fences` и добавлена проверка строкового типа ответа перед разбором JSON.
- При `JSONDecodeError` добавлен контекстный фрагмент строк вокруг места ошибки.
- Резервная копия перед правкой: `data\backups\safe_change\20261205_135434`.


### Удаление BOM из `app/ai/technical_analyst.py`
- Убран ведущий UTF-8 BOM (`U+FEFF`), вызывавший `SyntaxError` при чтении файла.
- Резервная копия перед правкой: `data\backups\safe_change\20261205_135820`.


### Исправление синтаксиса в `app/commercial/document_export.py`
- Удалён задвоенный цикл заполнения ячеек таблицы КП и лишний хвост `_money(...)` / `]`.
- Проверена компиляция файла через `py_compile`.
- Резервная копия перед правкой: `data\backups\safe_change\20261205_140942`.


## Update (2026-12-05) — commercial proposal service & test schema
- Fixed missing 	imedelta import in pp/commercial/service.py.
- Initialized xpiring_offers_summary before requirement loop in pp/commercial/service.py to avoid NameError.
- Verified SQLite test run after loading app models (Base.metadata.create_all, 29 tables): 	est_commercial_import_api.py (45 passed) and 	est_commercial_proposal_service.py, 	est_excel_importer.py, 	est_full_tender_analysis_api.py (71 passed).


## Update (2026-12-05) — full test suite green (484 passed)
- Removed raw JSON snippet leak from RuntimeError in pp/ai/technical_analyst.py while keeping JSONDecodeError cause and diagnostics.
- Verified full test suite (pytest tests -q) on 29 SQLite tables: 484 passed, 0 failed.
- Cleaned backup files, transaction folders, and temporary *.db artifacts.


## Update (2026-12-05) — commercial import tests & repo cleanup
- Added 	ests/__init__.py, 	ests/test_commercial_import_errors_api.py, and 	ests/test_commercial_supplier_imports_api.py.
- Cleaned backup files, transaction folders, stray plan files, and temporary SQLite databases.


## Update (2026-12-05) — quote calculator, price validation & offer expiration
- Added calculate_best_commercial_quote, alidate_price_list_rows, and classify_offer_expiration in pp/commercial/service.py (with ROUND_HALF_UP import).
- Added unit tests in 	ests/test_commercial_quote_calc.py, 	ests/test_price_list_validation.py, and 	ests/test_offer_expiration.py.


## Update (2026-12-05) - lot submission deadline window
- Added `evaluate_lot_submission_window` in `app/commercial/service.py` for UTC deadline status (`overdue`, `urgent`, `active`, `no_deadline`).
- Added unit tests in `tests/test_lot_submission_window.py`.


## Update (2026-12-05) - lot submission readiness aggregator
- Added `assess_lot_submission_readiness` in `app/commercial/service.py` combining deadline window, best quote calculation, and supplier offer expiration.
- Added unit tests in `tests/test_lot_submission_readiness.py`.


## Update (2026-12-05) - usable supplier offers filter
- Added `filter_usable_supplier_offers` in `app/commercial/service.py` to filter expired offers, validate prices, attach expiration status, and sort usable offers by price.
- Added unit tests in `tests/test_usable_offers.py`.


## Update (2026-12-05) - lot quote savings calculation
- Added `calculate_quote_savings` in `app/commercial/service.py` to compute per-line and total savings (amount and percent) between best and worst valid supplier prices.
- Added unit tests in `tests/test_quote_savings.py`.


## Update (2026-12-05) - flat lot quote summary rows
- Added `build_lot_quote_rows` in `app/commercial/service.py` to build per-line quote rows with best supplier, cost, quote total, margin amount, and savings vs max offer.
- Added unit tests in `tests/test_lot_quote_rows.py`.


## Update (2026-12-05) - group lot lines by supplier
- Added `group_lot_lines_by_supplier` in `app/commercial/service.py` to aggregate selected minimum lot lines per supplier with cost, quote, margin, and savings totals.
- Added unit tests in `tests/test_group_by_supplier.py`.


## Update (2026-12-05) - lot executive report
- Added `build_lot_executive_report` in `app/commercial/service.py` aggregating readiness, savings, supplier grouping, and flat quote rows.
- Added unit tests in `tests/test_lot_executive_report.py`.


## Update (2026-12-05) - lot quote summary CSV export
- Added `format_lot_quote_rows_csv` in `app/commercial/service.py` to export lot quote summary rows as delimited CSV.
- Added unit tests in `tests/test_lot_quote_csv.py`.


## Update (2026-12-05) - lot net benefit calculation
- Added `calculate_lot_net_benefit` in `app/commercial/calculator.py` and re-exported in `app/commercial/service.py`.
- Added unit tests in `tests/test_lot_net_benefit.py`.


## Update (2026-12-05) - lot benefit summary
- Added `build_lot_benefit_summary` in `app/commercial/service.py` combining savings, margin, and net benefit.
- Added unit test in `tests/test_lot_benefit_summary.py`.


## Update (2026-12-05) - replace datetime.utcnow
- Replaced `datetime.utcnow` in `app/database.py` and `app/main.py` with `utcnow_naive()` (`datetime.now(timezone.utc).replace(tzinfo=None)`).


## Update (2026-12-05) - budget check and proposal benefit summary
- Added `check_lot_budget_limit` in `app/commercial/calculator.py` and re-exported in `app/commercial/service.py`.
- Added `build_proposal_benefit_summary` in `app/commercial/service.py` to link DB proposal items with lot benefit and budget checks.
