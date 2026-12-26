# -*- coding: utf-8 -*-
"""Discord-бот для хостинга (только Discord, без Telegram-поллинга).

Это тот же bot.py, но в режиме DISABLE_TELEGRAM=1: заказы, тикеты, панели,
/verify и /verify_panel работают как обычно, а Telegram-верификатор не
запускается в этом процессе (он живёт отдельно в tg_bot.py).

ENV (имеют приоритет над config.json):
  DISCORD_TOKEN           токен Discord-бота (или token из config.json)
  DISCORD_GUILD_ID        ID сервера
  VERIFIED_ROLE_ID        роль, выдаваемая после подтверждения
  TELEGRAM_BOT_USERNAME   username TG-бота без @ (для кнопки-ссылки на панели)
  TELEGRAM_BOT_TOKEN      токен TG-бота (опционально, чтобы узнать username через getMe)
  ORDERS_DB_PATH          путь к SQLite (по умолчанию orders.db рядом)
  LOG_LEVEL               DEBUG/INFO/WARNING

Запуск: python discord_bot.py
"""
from __future__ import annotations

import os
import sys

os.environ["DISABLE_TELEGRAM"] = "1"


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if not (os.environ.get("DISCORD_TOKEN") or "").strip():
        # проверим, есть ли token в config.json — иначе бот.py сам вернёт код 2 с понятным логом
        import json
        cfg_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
        has_file_token = False
        if os.path.isfile(cfg_path):
            try:
                with open(cfg_path, "r", encoding="utf-8-sig") as f:
                    has_file_token = bool((json.load(f) or {}).get("token"))
            except Exception:
                pass
        if not has_file_token:
            os.environ.setdefault("LOG_LEVEL", "INFO")
    import bot as discord_bot
    return discord_bot.main()


if __name__ == "__main__":
    sys.exit(main())
