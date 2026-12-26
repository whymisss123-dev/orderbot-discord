# -*- coding: utf-8 -*-
"""All per-channel text/ids for the two order streams.

Two streams share one bot and one database (orders.kind = 'regular' | 'reseller'):
  regular  -> «📦・заказы-admin»      + «📦・заказы»              (tickets in «ТИКЕТЫ»)
  reseller -> «📦・заказы-reseller-admin» + «📦・заказы-reseller»  (tickets in «ТИКЕТЫ»)

Every human-visible string (titles, labels, placeholders, panel text, ticket banner) lives here so
the reseller branch is a copy of the regular one with its own wording. No discord imports.
"""
from __future__ import annotations

KIND_REGULAR = "regular"
KIND_RESELLER = "reseller"
KINDS = (KIND_REGULAR, KIND_RESELLER)

# --------------------------------------------------------------------------------------
# generic wording that does not depend on the stream
# --------------------------------------------------------------------------------------
GENERIC = {
    "status_label": {
        "open": "Свободен",
        "pending": "Ожидает подтверждения",
        "taken": "Взят",
        "done": "Выполнен",
    },
    "status_emoji": {"open": "🟢", "pending": "🟡", "taken": "🟠", "done": "🔴"},
    "deny": "❌ Недостаточно прав — действие доступно только администраторам.",
    "ticket_closed_done": "✅ Заказ выполнен. Тикет закрыт, писать сюда больше нельзя.",
    "ticket_closed_reopen": "↩️ Администратор вернул заказ в статус «Свободен». Тикет закрыт.",
    "ticket_extra_closed": "❌ Администратор подтвердил взятие заказа другим исполнителем. Этот тикет закрыт.",
}

# --------------------------------------------------------------------------------------
# per-stream wording
# --------------------------------------------------------------------------------------
# ВАЖНО: reseller-тексты намеренно написаны с «реселлер/ресселлер» (как просил заказчик),
# поэтому в одном сообщении встречается и «реселлер», и «ресселлер» — это не опечатка.
TEXTS = {
    KIND_REGULAR: {
        "word": "заказ",
        "word_cap": "Заказ",
        "word_plural": "Заказы",
        # channel names
        "orders_channel_name": "заказы",
        "admin_channel_name": "заказы-admin",
        "orders_topic": "Актуальные заказы — нажми «Взять», чтобы взять заказ",
        "admin_topic": "Управление заказами: создание, статусы, выполнение",
        "admin_channel_label": "заказы-admin",
        "orders_channel_label": "заказы",
        # embeds
        "public_title": "Заказ #{id} — {title}",
        "public_footer": "Заказ #{id} • {status}",
        "admin_footer": "Заказ #{id} • панель администратора",
        "ticket_title": "🎫 Тикет • Заказ #{id} — {title}",
        "ticket_footer": "Заказ #{id} • тикет создан автоматически",
        "ticket_topic": "Тикет по заказу #{id}: {title}",
        "ticket_reason": "Заказ #{id} взят: {member}",
        "field_amount": "💰 Сумма исполнителю",
        "field_status": "📌 Статус",
        "field_executor": "👤 Исполнитель",
        "field_created": "🕒 Создан",
        "field_ticket": "🎫 Тикет",
        "field_manage": "🛠️ Управление",
        "manage_hint": "Статус — в меню ниже, «Выполнен» — сразу закрыть заказ",
        # panel
        "panel_title": "🛠️ Панель управления заказами",
        "panel_body": (
            "Нажми **➕ Создать заказ** — заполни название, описание и сумму, которую получит исполнитель.\n"
            "Заказ сразу опубликуется в {orders_ch} с зелёной кнопкой **Взять**.\n\n"
            "В карточке заказа здесь, в **{admin_label}**:\n"
            "• **Статус ▾** — `Свободен` / `Взят` / `Выполнен`\n"
            "• **✅ Выполнен** — сразу завершить заказ\n"
            "• **🗑 Удалить** — убрать заказ\n\n"
            "Когда исполнитель жмёт «Взять» — создаётся приватный тикет, а заказ ждёт подтверждения статусом **Взят**."
        ),
        "panel_new_label": "Создать заказ",
        "panel_custom_id": "panel:new",
        # modal
        "modal_title": "Новый заказ",
        "modal_name_label": "Название",
        "modal_name_ph": "Например: Прокачка аккаунта до 30 уровня",
        "modal_desc_ph": "Что нужно сделать, сроки, условия",
        "modal_amount_label": "Сумма исполнителю",
        # buttons / select
        "take_label": "Взять",
        "pending_label": "⏳ Ожидает подтверждения",
        "pending_take_label": "✋ Взять (уже ждёт подтверждения)",
        "claimant_placeholder": "👤 Выбери исполнителя заказа",
        "taken_label": "🟠 Взят",
        "done_label": "🔴 Выполнен",
        "status_placeholder": "Статус: {status}",
        "status_opt_open_desc": "Заказ снова открыт, кнопка «Взять» активна",
        "status_opt_taken_desc": "Исполнитель назначен, заказ закрыт для других",
        "status_opt_done_desc": "Заказ выполнен, кнопка станет красной",
        "done_button_label": "Выполнен",
        "delete_button_label": "Удалить",
        # messages
        "msg_created": "✅ Заказ #{id} создан и опубликован: {url}",
        "msg_taken_dm": "✅ Ты взял заказ #{id}. Тикет: {ticket}\nОжидай подтверждения администратора.",
        "msg_ticket_greeting": "{member} взял заказ. {ping}",
        "msg_ticket_others": "👥 Пока админ не подтвердил взятие, этот заказ могут брать и другие исполнители. Уже взяли: {users}",
        "msg_status_changed": "✅ Заказ #{id}: статус → {emoji} {status}",
        "msg_others_closed": "🚫 Остальные желающие закрыты: {users}",
        "msg_deleted": "🗑 Заказ #{id} удалён",
        "msg_list_title": "📋 Заказы",
        "msg_list_empty": "Заказов нет",
        "cmd_panel_desc": "Опубликовать/обновить панель заказов в канале заказы-admin",
        "cmd_new_desc": "Создать новый заказ (откроется форма)",
        "cmd_list_desc": "Показать список заказов",
        "cmd_status_desc": "Сменить статус заказа (админ)",
        "cmd_delete_desc": "Удалить заказ (админ)",
        # ticket banner: None = no banner
        "ticket_banner": None,
    },
    KIND_RESELLER: {
        "word": "reseller-заказ",
        "word_cap": "Reseller-заказ",
        "word_plural": "Reseller-заказы",
        "orders_channel_name": "заказы-reseller",
        "admin_channel_name": "заказы-reseller-admin",
        "orders_topic": "Reseller-заказы — нажми «Взять», чтобы взять заказ",
        "admin_topic": "Управление reseller-заказами: создание, статусы, выполнение",
        "admin_channel_label": "заказы-reseller-admin",
        "orders_channel_label": "заказы-reseller",
        "public_title": "Reseller-заказ #{id} — {title}",
        "public_footer": "Reseller-заказ #{id} • {status}",
        "admin_footer": "Reseller-заказ #{id} • панель администратора reseller",
        "ticket_title": "🎫 Тикет • Reseller-заказ #{id} — {title}",
        "ticket_footer": "Reseller-заказ #{id} • тикет создан автоматически",
        "ticket_topic": "Тикет по reseller-заказу #{id}: {title}",
        "ticket_reason": "Reseller-заказ #{id} взят: {member}",
        "field_amount": "💰 Сумма исполнителю",
        "field_status": "📌 Статус",
        "field_executor": "👤 Исполнитель",
        "field_created": "🕒 Создан",
        "field_ticket": "🎫 Тикет",
        "field_manage": "🛠️ Управление",
        "manage_hint": "Статус — в меню ниже, «Выполнен» — сразу закрыть reseller-заказ",
        "panel_title": "🛠️ Панель управления reseller-заказами",
        "panel_body": (
            "Нажми **➕ Создать reseller-заказ** — заполни название, описание и сумму, которую получит исполнитель.\n"
            "Reseller-заказ сразу опубликуется в {orders_ch} с зелёной кнопкой **Взять**.\n\n"
            "В карточке reseller-заказа здесь, в **{admin_label}**:\n"
            "• **Статус ▾** — `Свободен` / `Взят` / `Выполнен`\n"
            "• **✅ Выполнен** — сразу завершить reseller-заказ\n"
            "• **🗑 Удалить** — убрать reseller-заказ\n\n"
            "Когда исполнитель жмёт «Взять» — создаётся приватный тикет, а reseller-заказ ждёт подтверждения статусом **Взят**."
        ),
        "panel_new_label": "Создать reseller-заказ",
        "panel_custom_id": "panel:reseller:new",
        "modal_title": "Новый reseller-заказ",
        "modal_name_label": "Название reseller-заказа",
        "modal_name_ph": "Например: Прокачка аккаунта до 30 уровня",
        "modal_desc_ph": "Что нужно сделать, сроки, условия",
        "modal_amount_label": "Сумма исполнителю",
        "take_label": "Взять",
        "pending_label": "⏳ Ожидает подтверждения",
        "pending_take_label": "✋ Взять (уже ждёт подтверждения)",
        "claimant_placeholder": "👤 Выбери исполнителя заказа",
        "taken_label": "🟠 Взят",
        "done_label": "🔴 Выполнен",
        "status_placeholder": "Статус: {status}",
        "status_opt_open_desc": "Reseller-заказ снова открыт, кнопка «Взять» активна",
        "status_opt_taken_desc": "Исполнитель назначен, reseller-заказ закрыт для других",
        "status_opt_done_desc": "Reseller-заказ выполнен, кнопка станет красной",
        "done_button_label": "Выполнен",
        "delete_button_label": "Удалить",
        "msg_created": "✅ Reseller-заказ #{id} создан и опубликован: {url}",
        "msg_taken_dm": "✅ Ты взял reseller-заказ #{id}. Тикет: {ticket}\nОжидай подтверждения администратора.",
        "msg_ticket_greeting": "{member} взял reseller-заказ. {ping}",
        "msg_ticket_others": "👥 Пока админ не подтвердил взятие, этот reseller-заказ могут брать и другие исполнители. Уже взяли: {users}",
        "msg_status_changed": "✅ Reseller-заказ #{id}: статус → {emoji} {status}",
        "msg_others_closed": "🚫 Остальные желающие закрыты: {users}",
        "msg_deleted": "🗑 Reseller-заказ #{id} удалён",
        "msg_list_title": "📋 Reseller-заказы",
        "msg_list_empty": "Reseller-заказов нет",
        "cmd_panel_desc": "Опубликовать/обновить панель reseller-заказов в канале заказы-reseller-admin",
        "cmd_new_desc": "Создать новый reseller-заказ (откроется форма)",
        "cmd_list_desc": "Показать список reseller-заказов",
        "cmd_status_desc": "Сменить статус reseller-заказа (админ)",
        "cmd_delete_desc": "Удалить reseller-заказ (админ)",
        # ⚠️ Предупреждение в тикете, который создан по кнопке «Взять» от реселлера.
        "ticket_banner": (
            "❗️• Заказы в этом канале публикуют сторонние люди.\n"
            "• Цены установлены ресселером.\n"
            "• Гарантий выплаты нет — всё делаете только на свой страх и риск.❗️"
        ),
    },
}


def texts(kind: str | None) -> dict:
    """Wording dict for a stream; unknown/empty kind falls back to the regular stream."""
    return TEXTS.get(kind or KIND_REGULAR, TEXTS[KIND_REGULAR])


def normalize_kind(kind: str | None) -> str:
    return kind if kind in KINDS else KIND_REGULAR
