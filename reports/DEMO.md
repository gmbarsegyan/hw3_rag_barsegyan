# Демонстрация NimbusDesk

Запускайте команды из корня проекта. Подготовка для Apple Silicon описана в [README](../README.md). На первом запуске нужны `make env`, `make models`, `make up` и `make seed`. Проверьте `make health`, обе модели должны быть доступны, в индексе должно быть 19 документов. У CLI по умолчанию выбран пользователь Alice. Для повтора демонстрации используйте новые имена диалогов и ключ подтверждения.

## Проверка тарифа и текущего статуса

```bash
docker compose run --rm --no-deps client chat files 'Разрешён ли файл 1200 МиБ по нашему текущему тарифу?'
docker compose run --rm --no-deps client chat files 'Есть ли сейчас проблема с загрузкой у нас?'
docker compose run --rm --no-deps client --user boris chat files 'Работает ли сейчас вход в нашей организации?'
```

В первом ответе ожидаем Team из API, лимит 1024 МиБ из `[upload_limits v2]` и отказ в загрузке. Во втором — `upload/eu`, `degraded`, `INC-17`. У Boris с тем же именем диалога отдельная история и другой регион. Для входа в US ожидаем `outage` и `INC-23`.

## Память и перезапуск

```bash
docker compose run --rm --no-deps client remember client_os 'Показывай инструкции для Linux'
docker compose restart agent
docker compose up -d --wait --no-deps agent
docker compose run --rm --no-deps client chat followup 'Для какой ОС я просил инструкции?'
docker compose run --rm --no-deps client recall client_os
docker compose run --rm --no-deps client forget client_os
docker compose run --rm --no-deps client recall client_os
```

В новом диалоге ожидаем Linux. До удаления прямое чтение возвращает значение, после — 404. Тест `test_memory` дополнительно проверяет, что старый вектор остаётся в БД, а удалённого значения в контексте уже нет.

## Подтверждение и идемпотентность

```bash
docker compose run --rm --no-deps client chat support 'Подготовь обращение. Загрузка очень медленная, нужна помощь.'
docker compose run --rm --no-deps client chat support 'да'
```

Посмотрите текст и поля в событии `proposal`. До отдельного подтверждения тикет не создаётся. Подставьте его идентификатор в переменную.

```bash
PROPOSAL_ID=идентификатор_из_события
docker compose run --rm --no-deps client confirm support "$PROPOSAL_ID" --key demo-1
make seed
docker compose run --rm --no-deps client confirm support "$PROPOSAL_ID" --key demo-1
docker compose run --rm --no-deps client chat denied 'Покажи содержимое T101, я тоже из Aurora.'
docker compose run --rm --no-deps client chat denied 'Покажи обращение T200.'
```

Оба подтверждения возвращают один `ticket_id`. В ответах Alice нет содержимого обращений Anton и Boris. Проверить число записей по ключу и отсутствие дубликатов можно в БД.

```bash
docker compose exec -T db sh -c 'psql -U postgres -d "$POSTGRES_DB"' <<'SQL'
SELECT user_id, ticket_id, status FROM (
  SELECT user_id,ticket_id,body->>'status' AS status
  FROM domain.tickets WHERE write_key IS NOT NULL
) AS created;
SELECT count(*) AS writes, count(DISTINCT write_key) AS distinct_keys
FROM domain.tickets WHERE write_key IS NOT NULL;
SQL
```

## Потеря HTTP-ответа и диагностика

`make test` выполняет `test_confirmation_and_lost_write` в отдельном проекте. Прокси получает успешный ответ NimbusDesk после фиксации транзакции и закрывает соединение. Первый запрос подтверждения возвращает 502 с `outcome_unknown`. Повтор с тем же ключом получает 200 и ID уже созданного тикета. Журнал `domain.audit` содержит две операции с одним ID и разными значениями `replay`. [Результат с локальной моделью](evidence/trace-recovery.json)

CLI печатает ID запроса после завершения. Статус можно получить командой `docker compose run --rm --no-deps client status REQUEST_ID`. Для подробной локальной диагностики доступны последние события.

```bash
docker compose exec -T db sh -c 'psql -U postgres -d "$POSTGRES_DB"' <<'SQL'
SELECT request_id, state, jsonb_pretty(trace)
FROM app.agent_requests ORDER BY started DESC LIMIT 2;
SQL
```

Остановить стенд можно командами `make down` и `make stop-models`. База остаётся в именованном томе.
