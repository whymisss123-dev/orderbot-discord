# -*- coding: utf-8 -*-
"""Точка входа по умолчанию для хостинга: запускает Discord-бота (только Discord).

Многие панели хостинга ищут main.py / app.py как файл запуска. Здесь просто
вызывается discord_bot.main() (DISABLE_TELEGRAM=1 -> Telegram-поллинг не стартует).
"""
import sys

from discord_bot import main

if __name__ == "__main__":
    sys.exit(main())
