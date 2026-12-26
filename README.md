# Orderbot — Discord-бот заказов (хостинг, только Discord)

Discord-бот для заказов и тикетов с панелью верификации. Telegram-поллинг в этом репозитории отключён: Telegram-верификатор работает отдельным ботом (`tg_bot.py`, другой репозиторий). Кнопка верификации на панели ведёт в Telegram-бота.

## Запуск

```bash
pip install -r requirements.txt
python main.py        # или: python discord_bot.py
```

`main.py` — точка входа по умолчанию для панелей хостинга, которые ищут `main.py` / `app.py`.

`discord_bot.py` — точка входа: выставляет `DISABLE_TELEGRAM=1` и запускает `bot.py`. Запуск `python bot.py` напрямую тоже безопасен: при пустом `telegram_token` Telegram-поллинг не стартует.

## Переменные окружения

| Ключ | Значение |
|---|---|
| `DISCORD_TOKEN` | токен Discord-бота (Developer Portal → Bot) |
| `DISCORD_GUILD_ID` | ID сервера |
| `VERIFIED_ROLE_ID` | роль, выдаваемая после подтверждения верификации |
| `TELEGRAM_BOT_USERNAME` | username Telegram-бота без `@` — для кнопки-ссылки на панели |
| `LOG_LEVEL` | `INFO` (опционально) |
| `ORDERS_DB_PATH` | путь к SQLite, по умолчанию `orders.db` рядом (опционально) |

Кнопка **✅ Пройти верификацию** на панели интерактивная: по клику бот присылает персональную подписанную ссылку `https://t.me/<бот>?start=v1...` (HMAC от Discord ID и времени, живёт `verification_code_ttl_minutes`, по умолчанию 30 мин). Секрет подписи — `VERIFY_SECRET`, если задан, иначе `DISCORD_TOKEN` (он есть на обоих хостах, поэтому дополнительных переменных не нужно).

Токены в `config.json` намеренно пустые — задаются только через переменные окружения. Остальные настройки (каналы заказов, категория тикетов, роли админов, валюта, `verified_role_id`) лежат в `config.json`.

## Права бота на сервере

- `Manage Roles` (роль бота выше выдаваемой);
- `Manage Channels` — создание тикетов;
- `Send Messages`, `Embed Links`, `Read Message History` — панели и карточки заказов;
- `Ban Members` — бан при отклонённой верификации (выполняет Telegram-бот с тем же Discord-токеном).

## Примечание по базе

`orders.db` создаётся заново при первом запуске: старые заказы с ПК на хост не переносятся. Если нужно перенести — положи файл `orders.db` рядом с `bot.py` (не коммить в git: он в `.gitignore`) или задай `ORDERS_DB_PATH`.
